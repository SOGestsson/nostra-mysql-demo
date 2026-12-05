#!/usr/bin/env python3
"""Replace Goa test extracts. Refuses every database except goa.

Sales stay in item_histories, including negative months (returns). Production
usage goes only to m7_production_usage. qty_on_order is Ordered (purchase
orders). OnOrder is open sales demand and is not stored. Markaðsinngrip qty is
the SPASALESCAMP figure already in the file; do not sum FORECASTSALES.
Sales, stock, and production usage are inventory units. MOQ and order multiple
are purchase units. SupplyOrders_goa.txt (or supplyorders.csv), when present,
replaces m7_supply_order with the ERP supply snapshot: planned (MRP) and firmed
production and purchase lines, qty in the inventory unit. Level is Planned,
PlannedApproved, Firmed, Scheduled, Confirmed, or Started. The stock
projection on the item chart lands each line on its date (ConfirmedDate when
set); without the file it falls back to the Ordered total at today plus the
lead time. stockhist.csv (or StockHistory_goa.txt), when present, replaces
m7_stock_week: one row per item and week, stock at week end and the week's
lowest stock, in the inventory unit. The chart draws that history on the same
line as the projection, and both stay hidden when stock is switched off.
Files are UTF-8 with a BOM. ITEMIDABCREVENUE.txt, when
present, reloads the revenue ABC (1=A, 2=B, 3=C) for forecast classes B and C
only. Those are the end items. Every other forecast class is left without a
revenue letter. The letter is not the forecast class. Item safety choices in
m7_item_safety are left as the planner set them.
"""

from __future__ import annotations

import os
import pathlib
import sys
from datetime import date

import mysql.connector

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.m7_schema import assert_m7_database_allowed, create_m7_tables, replace_stock_history, replace_supply_orders

DATABASE = "goa"


def _password() -> str:
    password = os.getenv("MASTER_DB_PASSWORD", "").strip()
    if password:
        return password
    text = (ROOT / "app" / "db.py").read_text()
    marker = 'MASTER_DB_PASSWORD", "'
    start = text.find(marker)
    if start < 0:
        raise SystemExit("MASTER_DB_PASSWORD is required")
    start += len(marker)
    end = text.find('"', start)
    return text[start:end]


def connect():
    assert_m7_database_allowed(DATABASE)
    return mysql.connector.connect(
        host=os.getenv("MASTER_DB_HOST", "100.108.73.62"),
        port=int(os.getenv("MASTER_DB_PORT", "4406")),
        user=os.getenv("MASTER_DB_USER", "root"),
        password=_password(),
        database=DATABASE,
        connection_timeout=30,
    )


def rows(folder: pathlib.Path, name: str) -> list[dict[str, str]]:
    text = (folder / name).read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    if not lines:
        return []
    header = lines[0].split("\t")
    parsed = []
    for line in lines[1:]:
        if not line:
            continue
        # A name that contains a quote is exported as one quoted line, with quotes doubled.
        if line.startswith('"') and line.endswith('"') and line[1:-1].count("\t") == len(header) - 1:
            line = line[1:-1].replace('""', '"')
        parts = line.split("\t")
        if len(parts) < len(header):
            parts.extend([""] * (len(header) - len(parts)))
        parsed.append(dict(zip(header, parts[: len(header)])))
    return parsed


def revenue_letter(value) -> str | None:
    """AX ABCREVENUE: 0=A, 1=B, 2=C, 3=D, and so on."""
    text = blank(value)
    if text is None:
        return None
    if text.upper() in "ABCDEFG":
        return text.upper()
    try:
        number = int(float(text))
    except ValueError:
        return None
    if 0 <= number <= 6:
        return "ABCDEFG"[number]
    return None


