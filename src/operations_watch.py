"""Refresh the private Asana briefing under the native OpenClaw scheduler."""

import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

if __package__:
    from . import asana_export, briefing, bridge
else:
    import asana_export
    import briefing
    import bridge


def private_destination(destination):
    root = bridge.private_path("MI_PRIVATE_STATE")
    destination = Path(destination).absolute()
    if destination.resolve() != destination or not destination.is_relative_to(root) or not destination.parent.is_dir():
        raise ValueError("Snapshot destination must stay in its configured private directory")
    if destination.is_symlink() or (destination.exists() and not destination.is_file()):
        raise ValueError("Unsafe snapshot destination")
    return destination


def json_text(value):
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def save_private(destination, value):
    destination = private_destination(destination)
    payload = json_text(value)
    pending = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=destination.parent, delete=False) as file:
            pending = Path(file.name)
            file.write(payload)
            file.flush()
            os.fsync(file.fileno())
        private_destination(destination)
        os.replace(pending, destination)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def previous_success(destination, attempted):
    """Read only the bounded prior receipt timestamp; do not treat it as fresh."""
    if not destination.exists() or destination.stat().st_size > briefing.MEMORY_LIMIT:
        return None
    try:
        value = json.loads(destination.read_text(encoding="utf-8"))
        observed = datetime.fromisoformat(value["as_of"])
        if observed.utcoffset() is not None and observed.astimezone(timezone.utc) <= attempted.astimezone(timezone.utc):
            return observed.isoformat()
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


@contextmanager
def refresh_lock(state, timeout=1.0):
    """Serialize refresh processes with an OS-released SQLite transaction."""
    if type(timeout) not in (int, float) or not 0 <= timeout <= 5:
        raise ValueError("Use a refresh lock timeout between zero and five seconds")
    destination = private_destination(state / "operations-refresh-lock.sqlite")
    try:
        descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        private_destination(destination)
    else:
        os.close(descriptor)
    # The regular database may persist between runs. Ownership is the live
    # transaction, never the existence of this file or a stored process ID.
    with closing(sqlite3.connect(destination.as_uri() + "?mode=rw", uri=True,
                                 timeout=timeout, isolation_level=None)) as connection:
        try:
            try:
                connection.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as error:
                if getattr(error, "sqlite_errorcode", 0) & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise RuntimeError("Another operations refresh holds the private lock") from error
                raise
            yield
        finally:
            if connection.in_transaction:
                connection.rollback()


def refresh(account, zone, *, lock_timeout=1.0):
    state = bridge.private_path("MI_PRIVATE_STATE")
    # Acquire before publishing any attempt status. A rejected second process
    # must not overwrite the active process's receipt or enter its adapters.
    with refresh_lock(state, lock_timeout):
        return _refresh_locked(state, account, zone)


def _refresh_locked(state, account, zone):
    destination = private_destination(state / "operations-latest.json")
    receipt = private_destination(state / "operations-refresh-status.json")
    attempted = datetime.now(zone)
    last_success = previous_success(destination, attempted)
    status = {"status": "refreshing", "attempted_at": attempted.isoformat(),
              "last_success_at": last_success, "snapshot_current": False,
              "external_delivery": False}
    # Publish before any adapter call so interruption cannot leave an old
    # successful attempt masquerading as the current refresh result.
    save_private(receipt, status)
    try:
        snapshot = asana_export.export(account, zone)
        result = briefing.briefing(snapshot, datetime.now(zone))
        counts = result["domains"]["operations"]["counts"]
        save_private(destination, result)
        status.update(status="observed", last_success_at=result["as_of"], snapshot_current=True,
                      snapshot_sha256=hashlib.sha256(json_text(result).encode("utf-8")).hexdigest(),
                      partial=result["partial"], source_partial=result["source_partial"])
        save_private(receipt, status)
        return {"status": "observed", "covered_tasks": sum(counts.values()),
                "overdue": counts["overdue"], "due_today": counts["due_today"],
                "partial": result["partial"], "source_partial": result["source_partial"],
                "external_delivery": False}
    except Exception as error:
        status.update(status="failed", snapshot_current=False, error_type=type(error).__name__)
        status.pop("snapshot_sha256", None)
        try:
            save_private(receipt, status)
        except Exception:
            error.add_note("The failed refresh receipt could not be persisted; inspect local status before using the prior snapshot.")
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", required=True)
    parser.add_argument("--timezone", required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(refresh(args.account, ZoneInfo(args.timezone))))
    except Exception as error:
        print(f"Operations snapshot failed; prior data may be stale. Check operations-refresh-status.json: {type(error).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
