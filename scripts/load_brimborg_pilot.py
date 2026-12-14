#!/usr/bin/env python3
"""Create the Brimborg pilot database and load the CSV extract.

One warehouse, B6. Other warehouses are added into it. Only the pilot item
list is loaded. Sales are sales orders that were sold. Transfers are not sales.
Goa and consumables are counted before and after, and the load stops if either
count changes.
"""

from __future__ import annotations

import csv
import json
import os
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

import mysql.connector

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import load_goa_ax_staging as goa_loader  # noqa: E402
from app.m7_schema import assert_m7_database_allowed  # noqa: E402

DATABASE = "brimborg"
SOURCE_SCHEMA = "goa"
WAREHOUSE = "B6"
WAREHOUSE_NAME = "Vörulager Bíldshöfða 6&8"
DATA = Path("/Users/palmipetursson/Dropbox/Work/M7/Brimborg")


def connect(database: str | None = None):
    assert_m7_database_allowed(DATABASE)
    if database not in (None, DATABASE, "nostradamus_master"):
        raise SystemExit(f"Refusing to open {database}")
    return mysql.connector.connect(
        host=os.getenv("MASTER_DB_HOST", "100.108.73.62"),
        port=int(os.getenv("MASTER_DB_PORT", "4406")),
        user=os.getenv("MASTER_DB_USER", "root"),
        password=goa_loader._password(),
        database=database,
        connection_timeout=30,
    )


def blank(value) -> str:
    text = "" if value is None else str(value).strip()
    if text.upper() == "NULL":
        return ""
    return text


def num(value):
    text = blank(value).replace(",", ".")
    if text == "":
        return None
    try:
        return float(text)
    except ValueError:
        return None


def day(value) -> str:
    text = blank(value)[:10]
    if len(text) < 10 or text.startswith("1900"):
        return ""
    return text


def read_csv(name: str) -> list[dict]:
    with (DATA / name).open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle, delimiter=";"))


def pilot_items() -> set[str]:
    text = (DATA / "pilot_items_filter.txt").read_text(encoding="utf-8").strip()
    return {item.strip() for item in text.split(",") if item.strip()}


def count_items(cur, schema: str) -> int:
    cur.execute(f"SELECT COUNT(*) FROM `{schema}`.items")
    return int(cur.fetchone()[0])


def copy_structure(conn) -> None:
    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT SCHEMA_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME = %s",
            (DATABASE,),
        )
        if cursor.fetchone():
            cursor.execute(f"SELECT COUNT(*) FROM `{DATABASE}`.items")
            if int(cursor.fetchone()[0]) != 0:
                raise SystemExit(f"{DATABASE} already has items. Refusing to replace it.")
            return
        cursor.execute(
            f"CREATE DATABASE `{DATABASE}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
        )
        cursor.execute(
            """
            SELECT TABLE_NAME FROM information_schema.TABLES
            WHERE TABLE_SCHEMA = %s AND TABLE_TYPE = 'BASE TABLE'
            ORDER BY TABLE_NAME
            """,
            (SOURCE_SCHEMA,),
        )
        for (table,) in cursor.fetchall():
            cursor.execute(f"CREATE TABLE `{DATABASE}`.`{table}` LIKE `{SOURCE_SCHEMA}`.`{table}`")
    conn.commit()


