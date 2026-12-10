"""Stage one verified review for private editorial work; never publish a reply."""

import argparse
import importlib
import json
from pathlib import Path
import re
import sys

import bridge


def verified_review(location):
    bridge.load_legacy()
    guard = importlib.import_module("gbp_reply_guard")
    if Path(guard.__file__).resolve() != (bridge.ROOT / "scripts" / "gbp_reply_guard.py").resolve():
        raise PermissionError("Review adapter does not belong to the selected private runtime")
    if Path(guard.RUNTIME).resolve() != bridge.ROOT or location not in guard.LOCATIONS:
        raise PermissionError("Use an explicitly allowed location from this installation")
    api = guard.Google()
    mapping = api.mapping()
    parent = mapping[location]["parent"]
    if not re.fullmatch(r"accounts/[0-9]+/locations/" + re.escape(location), parent):
        raise ValueError("Location mapping did not match the requested ID")
    reviews = api.request(
        "https://mybusiness.googleapis.com/v4/" + parent + "/reviews?pageSize=10&orderBy=updateTime%20desc"
    )["reviews"]
    candidates = [
        review for review in reviews
        if re.fullmatch(r"[A-Za-z0-9_-]{1,256}", review.get("reviewId", ""))
        and isinstance(review.get("comment"), str) and review["comment"].strip()
    ]
    if not candidates:
        raise ValueError("No review with text in the selected sample")
    selected = next((review for review in candidates if not review.get("reviewReply")), candidates[0])
    identity = selected["reviewId"]
    resource = parent + "/reviews/" + identity
    review = api.get(resource)
    if review.get("reviewId") != identity or review.get("name") != resource:
        raise ValueError("Review readback did not match the requested resource")
    handled = bool(review.get("reviewReply"))
    return {
        "mode": "private-draft-only", "checked_at": guard.stamp(), "location": guard.LOCATIONS[location][0],
        "location_id": location, "review_id": identity, "source_resource": resource,
        "rating": review["starRating"], "comment": review["comment"][:5000], "already_replied": handled,
        "disposition": "already-replied" if handled else (
            "manager-review" if review["starRating"] in {"ONE", "TWO", "THREE"} else "draft-review"
        ),
        "public_writes": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--location", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        destination = args.output.resolve()
        private_state = bridge.private_path("MI_PRIVATE_STATE")
        if not destination.is_relative_to(private_state) or args.output.is_symlink() or destination.exists():
            raise ValueError("Use a new file within MI_PRIVATE_STATE")
        result = verified_review(args.location)
        with destination.open("x", encoding="utf-8") as output:
            json.dump(result, output, ensure_ascii=False)
        print(f"Verified one review; disposition={result['disposition']}; public writes=0")
    except Exception as error:
        print(f"Review read failed: {type(error).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
