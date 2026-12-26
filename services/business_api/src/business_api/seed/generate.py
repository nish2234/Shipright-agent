"""Seed the database (same code path as POST /v1/admin/reset).

Usage:
    python -m business_api.seed.generate                     # base dataset + demo personas
    python -m business_api.seed.generate --base empty        # tenants + products only
    python -m business_api.seed.generate --overlay file.yaml # + scenario overlay (docs/API.md §2.4)
    python -m business_api.seed.generate --dry-run           # build + print counts, no DB

carrier-mock is synced if it's running (CARRIER_API_URL); otherwise a warning is printed.
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx
import yaml

from ..carrier import CarrierClient
from ..config import get_settings
from ..schemas import SeedOverlay
from .dataset import SeedError, build_dataset


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Seed ShipRight business data")
    p.add_argument("--base", choices=["default", "empty"], default="default")
    p.add_argument("--overlay", type=Path, help="YAML file with a SeedOverlay")
    p.add_argument("--dry-run", action="store_true", help="build the dataset without touching the DB")
    args = p.parse_args(argv)

    overlay = None
    if args.overlay:
        overlay = SeedOverlay.model_validate(yaml.safe_load(args.overlay.read_text()))
    settings = get_settings()

    if args.dry_run:
        try:
            ds = build_dataset(base=args.base, overlay=overlay, now=datetime.now(UTC), seed=settings.seed)
        except SeedError as e:
            print(f"seed error: {e}", file=sys.stderr)
            return 2
        for table, n in ds.counts().items():
            print(f"  {table:<12} {n}")
        return 0

    from ..db import new_session
    from .loader import reset

    http = httpx.Client(base_url=settings.carrier_api_url, timeout=10.0)
    carrier = CarrierClient(http, admin_key=settings.admin_api_key)
    try:
        with new_session() as session:
            counts, warnings = reset(session, carrier, base=args.base, overlay=overlay, seed=settings.seed)
    except SeedError as e:
        print(f"seed error: {e}", file=sys.stderr)
        return 2
    finally:
        http.close()

    print("seeded:")
    for table, n in counts.items():
        print(f"  {table:<12} {n}")
    for w in warnings:
        print(f"warning: {w}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
