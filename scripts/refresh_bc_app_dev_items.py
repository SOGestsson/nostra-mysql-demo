#!/usr/bin/env python3
"""Populate bc_app_dev_items for smart_stock (or pass logical db name)."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import db as db_module
from app.bc_app_dev import refresh_bc_app_dev_items


def main() -> int:
    parser = argparse.ArgumentParser(description="Refresh bc_app_dev item selection")
    parser.add_argument("database", nargs="?", default="smart_stock", help="Logical database name")
    args = parser.parse_args()
    with db_module.connection(args.database) as conn:
        result = refresh_bc_app_dev_items(conn)
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())