"""Read-only loopback liveness/readiness probes; not an end-to-end Mi acceptance test."""

import argparse
from http.client import HTTPException, HTTPResponse
import io
import json
import socket
from time import monotonic, sleep


MAX_RESPONSE_BYTES = 32 * 1024
MAX_BODY_BYTES = 16 * 1024
TRANSIENT_HTTP = {408, 429, 500, 502, 503, 504}


class _BufferedSocket:
    def __init__(self, content):
        self.content = content

    def makefile(self, *_args, **_kwargs):
        return io.BytesIO(self.content)


def _json_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _invalid_number(_value):
    raise ValueError("Non-finite JSON number")


def _http_probe(port, path, timeout):
    """One fixed loopback GET with a wall-clock network deadline and byte limit.

    Connection: close lets us bound the complete wire response before parsing it.
    No environment proxy, redirect, credential, DNS hostname or response URL is used.
    """
    deadline = monotonic() + timeout
    request = (f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
               "Accept: application/json\r\nConnection: close\r\n\r\n").encode("ascii")
    data = bytearray()
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as connection:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError
        connection.settimeout(remaining)
        connection.sendall(request)
        while True:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError
            connection.settimeout(remaining)
            block = connection.recv(min(4096, MAX_RESPONSE_BYTES + 1 - len(data)))
            if not block:
                break
            data.extend(block)
            if len(data) > MAX_RESPONSE_BYTES:
                raise ValueError("Oversized HTTP probe response")
    response = HTTPResponse(_BufferedSocket(bytes(data)))
    try:
        response.begin()
        status = response.status
        # A redirect or error body can contain credentials or remote diagnostics.
        # We need only its status, and never emit body contents.
        if status != 200:
            return status, None
        expected_length = response.length
        body = response.read(MAX_BODY_BYTES + 1)
        if len(body) > MAX_BODY_BYTES:
            raise ValueError("Oversized probe JSON")
        if expected_length is not None and expected_length != len(body):
            raise HTTPException("Truncated probe response")
        payload = json.loads(body.decode("utf-8"), object_pairs_hook=_json_pairs,
                             parse_constant=_invalid_number)
        if not isinstance(payload, dict):
            raise ValueError("Probe JSON must be an object")
        return status, payload
    finally:
        response.close()


def _probe_state(port, timeout):
    live_http, live = _http_probe(port, "/healthz", timeout)
    if live_http != 200:
        retry = live_http in TRANSIENT_HTTP
        return {"state": "transient-http" if retry else "rejected", "http": live_http,
                "probe": "healthz", "liveness": "unknown"}, retry
    if live.get("ok") is not True or live.get("status") != "live":
        return {"state": "invalid-probe-response", "http": live_http, "probe": "healthz",
                "liveness": "unknown"}, False
    ready_http, ready = _http_probe(port, "/readyz", timeout)
    if ready_http != 200:
        retry = ready_http in TRANSIENT_HTTP
        return {"state": "not-ready" if retry else "rejected", "http": ready_http,
                "probe": "readyz", "liveness": "live"}, retry
    if ready.get("ready") is False or ready.get("ok") is False:
        return {"state": "not-ready", "http": ready_http, "probe": "readyz", "liveness": "live"}, True
    # Current detailed responses expose ready; aggregate probes expose ok/status.
    if ready.get("ready") is True or (ready.get("ok") is True and ready.get("status") == "ready"):
        return {"state": "gateway-ready", "http": ready_http, "probe": "readyz", "liveness": "live"}, False
    return {"state": "invalid-probe-response", "http": ready_http, "probe": "readyz",
            "liveness": "live"}, False


def readiness(port, attempts=3, delay=1, timeout=4):
    if (type(port) is not int or not 20000 <= port <= 65535 or
            type(attempts) is not int or not 1 <= attempts <= 5 or
            type(delay) not in {int, float} or not 0 <= delay <= 3 or
            type(timeout) not in {int, float} or not 0.05 <= timeout <= 4):
        raise ValueError("Use a candidate port and a bounded retry/timeout budget.")
    result = {}
    for attempt in range(1, attempts + 1):
        try:
            result, retry = _probe_state(port, timeout)
        except TimeoutError:
            result, retry = {"state": "timeout", "liveness": "unknown"}, True
        except OSError:
            result, retry = {"state": "unreachable", "liveness": "unknown"}, True
        except (HTTPException, EOFError):
            result, retry = {"state": "transient-response", "liveness": "unknown"}, True
        except (ValueError, UnicodeError, RecursionError, OverflowError):
            result, retry = {"state": "invalid-probe-response", "liveness": "unknown"}, False
        result.update({"attempts": attempt, "scope": "gateway-http-probes-only",
                       "acceptance": {"model": "NOT_RUN", "mcp": "NOT_RUN", "workflow": "NOT_RUN"}})
        if not retry or attempt == attempts:
            break
        sleep(delay)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=28789)
    parser.add_argument("--attempts", type=int, default=3)
    parser.add_argument("--delay", type=float, default=1)
    parser.add_argument("--timeout", type=float, default=4)
    args = parser.parse_args()
    try:
        result = readiness(args.port, args.attempts, args.delay, args.timeout)
    except ValueError:
        parser.exit(2, "Use a candidate port and a bounded retry/timeout budget.\n")
    print(json.dumps(result))
    return 0 if result["state"] == "gateway-ready" else 1


if __name__ == "__main__":
    raise SystemExit(main())