def load(conn, allowed: set[str]) -> dict[str, int]:
    items = [row for row in read_csv("items_pilot.csv") if blank(row.get("item_number")) in allowed]
    stock = defaultdict(lambda: {"on_hand": 0.0, "on_order": 0.0})
    for row in read_csv("onhand_pilot_by_warehouse.csv"):
        item = blank(row.get("Item number"))
        if item not in allowed:
            continue
        stock[item]["on_hand"] += num(row.get("Physical inventory")) or 0.0
        stock[item]["on_order"] += num(row.get("On order")) or 0.0

    sales = defaultdict(float)
    for row in read_csv("transactions_issues_2026.csv"):
        item = blank(row.get("Item number"))
        when = day(row.get("Physical date"))
        if item not in allowed or not when:
            continue
        if blank(row.get("Reference")) != "Sales order" or blank(row.get("Issue")) != "Sold":
            continue
        qty = num(row.get("Quantity"))
        if qty is None:
            continue
        # A sale is stored as a negative issue. Net it, then keep demand positive.
        sales[(item, when[:7])] += -qty

    # One purchase can have several lines received on the same day. Keep one row.
    lead_acc = {}
    order_dates = {}
    for row in read_csv("po_leadtimes_pilot.csv"):
        item = blank(row.get("item"))
        ordered = day(row.get("order_date"))
        received = day(row.get("receipt_date"))
        days = num(row.get("lead_days"))
        qty = num(row.get("qty"))
        if item not in allowed or not ordered or not received or days is None or qty is None:
            continue
        po = blank(row.get("po"))
        key = (po, item, received)
        previous = lead_acc.get(key)
        if previous is None:
            lead_acc[key] = [
                item, po, blank(row.get("vendor"))[:64], ordered, received,
                int(days), qty, blank(row.get("transport_ref"))[:64],
            ]
        else:
            previous[6] += qty
        order_dates[(po, item)] = ordered
    leads = [tuple(row) for row in lead_acc.values()]

    open_orders = []
    for row in read_csv("po_lines_pilot.csv"):
        item = blank(row.get("ITEMNUMBER"))
        if item not in allowed or blank(row.get("PURCHASEORDERLINESTATUS")) != "Backorder":
            continue
        delivery = day(row.get("REQUESTEDDELIVERYDATE"))
        qty = num(row.get("ORDEREDPURCHASEQUANTITY"))
        if not delivery or qty is None:
            continue
        po = blank(row.get("PURCHASEORDERNUMBER"))
        line = blank(row.get("LINENUMBER"))
        open_orders.append((
            item, "Purchase", "Confirmed", f"{po}/{line}"[:64], "",
            order_dates.get((po, item)) or None, delivery, None, qty, 0,
        ))

    with conn.cursor() as cursor:
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS m7_purchase_lead (
                item_number VARCHAR(64) NOT NULL,
                purchase_order VARCHAR(64) NOT NULL,
                vendor VARCHAR(64) NOT NULL DEFAULT '',
                order_date DATE NOT NULL,
                receipt_date DATE NOT NULL,
                lead_days INT NOT NULL,
                qty DECIMAL(18, 4) NOT NULL,
                transport VARCHAR(64) NOT NULL DEFAULT '',
                PRIMARY KEY (purchase_order, item_number, receipt_date)
            )
            """
        )
        for row in items:
            item = blank(row.get("item_number"))
            levels = stock.get(item, {})
            cursor.execute(
                """
                INSERT INTO items (
                    vendor_name, price, stock_level, qty_on_order, item_number, description,
                    organisation, location, location_name, `min`, `max`, service_level
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 0.95)
                """,
                (
                    blank(row.get("vendor"))[:255],
                    num(row.get("unit_cost")),
                    levels.get("on_hand", 0.0),
                    levels.get("on_order", 0.0),
                    item,
                    blank(row.get("name")) or item,
                    DATABASE,
                    WAREHOUSE,
                    WAREHOUSE_NAME,
                    num(row.get("min")),
                    num(row.get("max")),
                ),
            )
        cursor.execute("SELECT id, item_number FROM items")
        ids = {str(number): item_id for item_id, number in cursor.fetchall()}
        history = [
            (ids[item], f"{period}-01", qty)
            for (item, period), qty in sorted(sales.items())
            if item in ids and abs(qty) > 0.0001
        ]
        cursor.executemany(
            "INSERT INTO item_histories (item_id, consumption_date, qty) VALUES (%s, %s, %s)",
            history,
        )
        if leads:
            cursor.executemany(
                """
                INSERT INTO m7_purchase_lead (
                    item_number, purchase_order, vendor, order_date, receipt_date,
                    lead_days, qty, transport
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                leads,
            )
        if open_orders:
            cursor.executemany(
                """
                INSERT INTO m7_supply_order (
                    item_number, order_type, level, order_id, account,
                    order_date, delivery_date, confirmed_date, qty, overdue
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                open_orders,
            )
    conn.commit()
    return {
        "items": len(items),
        "sales_months": len(history),
        "lead_rows": len(leads),
        "open_orders": len(open_orders),
    }


def median(values: list[float]) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    return int(ordered[len(ordered) // 2])


def fill_page_fields(conn, allowed: set[str]) -> dict[str, int]:
    """Fill the fields the spare-part item page reads. Does not insert items."""
    lead_days = defaultdict(list)
    receipt_days = defaultdict(list)
    for row in read_csv("po_leadtimes_pilot.csv"):
        item = blank(row.get("item"))
        received = day(row.get("receipt_date"))
        days = num(row.get("lead_days"))
        if item not in allowed or not received or days is None:
            continue
        lead_days[item].append(days)
        receipt_days[item].append(date.fromisoformat(received))

    movements = defaultdict(int)
    for row in read_csv("transactions_issues_2026.csv"):
        item = blank(row.get("Item number"))
        if item not in allowed or not day(row.get("Physical date")):
            continue
        if blank(row.get("Reference")) != "Sales order" or blank(row.get("Issue")) != "Sold":
            continue
        movements[item] += 1

    open_lines = []
    for row in read_csv("po_lines_pilot.csv"):
        item = blank(row.get("ITEMNUMBER"))
        if item not in allowed or blank(row.get("PURCHASEORDERLINESTATUS")) != "Backorder":
            continue
        delivery = day(row.get("REQUESTEDDELIVERYDATE"))
        qty = num(row.get("ORDEREDPURCHASEQUANTITY"))
        if not delivery or qty is None or qty <= 0:
            continue
        open_lines.append((item, delivery, qty))

    with conn.cursor() as cursor:
        cursor.execute("SELECT id, item_number, `min`, `max` FROM items")
        items = cursor.fetchall()
        cursor.execute(
            "SELECT item_id, COALESCE(SUM(qty), 0) FROM item_histories GROUP BY item_id"
        )
        usage = {item_id: float(qty) for item_id, qty in cursor.fetchall()}
        cursor.execute("DELETE FROM on_order")
        ids = {}
        updated = 0
        for item_id, item_number, item_min, item_max in items:
            number = str(item_number)
            ids[number] = item_id
            gaps = []
            days = sorted(set(receipt_days.get(number, [])))
            for earlier, later in zip(days, days[1:]):
                gaps.append((later - earlier).days)
            method = "min-max" if (item_min or 0) > 0 and (item_max or 0) > 0 else None
            cursor.execute(
                """
                UPDATE items
                SET del_time = %s, buy_freq = %s, last_year_usage = %s,
                    num_move_last_year = %s, purchasing_method = %s,
                    qty_on_order = %s
                WHERE id = %s
                """,
                (
                    median(lead_days.get(number, [])),
                    median([gap for gap in gaps if gap > 0]),
                    usage.get(item_id, 0.0),
                    movements.get(number, 0),
                    method,
                    sum(qty for item, _, qty in open_lines if item == number),
                    item_id,
                ),
            )
            updated += 1
        cursor.executemany(
            """
            INSERT INTO on_order (item_id, item_number, warehouse_name, est_deliv_qty, est_deliv_date)
            VALUES (%s, %s, %s, %s, %s)
            """,
            [
                (ids[item], item, WAREHOUSE_NAME, qty, delivery)
                for item, delivery, qty in open_lines
                if item in ids
            ],
        )
    conn.commit()
    return {"items": updated, "open_orders": len(open_lines)}


def register(conn) -> None:
    pages = {"visiblePages": ["m7Forecast", "m7Admin", "catalog", "items"], "catalogTable": "items"}
    with conn.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO database_connections
                (name, display_name, host, port, database_name, username, password, is_active, api_url, product)
            SELECT %s, %s, host, port, %s, username, password, 1, api_url, 'm7'
            FROM database_connections WHERE name = 'goa'
            """,
            (DATABASE, "Brimborg", DATABASE),
        )
        cursor.execute(
            "INSERT INTO db_ui_config (db_name, config_json) VALUES (%s, %s)",
            (DATABASE, json.dumps(pages)),
        )
    conn.commit()


