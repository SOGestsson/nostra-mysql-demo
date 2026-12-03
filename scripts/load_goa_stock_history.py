#!/usr/bin/env python3
"""Replace Goa weekly stock history (m7_stock_week) from one extract.

Usage: load_goa_stock_history.py <stockhist.csv>

The file is a tab separated UTF-8 (BOM) snapshot with one row per item and week:
ItemId, WeekStart, WeekEnd, StockEndOfWeek, MinStock, DaysZeroOrBelow, InQty,
OutQty. Quantities are in the item's inventory unit, the same unit as stock
and sales. Refuses every database except goa.
"""

from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.m7_schema import replace_stock_history
from scripts.reload_goa_extracts import connect, rows


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: load_goa_stock_history.py <stockhist.csv>", file=sys.stderr)
        return 2
    path = pathlib.Path(sys.argv[1])
    if not path.exists():
        print(f"{path} not found", file=sys.stderr)
        return 2
    data = rows(path.parent, path.name)
    conn = connect()
    try:
        counts = replace_stock_history(conn, data)
    finally:
        conn.close()
    print(f"goa stock history: {counts['inserted_rows']} weeks for {counts['items']} items")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
