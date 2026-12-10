"""Refresh the private Asana briefing under the native OpenClaw scheduler."""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

import asana_export
import briefing
import bridge


def save_private(destination, value):
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent, delete=False) as file:
        pending = Path(file.name)
        json.dump(value, file, ensure_ascii=False, indent=2)
    try:
        os.replace(pending, destination)
    finally:
        pending.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", required=True)
    parser.add_argument("--timezone", required=True)
    args = parser.parse_args()
    try:
        state = bridge.private_path("MI_PRIVATE_STATE")
        destination = state / "operations-latest.json"
        if destination.is_symlink() or (destination.exists() and not destination.is_file()):
            raise ValueError("Unsafe briefing destination")
        zone = ZoneInfo(args.timezone)
        snapshot = asana_export.export(args.account, zone)
        result = briefing.briefing(snapshot, datetime.now(zone))
        counts = result["domains"]["operations"]["counts"]
        save_private(destination, result)
        print(json.dumps({"status": "observed", "covered_tasks": sum(counts.values()),
                          "overdue": counts["overdue"], "due_today": counts["due_today"],
                          "partial": result["partial"], "external_delivery": False}))
    except Exception as error:
        print(f"Operations snapshot failed; prior receipt retained: {type(error).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
