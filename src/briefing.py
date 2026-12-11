"""Build a local executive briefing from explicitly staged read-only exports."""

import argparse
from datetime import date, datetime, timezone
import json
from pathlib import Path
import sys
import unicodedata
from zoneinfo import ZoneInfo


DOMAINS = ("accounting", "marketing", "reviews", "inventory", "operations", "it")
MEMORY_LIMIT = 256_000


def safe_text(value, limit=300):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError("Missing or oversized briefing field")
    if any(unicodedata.category(character).startswith("C") for character in value):
        raise ValueError("Control or invisible characters in briefing input")
    return value.strip()


def classify(record, now):
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError("Briefing time must include a UTC offset")
    if record.get("status") == "complete":
        return "complete"
    if record.get("status") not in {"open", "blocked"}:
        raise ValueError("Unrecognized task status")
    if record.get("deadline") is None:
        return record["status"]
    due = datetime.fromisoformat(safe_text(record["deadline"], 50))
    if due.utcoffset() is None:
        raise ValueError("Deadline must include a UTC offset")
    if due.astimezone(timezone.utc) < now.astimezone(timezone.utc):
        return "overdue"
    if due.astimezone(now.tzinfo).date() == now.date():
        return "due_today"
    return record["status"]


def briefing(payload, now):
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError("Briefing time must include a UTC offset")
    if not isinstance(payload, dict) or not isinstance(payload.get("entries"), list) or len(payload["entries"]) > 500:
        raise ValueError("Expected a briefing export with at most 500 entries")
    if payload.get("mode") not in {"approved-export", "isolated-test"}:
        raise ValueError("The operator must identify the input scope")
    covered = payload.get("covered_domains")
    if not isinstance(covered, list) or any(not isinstance(domain, str) or domain not in DOMAINS for domain in covered) or len(set(covered)) != len(covered):
        raise ValueError("Invalid source coverage")
    partial = payload.get("partial")
    if type(partial) is not bool:
        raise ValueError("Source coverage must explicitly distinguish partial data")
    seen = set()
    missing = [domain for domain in DOMAINS if domain not in covered]
    groups = {name: {"coverage": ("partial" if partial else "staged") if name in covered else "unknown",
                     "counts": {status: 0 if name in covered else None for status in ("overdue", "due_today", "blocked", "open", "complete")}}
              for name in DOMAINS}
    priority = []
    for record in payload["entries"]:
        if not isinstance(record, dict):
            raise ValueError("Briefing entries must be objects")
        key = safe_text(record["id"], 80)
        domain = record["domain"]
        if key in seen or domain not in covered:
            raise ValueError("Duplicate record ID or entry from an unstaged domain")
        seen.add(key)
        scope = safe_text(record["scope"], 100)
        title = safe_text(record["title"])
        evidence = safe_text(record["source"])
        observed = datetime.fromisoformat(safe_text(record["observed_at"], 50))
        if observed.utcoffset() is None or observed.astimezone(timezone.utc) > now.astimezone(timezone.utc):
            raise ValueError("Source observation must be a valid past timestamp with UTC offset")
        status = classify(record, now)
        groups[domain]["counts"][status] += 1
        if status in {"overdue", "due_today", "blocked"}:
            basis = record.get("deadline_basis")
            if basis is not None:
                basis = safe_text(basis, 100)
            priority.append({"id": key, "domain": domain, "scope": scope, "status": status,
                             "title": title, "deadline": record.get("deadline"),
                             "deadline_basis": basis,
                             "source": evidence, "observed_at": observed.isoformat()})
    priority.sort(key=lambda item: (("overdue", "due_today", "blocked").index(item["status"]),
                                   datetime.fromisoformat(item["deadline"]).astimezone(timezone.utc) if item["deadline"] else now.astimezone(timezone.utc), item["id"]))
    return {"as_of": now.isoformat(), "mode": payload["mode"], "partial": partial or bool(missing),
            "source_partial": partial, "missing_domains": missing, "domains": groups,
            "priority_count": len(priority), "priority_truncated": len(priority) > 20, "priority": priority[:20]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--as-of", type=date.fromisoformat)
    parser.add_argument("--timezone", default="Asia/Ho_Chi_Minh")
    args = parser.parse_args()
    try:
        if not args.input.is_file() or args.input.is_symlink() or args.input.stat().st_size > MEMORY_LIMIT:
            raise ValueError("Use a bounded local export file")
        zone = ZoneInfo(args.timezone)
        now = datetime.now(zone)
        if args.as_of:
            now = datetime.combine(args.as_of, datetime.max.time(), zone)
        print(json.dumps(briefing(json.loads(args.input.read_text(encoding="utf-8")), now), ensure_ascii=False))
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Briefing input rejected: {type(error).__name__}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
