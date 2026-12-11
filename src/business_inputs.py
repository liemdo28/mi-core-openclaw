"""Read bounded local or legacy business sources without ledger or provider writes."""

import argparse
from contextlib import closing, redirect_stdout
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import importlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading

if __package__:
    from . import bridge
else:
    import bridge


_OPTIONAL_ADAPTERS = frozenset({"google_marketing", "gbp_reply_guard"})
_ADAPTER_LOCK = threading.RLock()
_ADAPTER_FAILED = False


def bounded_text(value, limit, label):
    if (not isinstance(value, str) or not value.strip() or len(value) > limit
            or any(ord(character) < 32 for character in value)):
        raise ValueError(f"Invalid {label}")
    return value


def private_adapter(name):
    """Load only a selected, regular private adapter before any adapter call.

    These modules are trusted executable code, not a sandbox. Failed imports
    may leave transitive state behind, so retrying in this process is blocked.
    """
    global _ADAPTER_FAILED
    if name not in _OPTIONAL_ADAPTERS:
        raise PermissionError("Unsupported private adapter")
    with _ADAPTER_LOCK:
        if _ADAPTER_FAILED:
            raise RuntimeError("Restart the process after a private adapter import failure")
        bridge.load_legacy()
        scripts = bridge.ROOT / "scripts"
        expected = bridge.contained_file(scripts / f"{name}.py", bridge.ROOT)
        if not expected.is_file():
            raise FileNotFoundError("Required private adapter is unavailable")
        cached = sys.modules.get(name)
        if cached is not None:
            origin = getattr(cached, "__file__", None)
            if not origin or Path(origin).resolve() != expected:
                raise PermissionError("Private adapter is cached from another installation")
            return cached
        original_path = sys.path[:]
        try:
            specification = importlib.util.spec_from_file_location(name, expected)
            if specification is None or specification.loader is None:
                raise ImportError("Private adapter cannot be loaded")
            module = importlib.util.module_from_spec(specification)
            sys.modules[name] = module
            sys.path.insert(0, str(scripts))
            with redirect_stdout(sys.stderr):
                specification.loader.exec_module(module)
            if Path(module.__file__).resolve() != expected:
                raise PermissionError("Private adapter origin changed during loading")
            return module
        except BaseException:
            _ADAPTER_FAILED = True
            sys.modules.pop(name, None)
            raise
        finally:
            sys.path[:] = original_path


def accounting(path, store, first, last):
    path = private_input(path)
    bounded_text(store, 100, "store")
    if type(first) is not date or type(last) is not date or last < first or (last - first).days > 92:
        raise ValueError("Choose a bounded accounting period")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as database:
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
    bounded_text(item, 200, "item")
    if not isinstance(document, dict):
        raise ValueError("Stock snapshot must be an object")
    observed = datetime.fromisoformat(bounded_text(document.get("observed_at"), 64, "observation timestamp"))
    if observed.utcoffset() is None:
        raise ValueError("Stock snapshot requires a time zone")
    if observed > datetime.now(timezone.utc):
        raise ValueError("Stock snapshot cannot be dated in the future")
    bounded_text(document.get("source"), 2000, "source reference")
    stocks = document.get("stock")
    if not isinstance(stocks, list) or len(stocks) > 500:
        raise ValueError("Invalid or oversized stock snapshot")
    sites = {}
    for row in stocks:
        if not isinstance(row, dict):
            raise ValueError("Stock rows must be objects")
        if row.get("item") != item:
            continue
        site = row["site"]
        if site not in ("WH", "REST") or site in sites:
            raise ValueError("Invalid or duplicate stock location")
        if row.get("verified") is not True or row.get("quantity") is None:
            sites[site] = {"status": "unknown"}
            continue
        raw_quantity = row["quantity"]
        if type(raw_quantity) not in (str, int, float, Decimal) or len(str(raw_quantity)) > 64:
            raise ValueError("Invalid stock quantity")
        try:
            quantity = Decimal(str(raw_quantity))
        except InvalidOperation as error:
            raise ValueError("Invalid stock quantity") from error
        if not quantity.is_finite() or quantity < 0 or quantity > 100000000:
            raise ValueError("Invalid stock quantity")
        unit = bounded_text(row.get("unit"), 50, "stock unit")
        sites[site] = {"status": "verified", "quantity": str(quantity), "unit": unit}
    return {"item": item, "source": document["source"], "observed_at": observed.isoformat(),
            "verification_basis": "operator-approved snapshot claims; source is not independently contacted",
            "sites": {site: sites.get(site, {"status": "unknown"}) for site in ("WH", "REST")}}


def marketing(account, brand, source):
    bounded_text(account, 200, "account alias")
    bounded_text(brand, 200, "brand")
    if not isinstance(source, str) or source not in {"website", "business_profile"}:
        raise ValueError("Unsupported marketing source")
    adapter = private_adapter("google_marketing")
    with redirect_stdout(sys.stderr):
        return adapter.report(bridge.ROOT, account, brand, source)


def private_input(path):
    path = Path(path).absolute()
    resolved = path.resolve()
    if (resolved != path or not resolved.is_relative_to(bridge.private_path("MI_PRIVATE_STATE"))
            or not resolved.is_file()):
        raise ValueError("Use an approved regular input file in MI_PRIVATE_STATE")
    return resolved


def private_output(path):
    path = Path(path).absolute()
    resolved = path.resolve()
    if (resolved != path or not resolved.is_relative_to(bridge.private_path("MI_PRIVATE_STATE"))
            or not resolved.parent.is_dir() or os.path.lexists(resolved)):
        raise ValueError("Use a new file within MI_PRIVATE_STATE without linked parents")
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
            result = accounting(args.db, args.store, args.first, args.last)
        elif args.command == "inventory":
            source = private_input(args.snapshot)
            if source.stat().st_size > 250000:
                raise ValueError("Snapshot exceeds the read budget")
            result = inventory(json.loads(source.read_text(encoding="utf-8")), args.item)
        else:
            result = marketing(args.account, args.brand, args.source)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    except Exception as error:
        print(f"Business input rejected: {type(error).__name__}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
