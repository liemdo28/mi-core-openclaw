"""Business-source and review boundaries, using synthetic files and adapters."""

import copy
from datetime import date, datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import types
import unittest
from unittest import mock

from src import business_inputs as inputs
from src import reviews


class PrivateInputsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="mi-input-tests-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.state = self.root / "state"
        self.state.mkdir()
        patcher = mock.patch.object(inputs.bridge, "private_path", return_value=self.state)
        patcher.start()
        self.addCleanup(patcher.stop)

    def symlink(self, link, target, directory=False):
        try:
            link.symlink_to(target, target_is_directory=directory)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"Symlink unavailable: {type(error).__name__}")

    def test_private_input_rejects_outside_file(self):
        outside = self.root / "outside.json"
        outside.write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError):
            inputs.private_input(outside)

    def test_private_input_and_output_reject_linked_parent_even_inside_state(self):
        real = self.state / "real"
        real.mkdir()
        (real / "input.json").write_text("{}", encoding="utf-8")
        alias = self.state / "alias"
        self.symlink(alias, real, True)
        with self.assertRaises(ValueError):
            inputs.private_input(alias / "input.json")
        with self.assertRaises(ValueError):
            inputs.private_output(alias / "new.json")
        self.assertFalse((real / "new.json").exists())

    def test_dangling_output_symlink_is_not_overwritten(self):
        target = self.state / "receipt.json"
        self.symlink(target, self.state / "missing.json")
        with self.assertRaises(ValueError):
            reviews.save_receipt(target, {"synthetic": True})
        self.assertTrue(target.is_symlink())

    def test_receipt_is_exclusive_and_private(self):
        target = self.state / "receipt.json"
        reviews.save_receipt(target, {"synthetic": "receipt"})
        original = target.read_bytes()
        self.assertEqual(json.loads(original), {"synthetic": "receipt"})
        if os.name != "nt":
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(ValueError):
            reviews.save_receipt(target, {"replacement": True})
        self.assertEqual(original, target.read_bytes())

    def test_receipt_serialize_failure_does_not_create_file(self):
        target = self.state / "receipt.json"
        with self.assertRaises(ValueError):
            reviews.save_receipt(target, {"bad": float("nan")})
        self.assertFalse(target.exists())

    def test_receipt_write_failure_cleans_only_new_receipt(self):
        previous = self.state / "previous.json"
        previous.write_text('{"verified": true}', encoding="utf-8")
        target = self.state / "receipt.json"
        with mock.patch.object(reviews.os, "fsync", side_effect=OSError("synthetic")):
            with self.assertRaises(OSError):
                reviews.save_receipt(target, {"synthetic": True})
        self.assertFalse(target.exists())
        self.assertEqual(previous.read_text(encoding="utf-8"), '{"verified": true}')

    def test_accounting_enforces_bounds_before_sql_and_closes_connection(self):
        database = self.state / "telemetry.sqlite"
        database.touch()
        for first, last in ((date(2026, 2, 1), date(2026, 1, 1)),
                            (date(2026, 1, 1), date(2026, 12, 31))):
            with mock.patch.object(inputs.sqlite3, "connect") as connect:
                with self.assertRaises(ValueError):
                    inputs.accounting(database, "SYNTHETIC", first, last)
                connect.assert_not_called()
        connection = mock.Mock()
        connection.execute.return_value.fetchall.return_value = []
        with mock.patch.object(inputs.sqlite3, "connect", return_value=connection):
            result = inputs.accounting(database, "SYNTHETIC", date(2026, 1, 1), date(2026, 1, 2))
        connection.close.assert_called_once_with()
        self.assertEqual(result["status"], "unknown")
        connection = mock.Mock()
        connection.execute.side_effect = sqlite3.OperationalError("synthetic")
        with mock.patch.object(inputs.sqlite3, "connect", return_value=connection):
            with self.assertRaises(sqlite3.OperationalError):
                inputs.accounting(database, "SYNTHETIC", date(2026, 1, 1), date(2026, 1, 2))
        connection.close.assert_called_once_with()

    def test_accounting_is_read_only_bounded_and_preserves_zero_vs_unknown(self):
        database = self.state / "telemetry.sqlite"
        connection = sqlite3.connect(database)
        try:
            connection.execute("CREATE TABLE sync_results (business_date TEXT, status TEXT, transactions_synced INT, store_code TEXT, received_at TEXT)")
            connection.executemany("INSERT INTO sync_results VALUES (?,?,?,?,?)",
                                   [("2026-01-01", "success", 0, "SYNTHETIC", str(index)) for index in range(32)])
            connection.commit()
        finally:
            connection.close()
        original = database.read_bytes()
        result = inputs.accounting(database, "SYNTHETIC", date(2026, 1, 1), date(2026, 1, 2))
        self.assertEqual(result["status"], "observed")
        self.assertTrue(result["partial"])
        self.assertEqual(len(result["sync_runs"]), 30)
        self.assertEqual(result["sync_runs"][0]["transactions_synced"], 0)
        self.assertEqual(original, database.read_bytes())
        absent = inputs.accounting(database, "MISSING", date(2026, 1, 1), date(2026, 1, 2))
        self.assertEqual(absent["status"], "unknown")


