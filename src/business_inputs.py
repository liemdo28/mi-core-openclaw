"""Read bounded local or legacy business sources without ledger or provider writes."""

import argparse
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import importlib
import json
from pathlib import Path
import sqlite3
import sys

import bridge


def accounting(path, store, first, last):
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5) as database:
        database.execute("PRAGMA query_only=ON")
        records = database.execute(
            "SELECT business_date, status, transactions_synced FROM sync_results "
            "WHERE store_code = ? AND business_date BETWEEN ? AND ? "
            "ORDER BY business_date DESC, received_at DESC LIMIT 31",
            (store, first.isoformat(), last.isoformat()),
        ).fetchall()
    return {"scope": "sync telemetry only; does not prove posted transactions or invoice payment",
            "status": "observed" if records else "unknown", "store": store,
            "first": first.isoformat(), "last": last.isoformat(), "partial": len(records) > 30,
            "sync_runs": [{"date": day, "status": status, "transactions_synced": counted}
                          for day, status, counted in records[:30]]}


def inventory(document, item):
    observed = datetime.fromisoformat(document["observed_at"])
    if observed.utcoffset() is None:
        raise ValueError("Stock snapshot requires a time zone")
    if observed > datetime.now(timezone.utc):
        raise ValueError("Stock snapshot cannot be dated in the future")
    if not isinstance(document.get("source"), str) or not document["source"].strip():
        raise ValueError("Stock snapshot requires a verified source reference")
    stocks = document["stock"]
    if not isinstance(stocks, list) or len(stocks) > 500:
        raise ValueError("Invalid or oversized stock snapshot")
    sites = {}
    for row in stocks:
        if row.get("item") != item:
            continue
        site = row["site"]
        if site not in ("WH", "REST") or site in sites:
            raise ValueError("Invalid or duplicate stock location")
        if row.get("verified") is not True or row.get("quantity") is None:
            sites[site] = {"status": "unknown"}
            continue
        quantity = Decimal(str(row["quantity"]))
        if not quantity.is_finite() or quantity < 0 or quantity > 100000000:
            raise ValueError("Invalid stock quantity")
        unit = row["unit"]
        if not isinstance(unit, str) or not unit.strip() or len(unit) > 50:
            raise ValueError("Stock unit must be explicit")
        sites[site] = {"status": "verified", "quantity": str(quantity), "unit": unit}
    return {"item": item, "source": document["source"], "observed_at": observed.isoformat(),
            "sites": {site: sites.get(site, {"status": "unknown"}) for site in ("WH", "REST")}}


def marketing(account, brand, source):
    bridge.load_legacy()
    adapter = importlib.import_module("google_marketing")
    if Path(adapter.__file__).resolve() != (bridge.ROOT / "scripts" / "google_marketing.py").resolve():
        raise PermissionError("Marketing adapter is not the selected private adapter")
    return adapter.report(bridge.ROOT, account, brand, source)


def private_input(path):
    resolved = path.resolve()
    if not resolved.is_relative_to(bridge.private_path("MI_PRIVATE_STATE")) or path.is_symlink() or not resolved.is_file():
        raise ValueError("Use an approved regular input file in MI_PRIVATE_STATE")
    return resolved


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    qb = subcommands.add_parser("accounting")
    qb.add_argument("--db", type=Path, required=True)
    qb.add_argument("--store", required=True)
    qb.add_argument("--first", type=date.fromisoformat, required=True)
    qb.add_argument("--last", type=date.fromisoformat, required=True)
    stock = subcommands.add_parser("inventory")
    stock.add_argument("--snapshot", type=Path, required=True)
    stock.add_argument("--item", required=True)
    market = subcommands.add_parser("marketing")
    market.add_argument("--account", required=True)
    market.add_argument("--brand", required=True)
    market.add_argument("--source", choices=("website", "business_profile"), required=True)
    args = parser.parse_args()
    try:
        if args.command == "accounting":
            if args.last < args.first or (args.last - args.first).days > 92:
                raise ValueError("Choose a bounded accounting period")
            result = accounting(private_input(args.db), args.store, args.first, args.last)
        elif args.command == "inventory":
            source = private_input(args.snapshot)
            if source.stat().st_size > 250000:
                raise ValueError("Snapshot exceeds the read budget")
            result = inventory(json.loads(source.read_text(encoding="utf-8")), args.item)
        else:
            result = marketing(args.account, args.brand, args.source)
        print(json.dumps(result, ensure_ascii=False))
    except (OSError, KeyError, TypeError, ValueError, PermissionError, InvalidOperation, sqlite3.Error) as error:
        print(f"Business input rejected: {type(error).__name__}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
