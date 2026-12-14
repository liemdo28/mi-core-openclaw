"""Stage a bounded snapshot of the authorized Asana owner's incomplete tasks."""

import argparse
from datetime import date, datetime, time
import json
import os
from pathlib import Path
import re
import sys
import unicodedata
from zoneinfo import ZoneInfo

if __package__:
    from . import bridge
else:
    import bridge


WORKSPACE_LIMIT = 3
TASK_PAGE_LIMIT = 25


def label(value, fallback, limit):
    if value is not None and not isinstance(value, str):
        raise ValueError("Asana labels must be text or null")
    text = "".join(" " if unicodedata.category(char).startswith("C") else char for char in (value or ""))
    return (" ".join(text.split())[:limit].strip() or fallback)


def gid(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,40}", value):
        raise ValueError("Invalid Asana object identifier")
    return value


def response_data(response):
    if not isinstance(response, dict) or not isinstance(response.get("data"), dict):
        raise ValueError("Malformed Asana adapter response")
    partial = response.get("partial")
    if partial is not None and type(partial) is not bool:
        raise ValueError("Invalid Asana pagination status")
    return response["data"], partial


def write_new_private(destination, data):
    """Create a private export exclusively; remove our file if writing fails."""
    root = bridge.private_path("MI_PRIVATE_STATE")
    destination = Path(destination).absolute()
    if destination.resolve() != destination or not destination.is_relative_to(root) or not destination.parent.is_dir():
        raise ValueError("Use a new regular output file inside MI_PRIVATE_STATE")
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False) + "\n"
    descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    identity = os.fstat(descriptor)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as output:
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
    except BaseException:
        try:
            current = destination.lstat()
            if (current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino):
                destination.unlink()
        except FileNotFoundError:
            pass
        raise


def export(account, zone):
    if not isinstance(account, str) or not account.strip() or not isinstance(zone, ZoneInfo):
        raise ValueError("Choose an explicit account and an IANA reporting time zone")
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
    identity, identity_partial = response_data(read("identity"))
    owner = identity.get("data")
    if not isinstance(owner, dict):
        raise ValueError("Malformed Asana identity")
    owner_id = gid(owner.get("gid"))
    workspaces = owner.get("workspaces")
    if not isinstance(workspaces, list) or not workspaces:
        raise ValueError("No workspaces visible to the chosen account")
    rows = {}
    reasons = set()
    if identity_partial is not False or identity.get("next_page") is not None:
        reasons.add("workspace_coverage_unconfirmed")
    if len(workspaces) > WORKSPACE_LIMIT:
        reasons.add("workspace_limit")
    seen_workspaces = set()
    for workspace in workspaces[:WORKSPACE_LIMIT]:
        if not isinstance(workspace, dict):
            raise ValueError("Malformed Asana workspace")
        workspace_id = gid(workspace.get("gid"))
        if workspace_id in seen_workspaces:
            raise ValueError("Duplicate Asana workspace")
        seen_workspaces.add(workspace_id)
        page, page_partial = response_data(read("assigned_tasks", workspace=workspace_id, assignee=owner_id, limit=TASK_PAGE_LIMIT))
        tasks = page.get("data")
        if not isinstance(tasks, list):
            raise ValueError("Malformed Asana task page")
        if page_partial is not False:
            reasons.add("task_coverage_unconfirmed")
        if page.get("next_page") is not None:
            reasons.add("additional_task_page")
        if len(tasks) > TASK_PAGE_LIMIT or (len(tasks) == TASK_PAGE_LIMIT and "next_page" not in page):
            reasons.add("task_page_limit")
        for task in tasks[:TASK_PAGE_LIMIT]:
            if not isinstance(task, dict) or type(task.get("completed")) is not bool:
                raise ValueError("Task completion status must be explicit")
            if task["completed"]:
                continue
            ident = gid(task.get("gid"))
            entry = {
                "id": "asana:" + ident, "domain": "operations", "status": "open",
                "scope": label(workspace.get("name"), "Asana workspace", 100),
                "title": label(task.get("name"), "Untitled Asana task", 300),
                "source": "https://app.asana.com/0/0/" + ident,
                "observed_at": checked.isoformat(),
            }
            if task.get("due_at") is not None:
                if not isinstance(task["due_at"], str) or not task["due_at"]:
                    raise ValueError("Invalid Asana timestamp deadline")
                deadline = datetime.fromisoformat(task["due_at"])
                if deadline.utcoffset() is None:
                    raise ValueError("Asana timestamp deadlines must include a UTC offset")
                entry["deadline"] = deadline.isoformat()
                entry["deadline_basis"] = "asana-timestamp"
            elif task.get("due_on") is not None:
                if not isinstance(task["due_on"], str) or not task["due_on"]:
                    raise ValueError("Invalid Asana date-only deadline")
                entry["deadline"] = datetime.combine(
                    date.fromisoformat(task["due_on"]), time.max, zone
                ).isoformat()
                entry["deadline_basis"] = f"asana-date-only:{zone.key}"
            rows.setdefault(ident, entry)
    return {"mode": "approved-export", "covered_domains": ["operations"],
            "partial": bool(reasons), "partial_reasons": sorted(reasons),
            "source_scope": "selected-account assigned incomplete Asana tasks",
            "coverage": {"workspaces_visible": len(workspaces), "workspaces_read": len(seen_workspaces),
                         "workspace_limit": WORKSPACE_LIMIT, "task_page_limit": TASK_PAGE_LIMIT,
                         "pages_per_workspace": 1},
            "entries": list(rows.values())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--timezone", required=True, help="Time zone for date-only Asana deadlines.")
    args = parser.parse_args()
    try:
        destination = args.output.absolute()
        root = bridge.private_path("MI_PRIVATE_STATE")
        if destination.resolve() != destination or not destination.is_relative_to(root) or os.path.lexists(destination):
            raise ValueError("Use a new output file inside MI_PRIVATE_STATE")
        data = export(args.account, ZoneInfo(args.timezone))
        write_new_private(destination, data)
        print(f"Asana export: {len(data['entries'])} open tasks; partial={data['partial']}")
    except Exception as error:
        print(f"Asana export failed: {type(error).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