class InventoryTests(unittest.TestCase):
    def document(self):
        return {"source": "synthetic-stock-count", "observed_at": "2026-01-01T10:00:00+07:00",
                "stock": [{"item": "rice", "site": "WH", "quantity": 0, "unit": "kg", "verified": True}]}

    def test_verified_zero_does_not_turn_unknown_restaurant_into_zero(self):
        result = inputs.inventory(self.document(), "rice")
        self.assertEqual(result["sites"]["WH"], {"status": "verified", "quantity": "0", "unit": "kg"})
        self.assertEqual(result["sites"]["REST"], {"status": "unknown"})
        self.assertIn("not independently", result["verification_basis"])

    def test_malformed_documents_rows_and_timestamps_are_rejected(self):
        documents = [[], {}, dict(self.document(), stock=[None]),
                     dict(self.document(), observed_at="2026-01-01T10:00:00"),
                     dict(self.document(), observed_at=(datetime.now(timezone.utc) + timedelta(days=1)).isoformat()),
                     dict(self.document(), source=" ")]
        for document in documents:
            with self.subTest(document=document), self.assertRaises(ValueError):
                inputs.inventory(document, "rice")

    def test_bad_quantities_duplicates_and_nonboolean_verification_do_not_pass(self):
        for quantity in (True, "NaN", "Infinity", -1, 100000001, "x", "1" * 100):
            document = self.document()
            document["stock"][0]["quantity"] = quantity
            with self.subTest(quantity=quantity), self.assertRaises(ValueError):
                inputs.inventory(document, "rice")
        document = self.document()
        document["stock"] *= 2
        with self.assertRaises(ValueError):
            inputs.inventory(document, "rice")
        document = self.document()
        document["stock"][0]["verified"] = "true"
        self.assertEqual(inputs.inventory(document, "rice")["sites"]["WH"], {"status": "unknown"})


class OptionalAdapterTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="mi-optional-adapter-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / "scripts").mkdir()
        self.original_cache = {name: sys.modules.get(name) for name in inputs._OPTIONAL_ADAPTERS}
        for name in inputs._OPTIONAL_ADAPTERS:
            sys.modules.pop(name, None)
        self.addCleanup(self.restore_cache)
        for patcher in (mock.patch.object(inputs.bridge, "ROOT", self.root, create=True),
                        mock.patch.object(inputs.bridge, "load_legacy"),
                        mock.patch.object(inputs, "_ADAPTER_FAILED", False)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def restore_cache(self):
        for name, value in self.original_cache.items():
            if value is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = value

    def test_adapter_symlink_cannot_execute_outside_runtime(self):
        outside = self.root / "outside.py"
        outside.write_text("raise AssertionError('must not execute')\n", encoding="utf-8")
        target = self.root / "scripts" / "google_marketing.py"
        try:
            target.symlink_to(outside)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"Symlink unavailable: {type(error).__name__}")
        with self.assertRaises(ValueError):
            inputs.private_adapter("google_marketing")

    def test_foreign_cached_adapter_is_rejected_before_use(self):
        target = self.root / "scripts" / "google_marketing.py"
        target.write_text("SYNTHETIC = True\n", encoding="utf-8")
        sys.modules["google_marketing"] = types.SimpleNamespace(__file__=str(self.root / "other.py"))
        with self.assertRaises(PermissionError):
            inputs.private_adapter("google_marketing")

    def test_failed_import_requires_restart_and_restores_search_path(self):
        target = self.root / "scripts" / "google_marketing.py"
        target.write_text("raise RuntimeError('synthetic failure')\n", encoding="utf-8")
        original_path = sys.path[:]
        with self.assertRaises(RuntimeError):
            inputs.private_adapter("google_marketing")
        self.assertEqual(original_path, sys.path)
        self.assertNotIn("google_marketing", sys.modules)
        target.write_text("raise AssertionError('retry must not execute')\n", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "Restart"):
            inputs.private_adapter("google_marketing")

    def test_exact_adapter_is_used_even_when_foreign_path_is_first(self):
        target = self.root / "scripts" / "google_marketing.py"
        target.write_text("ORIGIN = 'selected'\n", encoding="utf-8")
        foreign = self.root / "foreign"
        foreign.mkdir()
        (foreign / "google_marketing.py").write_text("raise AssertionError('foreign import')\n", encoding="utf-8")
        with mock.patch.object(sys, "path", [str(foreign), *sys.path]):
            self.assertEqual(inputs.private_adapter("google_marketing").ORIGIN, "selected")

    def test_marketing_scope_is_checked_before_loading_private_code(self):
        with mock.patch.object(inputs, "private_adapter") as loader:
            for arguments in (("", "synthetic", "website"), ("synthetic", "synthetic", "write")):
                with self.assertRaises(ValueError):
                    inputs.marketing(*arguments)
            loader.assert_not_called()


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.gettempdir()).resolve() / "synthetic-mi-root"
        self.resource = "accounts/123/locations/456/reviews/synthetic-review"
        self.review = {"name": self.resource, "reviewId": "synthetic-review", "starRating": "FOUR", "comment": "Synthetic review"}
        self.api = mock.Mock()
        self.api.mapping.return_value = {"456": {"parent": "accounts/123/locations/456"}}
        self.api.request.return_value = {"reviews": [copy.deepcopy(self.review)]}
        self.api.get.side_effect = lambda resource: copy.deepcopy(self.review)
        self.guard = types.SimpleNamespace(RUNTIME=self.root, LOCATIONS={"456": ("Synthetic location",)}, Google=lambda: self.api)
        for patcher in (mock.patch.object(reviews, "private_adapter", return_value=self.guard),
                        mock.patch.object(reviews.bridge, "ROOT", self.root, create=True)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_readback_receipt_records_identity_and_never_writes(self):
        result = reviews.verified_review("456")
        self.assertEqual(result["review_id"], "synthetic-review")
        self.assertEqual(result["source_resource"], self.resource)
        self.assertEqual(result["disposition"], "draft-review")
        self.assertEqual(result["public_writes"], 0)
        self.assertEqual(len(result["source_content_sha256"]), 64)
        self.assertIsNotNone(datetime.fromisoformat(result["checked_at"]).utcoffset())
        self.assertEqual([call[0] for call in self.api.method_calls], ["mapping", "request", "get"])

    def test_new_reply_on_readback_stops_drafting(self):
        self.review["reviewReply"] = {"comment": "Reply appeared after listing"}
        self.assertEqual(reviews.verified_review("456")["disposition"], "already-replied")
        self.review["reviewReply"] = {}
        self.assertEqual(reviews.verified_review("456")["disposition"], "already-replied")

    def test_wrong_mapping_cannot_trigger_provider_request(self):
        self.api.mapping.return_value["456"]["parent"] = "accounts/123/locations/999"
        with self.assertRaises(ValueError):
            reviews.verified_review("456")
        self.api.request.assert_not_called()

    def test_bad_readback_identity_or_shape_cannot_create_a_verified_receipt(self):
        bad = [dict(self.review, name=self.resource + "wrong"), dict(self.review, reviewId="other"),
               dict(self.review, comment=None), dict(self.review, starRating=["FOUR"]),
               dict(self.review, reviewReply="invalid")]
        for document in bad:
            with self.subTest(document=document):
                self.api.get.side_effect = None
                self.api.get.return_value = document
                with self.assertRaises(ValueError):
                    reviews.verified_review("456")

    def test_unavailable_rating_requires_manager_and_comment_truncation_is_visible(self):
        self.review.update(starRating="STAR_RATING_UNSPECIFIED", comment="x" * 5001)
        self.api.request.return_value["nextPageToken"] = "synthetic-next-page"
        result = reviews.verified_review("456")
        self.assertEqual(result["disposition"], "manager-review")
        self.assertTrue(result["comment_truncated"])
        self.assertEqual(len(result["comment"]), 5000)
        self.assertTrue(result["sample_scope"]["more_pages"])


if __name__ == "__main__":
    unittest.main()