def blank(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if text == "" or text.upper() == "NULL":
        return None
    return text


def num(value):
    text = blank(value)
    if text is None:
        return None
    return float(text.replace(",", "."))


SUPPLY_FILES = ("SupplyOrders_goa.txt", "supplyorders.csv", "SupplyOrders.txt")


STOCK_HISTORY_FILES = ("StockHistory_goa.txt", "stockhist.csv", "StockHistory.txt")


def stock_history_rows(folder: pathlib.Path) -> list[dict] | None:
    """Rows of the weekly stock snapshot, or None when no file is in the folder."""
    for name in STOCK_HISTORY_FILES:
        if (folder / name).exists():
            return rows(folder, name)
    return None


def supply_order_rows(folder: pathlib.Path) -> list[dict] | None:
    """Rows of the supply snapshot, or None when no supply file is in the folder."""
    for name in SUPPLY_FILES:
        if (folder / name).exists():
            return rows(folder, name)
    return None


def month_key(row: dict, year_key: str, month_key_name: str, qty_key: str):
    item = blank(row.get("ItemId") or row.get("ReceivingItemId"))
    year = int(float(row[year_key]))
    month = int(float(row[month_key_name]))
    if month < 1 or month > 12:
        raise ValueError(f"bad month {month} for {item}")
    return item, year, month, num(row.get(qty_key))


def summed(data: list[dict], year_key: str, month_key_name: str, qty_key: str) -> dict[tuple, float]:
    found: dict[tuple, float] = {}
    for row in data:
        item, year, month, qty = month_key(row, year_key, month_key_name, qty_key)
        if not item or qty is None:
            continue
        key = (item, year, month)
        found[key] = found.get(key, 0.0) + qty
    return found


def reload(folder: pathlib.Path) -> dict:
    items = rows(folder, "items.csv")
    classes = rows(folder, "class.csv")
    stock = rows(folder, "stock.csv")
    links = rows(folder, "Sparepair.csv")
    sales = summed(rows(folder, "Goa2021sala.csv"), "Year", "Month", "SalesQty")
    market = summed(rows(folder, "markadsinngrip.csv"), "Year", "Month", "Qty")
    usage = summed(rows(folder, "produsage.csv"), "Year", "Month", "ProductionUsageQty")
    supply = supply_order_rows(folder)
    stock_history = stock_history_rows(folder)
    item_type = {blank(row.get("ItemId")): blank(row.get("ItemType")) for row in classes}

    conn = connect()
    try:
        create_m7_tables(conn)
        master = mysql.connector.connect(
            host=os.getenv("MASTER_DB_HOST", "100.108.73.62"),
            port=int(os.getenv("MASTER_DB_PORT", "4406")),
            user=os.getenv("MASTER_DB_USER", "root"),
            password=_password(),
            connection_timeout=20,
        )
        with master.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM consumables.items")
            consumables_before = cursor.fetchone()[0]
        master.close()

        with conn.cursor() as cursor:
            cursor.execute("SELECT id, item_number FROM items")
            ids = {str(number): item_id for item_id, number in cursor.fetchall()}
            inserted = 0
            updated = 0
            for row in items:
                item_number = blank(row.get("ItemId"))
                if not item_number:
                    continue
                values = (
                    blank(row.get("VendorName")),
                    num(row.get("CostPrice")),
                    blank(row.get("ItemGroup")),
                    blank(row.get("ItemName")) or item_number,
                    num(row.get("PurchaseLeadTimeDays")),
                    num(row.get("MOQ")),
                    num(row.get("OrderMultiple")),
                    blank(row.get("PurchaseStopped")),
                    item_type.get(item_number),
                    item_number,
                )
                if item_number in ids:
                    cursor.execute(
                        """
                        UPDATE items SET
                            vendor_name=%s, price=%s, product_group_name=%s, description=%s,
                            del_time=%s, moq=%s, order_multiple=%s, innkaupum_haett=%s, item_type=%s
                        WHERE item_number=%s
                        """,
                        values,
                    )
                    updated += 1
                else:
                    cursor.execute(
                        """
                        INSERT INTO items (
                            vendor_name, price, product_group_name, description,
                            del_time, moq, order_multiple, innkaupum_haett, item_type,
                            item_number, organisation, service_level
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'goa', 0.95)
                        """,
                        values,
                    )
                    ids[item_number] = cursor.lastrowid
                    inserted += 1

            cursor.execute("SELECT id, item_number FROM items WHERE item_number LIKE '%\t%'")
            glued = cursor.fetchall()
            if glued:
                glued_ids = [row[0] for row in glued]
                cursor.execute(
                    f"DELETE FROM item_histories WHERE item_id IN ({', '.join(['%s'] * len(glued_ids))})",
                    glued_ids,
                )
                cursor.execute(
                    f"DELETE FROM items WHERE id IN ({', '.join(['%s'] * len(glued_ids))})",
                    glued_ids,
                )
                for _item_id, number in glued:
                    ids.pop(str(number), None)

            cursor.execute("UPDATE items SET stock_level=NULL, qty_on_order=NULL")
            stock_set = 0
            for row in stock:
                item_number = blank(row.get("ItemId"))
                if item_number not in ids:
                    continue
                cursor.execute(
                    "UPDATE items SET stock_level=%s, qty_on_order=%s WHERE item_number=%s",
                    (num(row.get("AvailablePhysical")), num(row.get("Ordered")), item_number),
                )
                stock_set += 1

            cursor.execute("DELETE FROM item_histories")
            history = [
                (ids[item], date(year, month, 1), qty)
                for (item, year, month), qty in sales.items()
                if item in ids
            ]
            cursor.executemany(
                "INSERT INTO item_histories (item_id, consumption_date, qty) VALUES (%s, %s, %s)",
                history,
            )

            cursor.execute("DELETE FROM m7_item_class")
            class_rows = []
            for row in classes:
                item_number = blank(row.get("ItemId"))
                code = blank(row.get("ClassCode"))
                if item_number and code:
                    class_rows.append((item_number, code.upper()))
            cursor.executemany(
                "INSERT INTO m7_item_class (item_number, class_code) VALUES (%s, %s)",
                class_rows,
            )

            cursor.execute(
                """
                SELECT receiving_item_number, source_item_number, factor, active, to_date
                FROM m7_item_link
                WHERE to_date IS NOT NULL
                """
            )
            dated_links = cursor.fetchall()
            cursor.execute("DELETE FROM m7_item_link")
            link_rows = []
            for row in links:
                receiving = blank(row.get("ReceivingItemId"))
                source = blank(row.get("SourceItemId"))
                factor = num(row.get("Factor"))
                if receiving and source and factor is not None:
                    link_rows.append((receiving, source, factor, 1))
            cursor.executemany(
                """
                INSERT INTO m7_item_link
                    (receiving_item_number, source_item_number, factor, active)
                VALUES (%s, %s, %s, %s)
                """,
                link_rows,
            )
            for receiving, source, factor, active, to_date in dated_links:
                cursor.execute(
                    """
                    UPDATE m7_item_link
                    SET to_date = %s
                    WHERE receiving_item_number = %s AND source_item_number = %s
                    """,
                    (to_date, receiving, source),
                )
                if cursor.rowcount == 0:
                    cursor.execute(
                        """
                        INSERT INTO m7_item_link
                            (receiving_item_number, source_item_number, factor, active, to_date)
                        VALUES (%s, %s, %s, %s, %s)
                        """,
                        (receiving, source, factor, active, to_date),
                    )

            cursor.execute("DELETE FROM m7_market_forecast")
            cursor.executemany(
                """
                INSERT INTO m7_market_forecast
                    (item_number, forecast_year, forecast_month, qty)
                VALUES (%s, %s, %s, %s)
                """,
                [(item, year, month, qty) for (item, year, month), qty in market.items()],
            )

            cursor.execute("DELETE FROM m7_production_usage")
            cursor.executemany(
                """
                INSERT INTO m7_production_usage
                    (item_number, usage_year, usage_month, qty)
                VALUES (%s, %s, %s, %s)
                """,
                [(item, year, month, qty) for (item, year, month), qty in usage.items()],
            )

            revenue_loaded = 0
            revenue_file = folder / "ITEMIDABCREVENUE.txt"
            if revenue_file.exists():
                end_items = {item for item, code in class_rows if code in {"B", "C"}}
                loaded = []
                for row in rows(folder, "ITEMIDABCREVENUE.txt"):
                    item_number = blank(row.get("ITEMID") or row.get("ItemId"))
                    letter = revenue_letter(row.get("ABCREVENUE"))
                    if item_number in end_items and letter:
                        loaded.append((item_number, letter))
                cursor.execute("DELETE FROM m7_item_revenue_abc")
                if loaded:
                    cursor.executemany(
                        "INSERT INTO m7_item_revenue_abc (item_number, abc_code) VALUES (%s, %s)",
                        loaded,
                    )
                revenue_loaded = len(loaded)
        conn.commit()
        supply_loaded = None
        if supply is not None:
            supply_loaded = replace_supply_orders(conn, supply)["inserted_rows"]
        history_loaded = None
        if stock_history is not None:
            history_loaded = replace_stock_history(conn, stock_history)["inserted_rows"]

        master = mysql.connector.connect(
            host=os.getenv("MASTER_DB_HOST", "100.108.73.62"),
            port=int(os.getenv("MASTER_DB_PORT", "4406")),
            user=os.getenv("MASTER_DB_USER", "root"),
            password=_password(),
            connection_timeout=20,
        )
        with master.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM consumables.items")
            consumables_after = cursor.fetchone()[0]
        master.close()
        if consumables_after != consumables_before:
            raise SystemExit("consumables item count changed")
    finally:
        conn.close()

    known = set(ids)
    return {
        "items_updated": updated,
        "items_inserted": inserted,
        "glued_removed": len(glued),
        "stock": stock_set,
        "supply_orders": "untouched" if supply_loaded is None else supply_loaded,
        "stock_history": "untouched" if history_loaded is None else history_loaded,
        "sales": len(history),
        "sales_skipped": len(sales) - len(history),
        "classes": len(class_rows),
        "revenue_abc": revenue_loaded,
        "links": len(link_rows),
        "market": len(market),
        "production_usage": len(usage),
        "usage_without_item": sum(1 for (item, _, _) in usage if item not in known),
        "consumables_items": consumables_after,
    }


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: reload_goa_extracts.py <folder>", file=sys.stderr)
        return 2
    folder = pathlib.Path(sys.argv[1])
    counts = reload(folder)
    print(
        "goa items updated {items_updated}, inserted {items_inserted}, "
        "glued rows removed {glued_removed}, "
        "stock {stock}, supply orders {supply_orders}, stock history {stock_history}, "
        "sales {sales} (skipped {sales_skipped}), "
        "classes {classes}, links {links}, market {market}, "
        "production usage {production_usage} ({usage_without_item} without an item), "
        "consumables items {consumables_items}".format(**counts)
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
