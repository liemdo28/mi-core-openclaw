"""Synthetic candidate provisioning and HTTP probe tests; no account or Gateway access."""

import argparse
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import candidate
import candidate_health


SELECTORS = ("OPENCLAW_HOME", "OPENCLAW_PROFILE", "OPENCLAW_STATE_DIR",
             "OPENCLAW_CONFIG_PATH", "OPENCLAW_WORKSPACE_DIR")


def remote_server():
    return {"transport": "streamable-http", "url": "https://example.com/mcp",
            "headers": {"Authorization": "Bearer synthetic-test-only"},
            "toolFilter": {"include": ["search", "task_create"], "exclude": ["admin_*"]}}


class CandidateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.private_temp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.private_temp.name).resolve()
        # On Windows chmod does not establish confidentiality. Exercise the actual
        # ACL helper; every newly created nested entry is secured independently.
        candidate.secure_state(cls.base)

    @classmethod
    def tearDownClass(cls):
        cls.private_temp.cleanup()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=self.base)
        self.root = Path(self.temp.name).resolve()
        self.addCleanup(self.temp.cleanup)
        candidate.secure_state(self.root)
        self.environment = patch.dict(os.environ, {key: "" for key in SELECTORS})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def registry(self, servers=None, raw=None):
        path = self.root / "private-registry.json"
        if raw is None:
            raw = json.dumps({"servers": servers or {"work": remote_server()}})
        if not path.exists():
            path.touch(mode=0o600)
            candidate._secure_windows_entry(path)
        path.write_text(raw, encoding="utf-8")
        return path

    def arguments(self, **changes):
        values = dict(state_dir=self.root / "candidate", port=28789,
                      ollama="http://127.0.0.1:11435", model="mi-javis-local:latest",
                      hosted_model=None, mcp_registry=None, enable_automation=False)
        values.update(changes)
        return argparse.Namespace(**values)

    def provision(self, **changes):
        output = io.StringIO()
        with redirect_stdout(output):
            root = candidate.provision(self.arguments(**changes))
        return root, output.getvalue()

    def with_acl_diagnostics(self, operation, *args, **kwargs):
        """Reveal bounded subprocess errors only for this synthetic test directory.

        Production continues to emit fixed messages and never prints stderr. These
        diagnostics contain ACL-command errors, not registry contents or env dumps.
        """
        if os.name != "nt":
            return operation(*args, **kwargs)
        real_run = subprocess.run

        def diagnostic_run(*call_args, **call_kwargs):
            result = real_run(*call_args, **call_kwargs)
            checked_path = call_kwargs.get("env", {}).get("MI_CANDIDATE_REGISTRY_CHECK")
            if checked_path and result.returncode:
                self.assertTrue(Path(checked_path).resolve().is_relative_to(self.root),
                                "ACL diagnostics must stay inside the synthetic fixture.")
                def bounded(value, limit):
                    if isinstance(value, bytes):
                        value = value.decode("utf-8", errors="replace")
                    return str(value or "")[:limit].replace(str(self.root), "<synthetic-root>")
                # These wrappers surround positive checks only. A policy refusal
                # is unexpected here too, so report the fixture's SID/rule facts.
                snapshot_script = """
$ErrorActionPreference = 'Stop'
$sections = [System.Security.AccessControl.AccessControlSections]::Owner -bor [System.Security.AccessControl.AccessControlSections]::Access
$acl = [System.IO.File]::GetAccessControl($env:MI_CANDIDATE_REGISTRY_CHECK, $sections)
[Console]::Out.WriteLine('Owner=' + $acl.GetOwner([System.Security.Principal.SecurityIdentifier]).Value)
[Console]::Out.WriteLine('Protected=' + $acl.AreAccessRulesProtected)
foreach ($rule in $acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier])) {
  [Console]::Out.WriteLine($rule.IdentityReference.Value + ' ' + $rule.AccessControlType + ' ' + $rule.FileSystemRights + ' Inherited=' + $rule.IsInherited)
}
"""
                snapshot = real_run([str(candidate._windows_system() / "WindowsPowerShell" / "v1.0" / "powershell.exe"),
                                     "-NoProfile", "-NonInteractive", "-Command", snapshot_script],
                                    env=call_kwargs["env"], capture_output=True, timeout=10)
                self.fail("Synthetic PowerShell ACL validation failed: "
                          f"exit={result.returncode}; stderr={bounded(result.stderr, 6000)!r}; "
                          f"stdout={bounded(result.stdout, 1000)!r}; "
                          f"acl={bounded(snapshot.stdout, 4000)!r}; "
                          f"acl_error={bounded(snapshot.stderr, 2000)!r}")
            return result

        with patch.object(candidate.subprocess, "run", side_effect=diagnostic_run):
            return operation(*args, **kwargs)

    def test_default_config_is_local_and_has_no_app_or_scheduler_grant(self):
        config = candidate.configuration(self.root, 28789, "http://127.0.0.1:11435", "local")
        self.assertNotIn("mcp", config)
        self.assertIn("bundle-mcp", config["tools"]["deny"])
        self.assertIn("automations", config["tools"]["deny"])
        self.assertFalse(config["cron"]["enabled"])
        self.assertFalse(config["plugins"]["entries"]["memory-core"]["config"]["dreaming"]["enabled"])
        self.assertEqual(config["agents"]["defaults"]["model"]["fallbacks"], [])
        self.assertFalse(config["browser"]["enabled"])
        self.assertLess(len(candidate.PRIVATE_POLICY), config["agents"]["defaults"]["bootstrapMaxChars"])

    def test_opt_ins_expose_tools_to_main_and_deny_specialist_inheritance(self):
        config = candidate.configuration(self.root, 28789, "http://127.0.0.1:11435", "local",
                                         "openai/test-model", {"work": remote_server()}, True)
        self.assertIn("bundle-mcp", config["tools"]["alsoAllow"])
        self.assertIn("automations", config["tools"]["alsoAllow"])
        self.assertNotIn("group:automation", config["tools"]["alsoAllow"])
        self.assertTrue(config["cron"]["enabled"])
        self.assertFalse(config["cron"]["triggers"]["enabled"])
        self.assertFalse(config["plugins"]["entries"]["memory-core"]["config"]["dreaming"]["enabled"])
        self.assertEqual(config["mcp"]["servers"]["work"]["codex"]["agents"], ["main"])
        for agent in ("local-analyst", "public-specialist"):
            denies = config["agents"]["entries"][agent]["tools"]["deny"]
            for tool in ("bundle-mcp", "automations", "cron", "sessions_spawn"):
                self.assertIn(tool, denies)
        self.assertEqual(config["agents"]["entries"]["main"]["subagents"]["allowAgents"], ["local-analyst"])
        self.assertEqual(config["agents"]["defaults"]["model"]["fallbacks"], [])

    def test_configuration_does_not_mutate_imported_registry(self):
        servers = {"work": remote_server()}
        before = deepcopy(servers)
        candidate.configuration(self.root, 28789, "http://127.0.0.1:11435", "local", mcp_servers=servers)
        self.assertEqual(servers, before)

    def test_state_env_overrides_and_config_descendants_are_protected(self):
        for key in ("OPENCLAW_STATE_DIR", "OPENCLAW_WORKSPACE_DIR"):
            with self.subTest(key=key), patch.dict(os.environ, {key: str(self.root / "live")}):
                with self.assertRaises(candidate.CandidateError):
                    candidate.candidate_root(self.root / "live" / "candidate")
        with patch.dict(os.environ, {"OPENCLAW_CONFIG_PATH": str(self.root / "candidate" / "openclaw.json")}):
            with self.assertRaises(candidate.CandidateError):
                candidate.candidate_root(self.root / "candidate")

    def test_alternate_home_and_named_profile_are_protected(self):
        for profile in ("", "live-profile"):
            with self.subTest(profile=profile), patch.dict(os.environ, {
                    "OPENCLAW_HOME": str(self.root), "OPENCLAW_PROFILE": profile}):
                live = self.root / (".openclaw" if not profile else ".openclaw-live-profile")
                with self.assertRaises(candidate.CandidateError):
                    candidate.candidate_root(live)
                with self.assertRaises(candidate.CandidateError):
                    candidate.candidate_root(live / "candidate")

    def test_existing_and_relative_and_missing_parent_paths_are_refused(self):
        for path in (self.root, Path("relative-candidate"), self.root / "missing" / "candidate",
                     self.root / ".." / "candidate"):
            with self.subTest(path=str(path)), self.assertRaises(candidate.CandidateError):
                candidate.candidate_root(path)
        self.assertFalse((self.root / "missing").exists())

    def test_repository_overlap_is_refused(self):
        with patch.object(candidate, "REPO", self.root / "checkout"):
            for path in (self.root / "checkout", self.root / "checkout" / "candidate", self.root):
                with self.subTest(path=str(path)), self.assertRaises(candidate.CandidateError):
                    candidate.candidate_root(path)

    def test_linked_state_is_refused_including_dangling_link(self):
        target = self.root / "target"
        target.mkdir()
        link = self.root / "link"
        try:
            link.symlink_to(target, target_is_directory=True)
        except OSError:
            self.skipTest("This Windows identity cannot create symbolic links; junction checks still use reparse metadata.")
        with self.assertRaises(candidate.CandidateError):
            candidate.candidate_root(link / "candidate")
        link.unlink()
        link.symlink_to(self.root / "absent", target_is_directory=True)
        with self.assertRaises(candidate.CandidateError):
            candidate.candidate_root(link)

    def test_reparse_point_metadata_is_refused(self):
        fake = argparse.Namespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400)
        with patch.object(Path, "lstat", return_value=fake):
            with self.assertRaises(candidate.CandidateError):
                candidate._no_links(self.root / "candidate")

    def test_valid_private_registry_is_imported_without_connecting(self):
        path = self.registry()
        with patch.object(subprocess, "Popen", side_effect=AssertionError("no connector process")) if os.name != "nt" else patch.object(candidate, "validate_servers", wraps=candidate.validate_servers):
            servers = self.with_acl_diagnostics(candidate.load_mcp_registry, path)
        self.assertEqual(servers["work"]["requestTimeoutMs"], 30000)
        self.assertEqual(servers["work"]["connectionTimeoutMs"], 10000)
        self.assertEqual(servers["work"]["headers"]["Authorization"], "Bearer synthetic-test-only")

    def test_registry_must_not_grant_other_users_read_access(self):
        path = self.registry()
        # Establish the valid private starting state before weakening this fixture.
        self.with_acl_diagnostics(candidate.load_mcp_registry, path)
        if os.name == "nt":
            subprocess.run([str(candidate._windows_system() / "icacls.exe"), str(path),
                            "/grant", "*S-1-1-0:R"], capture_output=True, check=True, timeout=10)
        else:
            path.chmod(0o644)
        with self.assertRaises(candidate.CandidateError):
            candidate.load_mcp_registry(path)

    def test_registry_source_is_separate_from_repo_and_live_state(self):
        path = self.registry()
        with patch.object(candidate, "REPO", self.root):
            with self.assertRaises(candidate.CandidateError):
                candidate.load_mcp_registry(path)
        with patch.dict(os.environ, {"OPENCLAW_STATE_DIR": str(self.root)}):
            with self.assertRaises(candidate.CandidateError):
                candidate.load_mcp_registry(path)

    def test_registry_cannot_be_full_config_duplicate_or_nonfinite_json(self):
        invalid = ('{"gateway":{},"servers":{}}', '{"servers":{},"servers":{}}',
                   '{"servers":{"work":{"requestTimeoutMs":NaN}}}',
                   '{"servers":{"work":{"requestTimeoutMs":1e999}}}',
                   '{"servers":' + '[' * 30 + '0' + ']' * 30 + '}')
        for raw in invalid:
            with self.subTest(raw=raw[:40]), self.assertRaises(candidate.CandidateError):
                candidate.load_mcp_registry(self.registry(raw=raw))

    def test_registry_size_is_bounded_before_parse(self):
        with self.assertRaises(candidate.CandidateError):
            candidate.load_mcp_registry(self.registry(raw=" " * (candidate.MAX_REGISTRY_BYTES + 1)))

    def test_registry_hardlink_is_refused(self):
        path = self.registry()
        linked = self.root / "second-link"
        os.link(path, linked)
        with self.assertRaises(candidate.CandidateError):
            candidate.load_mcp_registry(path)

    def test_registry_transports_and_oauth_subset(self):
        stdio = {"command": "python", "args": ["adapter.py"], "env": {"ACCOUNT_TOKEN": "${TEST_TOKEN}"},
                 "cwd": str(self.root), "toolFilter": {"include": ["lookup_*"]}}
        valid = candidate.validate_servers({"stdio": stdio})
        self.assertNotIn("transport", valid["stdio"])
        self.assertEqual(valid["stdio"]["env"], stdio["env"])
        for transport in ("streamable-http", "sse"):
            server = remote_server()
            server.update(transport=transport, url="http://127.0.0.1:45678/mcp", headers={},
                          auth="oauth", oauth={"scope": "tasks.read"})
            self.assertEqual(candidate.validate_servers({"local": server})["local"]["oauth"]["identity"], "shared")

    def test_invalid_registry_settings_fail_closed(self):
        variants = [
            {"transport": "websocket"}, {"transport": []}, {"transport": "stdio"}, {"enabled": "yes"},
            {"supportsParallelToolCalls": 1}, {"requestTimeoutMs": True}, {"requestTimeoutMs": 0},
            {"connectionTimeoutMs": 60001}, {"sslVerify": False}, {"unknown": "synthetic-secret"},
            {"url": "http://example.com/mcp"}, {"url": "https://user:secret@example.com/mcp"},
            {"url": "https://example.com/mcp?token=synthetic"}, {"url": "https://example.com:999999/mcp"},
            {"toolFilter": {"exclude": ["admin_*"]}}, {"toolFilter": {"include": [1]}},
            {"codex": {"agents": ["public-specialist"]}}, {"codex": {"defaultToolsApprovalMode": []}},
            {"auth": "oauth"}, {"headers": {"X-Test": "unsafe\r\nvalue"}},
            {"auth": "oauth", "headers": {}, "oauth": {"identity": "per-requester"}},
            {"auth": "oauth", "headers": {}, "oauth": {"authProfileId": "production"}},
        ]
        for changes in variants:
            server = remote_server()
            server.update(changes)
            with self.subTest(changes=changes), self.assertRaises(candidate.CandidateError):
                candidate.validate_servers({"work": server})

    def test_provision_writes_private_config_and_no_live_or_secret_output(self):
        registry = self.registry()
        root, output = self.with_acl_diagnostics(self.provision, mcp_registry=registry,
                                                enable_automation=True, hosted_model="openai/test-model")
        config = json.loads((root / "openclaw.json").read_text(encoding="utf-8"))
        self.assertNotIn("synthetic-test-only", output)
        self.assertNotIn(config["gateway"]["auth"]["token"], output)
        self.assertEqual(config["mcp"]["servers"]["work"]["toolFilter"]["include"], ["search", "task_create"])
        self.assertTrue(registry.exists())
        self.assertTrue((root / "specialist" / "AGENTS.md").exists())
        self.assertIn("already authorized", (root / "workspace" / "AGENTS.md").read_text())
        if os.name == "nt":
            # Actual ownership/ACL checks, including entries created while elevated.
            for path in (root / "openclaw.json", root / "workspace" / "AGENTS.md",
                         root / "specialist" / "AGENTS.md"):
                self.with_acl_diagnostics(candidate._private_registry, path, path.stat())
        else:
            self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o700)
            for path in root.rglob("*"):
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700 if path.is_dir() else 0o600)

    def test_invalid_config_creates_nothing(self):
        with self.assertRaises(candidate.CandidateError):
            self.provision(model="bad/model")
        self.assertFalse((self.root / "candidate").exists())

    def test_failure_rolls_back_only_owned_candidate_entries(self):
        with patch.object(candidate, "_write_private", side_effect=OSError("synthetic failure")):
            with self.assertRaises(OSError):
                self.provision()
        self.assertFalse((self.root / "candidate").exists())
        with patch.object(candidate, "secure_state", side_effect=OSError("ACL failed")):
            with self.assertRaises(OSError):
                self.provision()
        self.assertFalse((self.root / "candidate").exists())

    def test_acl_setup_failure_happens_before_private_content_is_written(self):
        root = self.root / "candidate"
        root.mkdir()
        path = root / "private.json"
        owned = {root: candidate._identity(root)}
        with patch.object(candidate, "_secure_windows_entry", side_effect=OSError("ACL setup failed")):
            with self.assertRaises(OSError):
                candidate._write_private(path, "synthetic-private-content", owned)
        self.assertEqual(path.read_bytes(), b"")
        candidate._rollback(owned)
        self.assertFalse(root.exists())

    def test_rollback_never_removes_foreign_file(self):
        foreign = self.root / "candidate" / "workspace" / "foreign.txt"
        original = candidate._write_private
        def interrupt(path, content, owned):
            original(path, content, owned)
            foreign.write_text("created by another actor", encoding="utf-8")
            raise OSError("synthetic failure")
        with patch.object(candidate, "_write_private", side_effect=interrupt):
            with self.assertRaises(OSError):
                self.provision()
        self.assertEqual(foreign.read_text(), "created by another actor")
        self.assertFalse(foreign.with_name("AGENTS.md").exists())

    def test_cli_does_not_echo_private_failure_path(self):
        result = subprocess.run([sys.executable, str(candidate.REPO / "src" / "candidate.py"),
                                 "--state-dir", str(self.root / "candidate"), "--mcp-registry",
                                 str(self.root / "SENSITIVE_ALIAS-missing.json")],
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("SENSITIVE_ALIAS", result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse((self.root / "candidate").exists())


class HealthTests(unittest.TestCase):
    live = (200, {"ok": True, "status": "live"})
    ready = (200, {"ready": True, "coreReady": True})

    def test_liveness_200_alone_cannot_claim_readiness(self):
        with patch.object(candidate_health, "_http_probe", side_effect=[self.live, (503, None)]):
            result = candidate_health.readiness(28789, attempts=1)
        self.assertEqual(result["state"], "not-ready")
        self.assertEqual(result["liveness"], "live")
        self.assertEqual(result["acceptance"], {"model": "NOT_RUN", "mcp": "NOT_RUN", "workflow": "NOT_RUN"})

    def test_ready_result_is_explicitly_gateway_only(self):
        for ready in (self.ready, (200, {"ok": True, "status": "ready"})):
            with self.subTest(ready=ready), patch.object(candidate_health, "_http_probe", side_effect=[self.live, ready]) as probe:
                result = candidate_health.readiness(28789)
                self.assertEqual([call.args[1] for call in probe.call_args_list], ["/healthz", "/readyz"])
            self.assertEqual(result["state"], "gateway-ready")
            self.assertEqual(result["scope"], "gateway-http-probes-only")

    def test_false_readiness_is_not_overridden_by_ok(self):
        with patch.object(candidate_health, "_http_probe", side_effect=[self.live, (200, {"ok": True, "ready": False})]):
            self.assertEqual(candidate_health.readiness(28789, attempts=1)["state"], "not-ready")

    def test_html_or_unrelated_200_is_not_accepted(self):
        with patch.object(candidate_health, "_http_probe", return_value=(200, {"ok": True})):
            self.assertEqual(candidate_health.readiness(28789)["state"], "invalid-probe-response")
        with patch.object(candidate_health, "_http_probe", side_effect=[self.live, (200, {"ok": True})]):
            self.assertEqual(candidate_health.readiness(28789)["state"], "invalid-probe-response")

    def test_retry_budget_and_terminal_statuses(self):
        with patch.object(candidate_health, "_http_probe", side_effect=[ConnectionResetError(),
                (503, None), self.live, self.ready]) as probe, patch.object(candidate_health, "sleep") as sleep:
            result = candidate_health.readiness(28789, attempts=3, delay=0.25)
        self.assertEqual(result["state"], "gateway-ready")
        self.assertEqual(result["attempts"], 3)
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(probe.call_count, 4)
        for code in (301, 302, 401, 403, 404):
            with self.subTest(code=code), patch.object(candidate_health, "_http_probe", return_value=(code, None)) as probe:
                self.assertEqual(candidate_health.readiness(28789)["state"], "rejected")
                self.assertEqual(probe.call_count, 1)

    def test_timeout_and_errors_never_disclose_details(self):
        for error, state in ((TimeoutError("secret"), "timeout"),
                             (ConnectionRefusedError("secret"), "unreachable"),
                             (ValueError("secret"), "invalid-probe-response")):
            with self.subTest(state=state), patch.object(candidate_health, "_http_probe", side_effect=error):
                result = candidate_health.readiness(28789, attempts=1)
            self.assertEqual(result["state"], state)
            self.assertNotIn("secret", json.dumps(result))

    def test_invalid_budget_types_are_rejected(self):
        for args in ((True,), (18789,), (65536,), (28789, True), (28789, 6),
                     (28789, 1, float("nan")), (28789, 1, 0, float("inf")),
                     (28789, 1, 0, 0), (28789, 1, 0, 10 ** 1000)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                candidate_health.readiness(*args)

    def wire_response(self, wire):
        class Connection:
            def __init__(self):
                self.remaining = wire
            def __enter__(self):
                return self
            def __exit__(self, *_args):
                pass
            def settimeout(self, _value):
                pass
            def sendall(self, request):
                self.request = request
            def recv(self, size):
                result, self.remaining = self.remaining[:size], self.remaining[size:]
                return result
        with patch.object(candidate_health.socket, "create_connection", return_value=Connection()):
            return candidate_health._http_probe(28789, "/healthz", 0.5)

    def test_real_http_parser_supports_json_and_chunking(self):
        payload = b'{"ok":true,"status":"live"}'
        direct = b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(payload)).encode() + b"\r\n\r\n" + payload
        self.assertEqual(self.wire_response(direct), self.live)
        chunked = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n" + hex(len(payload))[2:].encode() + b"\r\n" + payload + b"\r\n0\r\n\r\n"
        self.assertEqual(self.wire_response(chunked), self.live)

    def test_wire_and_json_limits_and_truncation(self):
        for body in (b"<html>ready</html>", b'{"ok":true,"ok":false}',
                     b'{"ok":NaN}', b" " * (candidate_health.MAX_RESPONSE_BYTES + 1)):
            wire = b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n" + body
            with self.subTest(body=body[:30]), self.assertRaises(ValueError):
                self.wire_response(wire)
        with self.assertRaises(candidate_health.HTTPException):
            self.wire_response(b'HTTP/1.1 200 OK\r\nContent-Length: 999\r\n\r\n{"ok":true}')

    def test_slow_loopback_response_has_total_deadline(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(1)
        stop = threading.Event()
        port = listener.getsockname()[1]
        def serve():
            try:
                with listener.accept()[0] as connection:
                    connection.recv(4096)
                    connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n")
                    while not stop.wait(0.02):
                        connection.sendall(b" ")
            except OSError:
                pass
        worker = threading.Thread(target=serve, daemon=True)
        worker.start()
        started = time.monotonic()
        try:
            with self.assertRaises(TimeoutError):
                candidate_health._http_probe(port, "/healthz", 0.12)
            self.assertLess(time.monotonic() - started, 0.75)
        finally:
            stop.set()
            listener.close()
            worker.join(timeout=1)


if __name__ == "__main__":
    unittest.main()
