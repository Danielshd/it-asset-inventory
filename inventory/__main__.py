"""python -m inventory serve   |   python -m inventory seed-demo"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date

from .db import Database
from .models import AssetIn
from .service import Conflict, Inventory

# fmt: off
DEMO = [
    # tag, serial, model, category, bought, warranty end, assigned to
    ("LT-00101", "C02DEMO0001", "MacBook Pro 14", "laptop", "2024-03-01", "2027-03-01", "dana@example.com"),
    ("LT-00102", "C02DEMO0002", "MacBook Air 13", "laptop", "2023-01-15", "2026-01-15", None),
    ("LT-00103", "C02DEMO0003", "MacBook Pro 16", "laptop", "2024-06-10", "2027-06-10", "omer@example.com"),
    ("LT-00104", "PF3DEMO0004", "ThinkPad X1 Carbon", "laptop", "2022-09-01", "2025-09-01", None),
    ("MN-00201", "CN0DEMO0201", "Dell U2723QE", "monitor", "2023-05-20", "2026-05-20", "dana@example.com"),
    ("MN-00202", "CN0DEMO0202", "Dell U2723QE", "monitor", "2023-05-20", "2026-05-20", None),
    ("PH-00301", "F2LDEMO0301", "iPhone 15", "phone", "2024-01-05", "2026-01-05", "noa@example.com"),
]
# fmt: on


def seed_demo(inventory: Inventory) -> int:
    created = []
    for tag, serial, model, category, bought, warranty, owner in DEMO:
        item = AssetIn(
            asset_tag=tag,
            serial=serial,
            model=model,
            category=category,
            purchase_date=date.fromisoformat(bought),
            warranty_end=date.fromisoformat(warranty),
        )
        try:
            inventory.create(item, "demo")
        except Conflict:
            continue  # already there (seeded before, or a real asset with this tag): leave it alone
        created.append(tag)
        if owner:
            inventory.assign(tag, owner, "demo")
    if "LT-00104" in created:  # only ever change assets this run created
        inventory.set_status("LT-00104", "repair", "demo", "battery swelling")
    return len(created)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="inventory")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="run the web app and API")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8080)
    sub.add_parser("seed-demo", help="add a few example assets")
    args = parser.parse_args(argv)

    inventory = Inventory(Database(os.environ.get("DATABASE_PATH", "inventory.db")))
    if args.command == "seed-demo":
        print(f"Added {seed_demo(inventory)} demo assets")
        return 0

    api_key = os.environ.get("INVENTORY_API_KEY", "")
    if len(api_key) < 16:
        print("Set INVENTORY_API_KEY to a random value of at least 16 characters.", file=sys.stderr)
        return 2

    import uvicorn

    from .app import create_app

    uvicorn.run(create_app(inventory, api_key), host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
