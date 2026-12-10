"""Read-only candidate readiness check with a bounded retry budget."""

import argparse
import json
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener


class RejectRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, file, code, message, headers, url):
        return None


def readiness(port, attempts=3, delay=1):
    if not 20000 <= port <= 65535 or not 1 <= attempts <= 5 or not 0 <= delay <= 3:
        raise ValueError("Use a candidate port and a bounded retry budget")
    opener = build_opener(ProxyHandler({}), RejectRedirect())
    result = {}
    for attempt in range(1, attempts + 1):
        retry = False
        try:
            with opener.open(f"http://127.0.0.1:{port}/healthz", timeout=4) as response:
                result = {"state": "ready" if response.status == 200 else "unexpected-status",
                          "http": response.status, "attempts": attempt}
        except HTTPError as error:
            retry = error.code in {502, 503, 504}
            state = "transient-http" if retry else "rejected"
            result = {"state": state, "http": error.code, "attempts": attempt}
        except (URLError, TimeoutError):
            retry = True
            result = {"state": "unreachable", "attempts": attempt}
        if not retry:
            break
        if attempt < attempts:
            sleep(delay)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=28789)
    parser.add_argument("--attempts", type=int, default=3)
    args = parser.parse_args()
    result = readiness(args.port, args.attempts)
    print(json.dumps(result))
    return 0 if result["state"] == "ready" else 1


if __name__ == "__main__":
    raise SystemExit(main())
