"""Synthetic whole-assistant operations checks; never contact an account."""

import copy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

from src import asana_export, briefing, operations_watch


def task(identifier="101", **overrides):
    result = {"gid": identifier, "name": "Synthetic task", "completed": False,
              "due_at": None, "due_on": None}
    result.update(overrides)
    return result


def record(identifier="asana:101", **overrides):
    result = {"id": identifier, "domain": "operations", "status": "open", "scope": "Synthetic workspace",
              "title": "Synthetic task", "source": "https://app.asana.com/0/0/101",
              "observed_at": "2026-01-01T00:00:00+00:00"}
    result.update(overrides)
    return result


def payload(entries=None, **overrides):
    result = {"mode": "isolated-test", "covered_domains": ["operations"], "partial": False,
              "entries": entries if entries is not None else [record()]}
    result.update(overrides)
    return result


class AsanaExportTests(unittest.TestCase):
    def setUp(self):
        self.zone = ZoneInfo("Asia/Ho_Chi_Minh")
        self.calls = []
        self.identity = {"partial": False, "data": {"data": {"gid": "99", "workspaces": [{"gid": "1", "name": "Synthetic workspace"}]}}}
        self.pages = {"1": {"partial": False, "data": {"data": [task()], "next_page": None}}}
        self.fake_bridge = types.SimpleNamespace(
            ROOT=Path("/synthetic-runtime"), load_legacy=mock.Mock(),
            saved_connections=mock.Mock(return_value=[("asana", "owner", None)]),
            operator_access=types.SimpleNamespace(allowed=mock.Mock(return_value=True)),
            connected_services=types.SimpleNamespace(read=self.read),
        )
        patcher = mock.patch.object(asana_export, "bridge", self.fake_bridge)
        patcher.start()
        self.addCleanup(patcher.stop)

    def read(self, arguments, root, approve):
        approve("service_read", {"provider": "asana", "account": arguments["account"]})
        self.calls.append(copy.deepcopy(arguments))
        if arguments["operation"] == "identity":
            return copy.deepcopy(self.identity)
        self.assertEqual(arguments["operation"], "assigned_tasks")
        return copy.deepcopy(self.pages[arguments["params"]["workspace"]])

    def test_null_dates_are_valid_without_inventing_deadlines(self):
        result = asana_export.export("owner", self.zone)
        self.assertNotIn("deadline", result["entries"][0])
        self.assertFalse(result["partial"])
        self.assertEqual(result["coverage"]["workspaces_read"], 1)
        self.assertTrue(all(call["operation"] in {"identity", "assigned_tasks"} for call in self.calls))

    def test_next_page_overrides_false_adapter_partial_flag(self):
        self.pages["1"]["data"]["next_page"] = {"offset": "synthetic-next-page"}
        result = asana_export.export("owner", self.zone)
        self.assertTrue(result["partial"])
        self.assertIn("additional_task_page", result["partial_reasons"])
        self.assertEqual(len(self.calls), 2)

    def test_missing_pagination_flags_are_not_claimed_complete(self):
        self.identity.pop("partial")
        self.pages["1"].pop("partial")
        result = asana_export.export("owner", self.zone)
        self.assertTrue(result["partial"])
        self.assertEqual(set(result["partial_reasons"]), {"workspace_coverage_unconfirmed", "task_coverage_unconfirmed"})

    def test_full_page_without_end_marker_is_partial(self):
        self.pages["1"]["data"] = {"data": [task(str(index + 100)) for index in range(25)]}
        result = asana_export.export("owner", self.zone)
        self.assertTrue(result["partial"])
        self.assertIn("task_page_limit", result["partial_reasons"])

    def test_workspace_and_task_limits_remain_bounded_and_visible(self):
        workspaces = [{"gid": str(index), "name": "Synthetic workspace"} for index in range(1, 5)]
        self.identity["data"]["data"]["workspaces"] = workspaces
        self.pages = {workspace["gid"]: {"partial": False, "data": {"data": [task(str(index + 100)) for index in range(26)], "next_page": None}} for workspace in workspaces}
        result = asana_export.export("owner", self.zone)
        self.assertTrue(result["partial"])
        self.assertEqual(result["coverage"]["workspaces_visible"], 4)
        self.assertEqual(result["coverage"]["workspaces_read"], 3)
        self.assertEqual(len(result["entries"]), 25)
        self.assertEqual(len(self.calls), 4)
        self.assertTrue({"workspace_limit", "task_page_limit"} <= set(result["partial_reasons"]))

    def test_date_only_deadlines_use_correct_dst_offset_at_day_end(self):
        self.pages["1"]["data"]["data"] = [task(due_on="2026-03-08")]
        result = asana_export.export("owner", ZoneInfo("America/New_York"))
        entry = result["entries"][0]
        self.assertEqual(entry["deadline"], "2026-03-08T23:59:59.999999-04:00")
        self.assertEqual(entry["deadline_basis"], "asana-date-only:America/New_York")

    def test_timestamp_deadlines_require_offset_and_normalize_z(self):
        self.pages["1"]["data"]["data"] = [task(due_at="2026-12-11T10:00:00Z")]
        self.assertEqual(asana_export.export("owner", self.zone)["entries"][0]["deadline"], "2026-12-11T10:00:00+00:00")
        self.pages["1"]["data"]["data"] = [task(due_at="2026-12-11T10:00:00")]
        with self.assertRaises(ValueError):
            asana_export.export("owner", self.zone)

    def test_completion_and_coverage_flags_are_not_interpreted_by_truthiness(self):
        self.pages["1"]["partial"] = "false"
        with self.assertRaises(ValueError):
            asana_export.export("owner", self.zone)
        self.pages["1"]["partial"] = False
        self.pages["1"]["data"]["data"] = [task(completed="false")]
        with self.assertRaises(ValueError):
            asana_export.export("owner", self.zone)

    def test_owner_read_grant_is_still_required(self):
        self.fake_bridge.operator_access.allowed.return_value = False
        with self.assertRaises(PermissionError):
            asana_export.export("owner", self.zone)
        self.assertEqual(self.calls, [])


class BriefingTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 11, 12, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))

    def test_null_deadlines_remain_open_or_blocked(self):
        result = briefing.briefing(payload([record(deadline=None), record("asana:102", status="blocked", deadline=None)]), self.now)
        self.assertEqual(result["domains"]["operations"]["counts"]["open"], 1)
        self.assertEqual(result["domains"]["operations"]["counts"]["blocked"], 1)
        self.assertIsNone(result["priority"][0]["deadline"])

    def test_unknown_domains_are_not_reported_as_zero_or_complete(self):
        result = briefing.briefing(payload(), self.now)
        self.assertTrue(result["partial"])
        self.assertFalse(result["source_partial"])
        self.assertIn("accounting", result["missing_domains"])
        self.assertEqual(result["domains"]["accounting"]["coverage"], "unknown")
        self.assertTrue(all(count is None for count in result["domains"]["accounting"]["counts"].values()))

    def test_partial_source_coverage_is_visible_per_domain(self):
        result = briefing.briefing(payload(partial=True), self.now)
        self.assertTrue(result["source_partial"])
        self.assertEqual(result["domains"]["operations"]["coverage"], "partial")

    def test_missing_partial_and_duplicate_coverage_are_rejected(self):
        document = payload()
        document.pop("partial")
        with self.assertRaises(ValueError):
            briefing.briefing(document, self.now)
        with self.assertRaises(ValueError):
            briefing.briefing(payload(covered_domains=["operations", "operations"]), self.now)

    def test_all_staged_domains_can_be_complete(self):
        result = briefing.briefing(payload(covered_domains=list(briefing.DOMAINS)), self.now)
        self.assertFalse(result["partial"])
        self.assertEqual(result["missing_domains"], [])

    def test_naive_as_of_is_rejected_even_with_no_tasks(self):
        with self.assertRaises(ValueError):
            briefing.briefing(payload(entries=[]), datetime(2026, 12, 11))

    def test_dst_repeated_hour_uses_elapsed_time_for_deadlines_and_observations(self):
        now = datetime(2026, 11, 1, 1, 15, tzinfo=ZoneInfo("America/New_York"), fold=1)
        entries = [
            record("asana:101", observed_at="2026-11-01T01:10:00-04:00", deadline="2026-11-01T01:30:00-04:00"),
            record("asana:102", observed_at="2026-11-01T01:10:00-05:00", deadline="2026-11-01T01:30:00-05:00"),
        ]
        result = briefing.briefing(payload(entries), now)
        self.assertEqual([(item["id"], item["status"]) for item in result["priority"]], [("asana:101", "overdue"), ("asana:102", "due_today")])

    def test_due_today_uses_reporting_date_not_utc_date(self):
        now = datetime(2026, 12, 11, 10, tzinfo=ZoneInfo("America/Los_Angeles"))
        result = briefing.briefing(payload([record(deadline="2026-12-12T01:00:00+00:00")]), now)
        self.assertEqual(result["priority"][0]["status"], "due_today")

    def test_future_observation_rejected_across_offsets(self):
        with self.assertRaises(ValueError):
            briefing.briefing(payload([record(observed_at="2026-12-11T06:00:00+00:00")]), self.now)

    def test_titles_are_validated_for_nonpriority_tasks(self):
        with self.assertRaises(ValueError):
            briefing.briefing(payload([record(title="")]), self.now)


class PrivateSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="mi-operations-test-")
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name).resolve()
        self.state = self.directory / "private"
        self.state.mkdir()
        patcher = mock.patch.object(operations_watch.bridge, "private_path", return_value=self.state)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.destination = self.state / "operations-latest.json"

    def symlink(self, link, target, *, directory=False):
        try:
            link.symlink_to(target, target_is_directory=directory)
        except (NotImplementedError, OSError) as error:
            self.skipTest(f"Symlinks unavailable: {type(error).__name__}")

    def test_atomic_write_cleans_temp_on_fsync_failure(self):
        self.destination.write_text("previous snapshot", encoding="utf-8")
        with mock.patch.object(operations_watch.os, "fsync", side_effect=OSError("synthetic disk failure")):
            with self.assertRaises(OSError):
                operations_watch.save_private(self.destination, {"new": True})
        self.assertEqual(self.destination.read_text(encoding="utf-8"), "previous snapshot")
        self.assertEqual(list(self.state.iterdir()), [self.destination])

    def test_atomic_write_cleans_temp_on_replace_failure(self):
        self.destination.write_text("previous snapshot", encoding="utf-8")
        with mock.patch.object(operations_watch.os, "replace", side_effect=OSError("synthetic replace failure")):
            with self.assertRaises(OSError):
                operations_watch.save_private(self.destination, {"new": True})
        self.assertEqual(self.destination.read_text(encoding="utf-8"), "previous snapshot")
        self.assertEqual(list(self.state.iterdir()), [self.destination])

    def test_serialization_failure_creates_no_private_temp(self):
        with self.assertRaises(TypeError):
            operations_watch.save_private(self.destination, {"bad": object()})
        self.assertEqual(list(self.state.iterdir()), [])

    def test_snapshot_rejects_final_and_parent_symlinks(self):
        outside = self.directory / "outside.json"
        outside.write_text("outside", encoding="utf-8")
        self.symlink(self.destination, outside)
        with self.assertRaises(ValueError):
            operations_watch.save_private(self.destination, {"new": True})
        self.assertEqual(outside.read_text(encoding="utf-8"), "outside")
        self.destination.unlink()
        self.symlink(self.state / "linked", self.directory, directory=True)
        with self.assertRaises(ValueError):
            operations_watch.save_private(self.state / "linked" / "new.json", {"new": True})
        self.assertFalse((self.directory / "new.json").exists())

    def test_new_export_never_overwrites_and_is_private(self):
        destination = self.state / "new-export.json"
        asana_export.write_new_private(destination, {"synthetic": True})
        self.assertEqual(json.loads(destination.read_text(encoding="utf-8")), {"synthetic": True})
        if os.name != "nt":
            self.assertEqual(destination.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(FileExistsError):
            asana_export.write_new_private(destination, {"overwrite": True})
        self.assertEqual(json.loads(destination.read_text(encoding="utf-8")), {"synthetic": True})

    def test_new_export_write_failure_removes_only_new_file(self):
        destination = self.state / "new-export.json"
        with mock.patch.object(asana_export.os, "fsync", side_effect=OSError("synthetic disk failure")):
            with self.assertRaises(OSError):
                asana_export.write_new_private(destination, {"synthetic": True})
        self.assertFalse(destination.exists())

    def test_refresh_success_receipt_links_exact_snapshot_bytes(self):
        with mock.patch.object(operations_watch.asana_export, "export", return_value=payload()):
            result = operations_watch.refresh("owner", ZoneInfo("Asia/Ho_Chi_Minh"))
        receipt = json.loads((self.state / "operations-refresh-status.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["status"], "observed")
        self.assertTrue(receipt["snapshot_current"])
        self.assertEqual(receipt["snapshot_sha256"], hashlib.sha256(self.destination.read_bytes()).hexdigest())
        self.assertEqual(result["covered_tasks"], 1)
        self.assertTrue(result["partial"])
        self.assertFalse(result["source_partial"])
        self.assertFalse(result["external_delivery"])

    def test_refresh_failure_preserves_snapshot_and_marks_it_stale(self):
        previous = briefing.briefing(payload(), datetime(2026, 1, 2, tzinfo=timezone.utc))
        self.destination.write_text(operations_watch.json_text(previous), encoding="utf-8")
        original = self.destination.read_bytes()
        receipt_path = self.state / "operations-refresh-status.json"

        def fail_after_receipt(*arguments):
            pending = json.loads(receipt_path.read_text(encoding="utf-8"))
            self.assertEqual(pending["status"], "refreshing")
            self.assertFalse(pending["snapshot_current"])
            self.assertEqual(pending["last_success_at"], previous["as_of"])
            raise RuntimeError("synthetic-sensitive-error")

        with mock.patch.object(operations_watch.asana_export, "export", side_effect=fail_after_receipt):
            with self.assertRaises(RuntimeError):
                operations_watch.refresh("owner", ZoneInfo("Asia/Ho_Chi_Minh"))
        receipt_text = receipt_path.read_text(encoding="utf-8")
        receipt = json.loads(receipt_text)
        self.assertEqual(self.destination.read_bytes(), original)
        self.assertEqual(receipt["status"], "failed")
        self.assertFalse(receipt["snapshot_current"])
        self.assertEqual(receipt["last_success_at"], previous["as_of"])
        self.assertNotIn("synthetic-sensitive-error", receipt_text)
        with mock.patch.object(operations_watch.asana_export, "export", return_value=payload()):
            recovered = operations_watch.refresh("owner", ZoneInfo("Asia/Ho_Chi_Minh"), lock_timeout=0)
        self.assertEqual(recovered["status"], "observed")

    def test_interrupted_refresh_leaves_noncurrent_receipt(self):
        with mock.patch.object(operations_watch.asana_export, "export", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                operations_watch.refresh("owner", ZoneInfo("Asia/Ho_Chi_Minh"))
        receipt = json.loads((self.state / "operations-refresh-status.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["status"], "refreshing")
        self.assertFalse(receipt["snapshot_current"])
        self.assertFalse(self.destination.exists())
        with mock.patch.object(operations_watch.asana_export, "export", return_value=payload()):
            recovered = operations_watch.refresh("owner", ZoneInfo("Asia/Ho_Chi_Minh"), lock_timeout=0)
        self.assertEqual(recovered["status"], "observed")

    def test_nested_refresh_cannot_enter_export_or_overwrite_active_receipt(self):
        receipt_path = self.state / "operations-refresh-status.json"

        def nested_attempt(*arguments):
            active_receipt = receipt_path.read_bytes()
            with self.assertRaisesRegex(RuntimeError, "holds the private lock"):
                operations_watch.refresh("owner", ZoneInfo("Asia/Ho_Chi_Minh"), lock_timeout=0)
            self.assertEqual(receipt_path.read_bytes(), active_receipt)
            self.assertFalse(self.destination.exists())
            return payload()

        with mock.patch.object(operations_watch.asana_export, "export", side_effect=nested_attempt) as export:
            result = operations_watch.refresh("owner", ZoneInfo("Asia/Ho_Chi_Minh"), lock_timeout=0)
            self.assertEqual(export.call_count, 1)
        self.assertEqual(result["status"], "observed")
        if os.name != "nt":
            self.assertEqual((self.state / "operations-refresh-lock.sqlite").stat().st_mode & 0o777, 0o600)

    def test_other_process_lock_is_exclusive_and_released_on_process_exit(self):
        receipt_path = self.state / "operations-refresh-status.json"
        original_receipt = b'{"status":"synthetic-prior-receipt"}\n'
        receipt_path.write_bytes(original_receipt)
        ready = self.directory / "child-ready"
        script = (
            "from pathlib import Path\n"
            "import sys, time\n"
            "from src.operations_watch import refresh_lock\n"
            "with refresh_lock(Path(sys.argv[1]), timeout=0):\n"
            "    Path(sys.argv[2]).write_text('locked', encoding='utf-8')\n"
            "    time.sleep(30)\n"
        )
        environment = os.environ.copy()
        environment["MI_PRIVATE_STATE"] = str(self.state)
        process = subprocess.Popen(
            [sys.executable, "-c", script, str(self.state), str(ready)],
            cwd=Path(__file__).resolve().parents[1], env=environment,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            deadline = time.monotonic() + 5
            while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(ready.exists(), "Synthetic lock-holder did not become ready")
            with mock.patch.object(operations_watch.asana_export, "export", return_value=payload()) as export:
                with self.assertRaisesRegex(RuntimeError, "holds the private lock"):
                    operations_watch.refresh("owner", ZoneInfo("Asia/Ho_Chi_Minh"), lock_timeout=0)
                export.assert_not_called()
            self.assertEqual(receipt_path.read_bytes(), original_receipt)
        finally:
            process.terminate()
            try:
                process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate(timeout=5)
        with mock.patch.object(operations_watch.asana_export, "export", return_value=payload()) as export:
            recovered = operations_watch.refresh("owner", ZoneInfo("Asia/Ho_Chi_Minh"), lock_timeout=0)
            export.assert_called_once()
        self.assertEqual(recovered["status"], "observed")


if __name__ == "__main__":
    unittest.main()