def main() -> int:
    assert_m7_database_allowed(DATABASE)
    allowed = pilot_items()
    if len(sys.argv) > 1 and sys.argv[1] == "--fill":
        company = connect(DATABASE)
        try:
            filled = fill_page_fields(company, allowed)
        finally:
            company.close()
        print(
            f"brimborg filled {filled['items']} items; "
            f"open order lines {filled['open_orders']}"
        )
        return 0
    master = connect("nostradamus_master")
    try:
        check = master.cursor()
        before = {"goa": count_items(check, "goa"), "consumables": count_items(check, "consumables")}
        check.close()
        copy_structure(master)
        company = connect(DATABASE)
        try:
            counts = load(company, allowed)
        finally:
            company.close()
        register(master)
        check = master.cursor()
        after = {"goa": count_items(check, "goa"), "consumables": count_items(check, "consumables")}
        check.execute("SELECT COUNT(*) FROM brimborg.items")
        brimborg_items = int(check.fetchone()[0])
        check.close()
    finally:
        master.close()
    if after != before:
        raise SystemExit(f"Item counts changed outside brimborg: before {before} after {after}")
    print(
        f"brimborg items {brimborg_items}; sales months {counts['sales_months']}; "
        f"purchase lead rows {counts['lead_rows']}; open orders {counts['open_orders']}; "
        f"goa items {after['goa']}; consumables items {after['consumables']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
