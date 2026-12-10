"""Stage a bounded snapshot of the authorized Asana owner's incomplete tasks."""

import argparse
from datetime import date, datetime, time
import json
from pathlib import Path
import sys
import unicodedata
from zoneinfo import ZoneInfo

import bridge


def label(value, fallback, limit):
    text = "".join(" " if unicodedata.category(char).startswith("C") else char for char in (value or ""))
    return (" ".join(text.split())[:limit].strip() or fallback)


def export(account, zone):
    bridge.load_legacy()
    if ("asana", account, None) not in bridge.saved_connections():
        raise PermissionError("The operator has not connected this account")

    def approve(tool, details):
        if tool != "service_read" or details.get("provider") != "asana" or details.get("account") != account:
            raise PermissionError("Only the selected Asana read grant is accepted")
        if not bridge.operator_access.allowed(bridge.ROOT, tool, details):
            raise PermissionError("The retained operator grant does not allow Asana reads")

    def read(operation, **params):
        return bridge.connected_services.read(
            {"provider": "asana", "account": account, "operation": operation, "params": params},
            bridge.ROOT, approve,
        )

    checked = datetime.now(zone)
    owner = read("identity")["data"]["data"]
    workspaces = owner.get("workspaces", [])
    if not workspaces:
        raise ValueError("No workspaces visible to the chosen account")
    rows = {}
    complete = len(workspaces) <= 3
    for workspace in workspaces[:3]:
        page = read("assigned_tasks", workspace=workspace["gid"], assignee=owner["gid"], limit=25)
        complete &= not page["partial"]
        for task in page["data"]["data"]:
            if task.get("completed"):
                continue
            ident = task["gid"]
            entry = {
                "id": "asana:" + ident, "domain": "operations", "status": "open",
                "scope": label(workspace.get("name"), "Asana workspace", 100),
                "title": label(task.get("name"), "Untitled Asana task", 300),
                "source": "https://app.asana.com/0/0/" + ident,
                "observed_at": checked.isoformat(),
            }
            if task.get("due_at"):
                entry["deadline"] = task["due_at"]
                entry["deadline_basis"] = "asana-timestamp"
            elif task.get("due_on"):
                entry["deadline"] = datetime.combine(
                    date.fromisoformat(task["due_on"]), time.max, zone
                ).isoformat()
                entry["deadline_basis"] = f"asana-date-only:{zone.key}"
            rows.setdefault(ident, entry)
    return {"mode": "approved-export", "covered_domains": ["operations"],
            "partial": not complete, "entries": list(rows.values())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--timezone", required=True, help="Time zone for date-only Asana deadlines.")
    args = parser.parse_args()
    try:
        destination = args.output.resolve()
        root = bridge.private_path("MI_PRIVATE_STATE")
        if not destination.is_relative_to(root) or args.output.is_symlink() or destination.exists():
            raise ValueError("Use a new output file inside MI_PRIVATE_STATE")
        data = export(args.account, ZoneInfo(args.timezone))
        with destination.open("x", encoding="utf-8") as output:
            json.dump(data, output, ensure_ascii=False)
        print(f"Asana export: {len(data['entries'])} open tasks; partial={data['partial']}")
    except Exception as error:
        print(f"Asana export failed: {type(error).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
