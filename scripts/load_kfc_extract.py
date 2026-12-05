#!/usr/bin/env python3
"""Load the KFC site extracts into the local kfc database.

Refuses every database except kfc. Goa and consumables are only counted,
before and after, and the load stops if either count changes.
"""

from __future__ import annotations

import csv
import pathlib
import sys

import mysql.connector

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS = pathlib.Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import load_goa_ax_staging as goa_loader  # noqa: E402
from app.m7_schema import assert_m7_database_allowed  # noqa: E402

DATABASE = "kfc"
DATA = pathlib.Path("/Users/palmipetursson/Dropbox/Work/M7/KFC/Data_20_nov_2026")


def connect():
    assert_m7_database_allowed(DATABASE)
    if DATABASE != "kfc":
        raise SystemExit("This loader only opens kfc")
    connection = goa_loader.master_connect()
    connection.database = DATABASE
    return connection


def master():
    return goa_loader.master_connect()


def count_items(cur, schema: str) -> int:
    cur.execute(f"SELECT COUNT(*) FROM `{schema}`.items")
    return int(cur.fetchone()[0])


def blank(value) -> str:
    text = "" if value is None else str(value).strip()
    if text.upper() == "NULL":
        return ""
    return text


def num(value):
    text = blank(value).replace(",", ".")
    if text == "":
        return None
    return float(text)


def day(value):
    text = blank(value)[:10]
    return text or None


def rows(name: str) -> list[dict]:
    path = DATA / name
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle, delimiter="\t"))


def chunks(values, size=2000):
    for start in range(0, len(values), size):
        yield values[start:start + size]


def has_column(cur, table: str, column: str) -> bool:
    cur.execute(f"SHOW COLUMNS FROM `{table}` LIKE %s", (column,))
    return cur.fetchone() is not None


def index_columns(cur, table: str, key: str) -> list[str]:
    cur.execute(f"SHOW INDEX FROM `{table}` WHERE Key_name = %s", (key,))
    found = [(int(row[3]), row[4]) for row in cur.fetchall()]
    return [name for _, name in sorted(found)]


def ensure_site_columns(cur) -> None:
    if not has_column(cur, "item_histories", "site"):
        cur.execute("ALTER TABLE item_histories ADD COLUMN site VARCHAR(16) NOT NULL DEFAULT ''")
    if not has_column(cur, "m7_stock_week", "site"):
        cur.execute("ALTER TABLE m7_stock_week ADD COLUMN site VARCHAR(16) NOT NULL DEFAULT ''")
    if index_columns(cur, "m7_stock_week", "PRIMARY") != ["item_number", "site", "week_start"]:
        cur.execute("ALTER TABLE m7_stock_week DROP PRIMARY KEY, ADD PRIMARY KEY (item_number, site, week_start)")
    if not has_column(cur, "m7_supply_order", "site"):
        cur.execute("ALTER TABLE m7_supply_order ADD COLUMN site VARCHAR(16) NOT NULL DEFAULT ''")
    for table, key in (
        ("m7_forecast", "uq_m7_forecast_item_month"),
        ("m7_forecast_override", "uq_m7_forecast_override_item_month"),
    ):
        if not has_column(cur, table, "site"):
            cur.execute(f"ALTER TABLE `{table}` ADD COLUMN site VARCHAR(16) NOT NULL DEFAULT ''")
        if "site" not in index_columns(cur, table, key):
            cur.execute(
                f"ALTER TABLE `{table}` DROP INDEX `{key}`, "
                f"ADD UNIQUE KEY `{key}` (item_number, site, forecast_year, forecast_month)"
            )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS m7_site (
            site VARCHAR(16) NOT NULL PRIMARY KEY,
            name VARCHAR(128) NOT NULL DEFAULT ''
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS m7_site_stock (
            item_number VARCHAR(64) NOT NULL,
            site VARCHAR(16) NOT NULL,
            stock_level DECIMAL(18, 4) NULL,
            qty_on_order DECIMAL(18, 4) NULL,
            PRIMARY KEY (item_number, site)
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS m7_item_site (
            item_number VARCHAR(64) NOT NULL,
            site VARCHAR(16) NOT NULL,
            warehouse VARCHAR(32) NOT NULL DEFAULT '',
            min_on_hand DECIMAL(18, 4) NULL,
            max_on_hand DECIMAL(18, 4) NULL,
            lead_time_purchase INT NULL,
            lead_time_transfer INT NULL,
            planned_order_type VARCHAR(8) NOT NULL DEFAULT '',
            vendor_id VARCHAR(32) NOT NULL DEFAULT '',
            refill_from_warehouse VARCHAR(32) NOT NULL DEFAULT '',
            PRIMARY KEY (item_number, site, warehouse)
        )
        """
    )


def reload_supply() -> int:
    """Replace supply orders only. Leaves stock history, transfers, and every other table."""
    probe = master()
    check = probe.cursor()
    before = {"goa": count_items(check, "goa"), "consumables": count_items(check, "consumables")}
    check.close()
    probe.close()

    connection = connect()
    cur = connection.cursor()
    cur.execute("DELETE FROM m7_supply_order")
    supply_values = []
    supply_skipped = 0
    for row in rows("08_supply_orders.csv"):
        item = blank(row.get("ItemId"))
        site = blank(row.get("Site"))
        delivery = day(row.get("DeliveryDate"))
        qty = num(row.get("Qty"))
        if not item or not site or site == "HOF" or not delivery or qty is None or qty <= 0:
            supply_skipped += 1
            continue
        supply_values.append((
            item, site, blank(row.get("OrderType"))[:16] or "Purchase",
            blank(row.get("Level"))[:16] or "Planned", blank(row.get("OrderId"))[:64],
            blank(row.get("Account"))[:64], day(row.get("OrderDate")), delivery,
            day(row.get("ConfirmedDate")), qty,
            1 if blank(row.get("Overdue")) in ("1", "true", "True") else 0,
        ))
    for chunk in chunks(supply_values):
        cur.executemany(
            """
            INSERT INTO m7_supply_order (
                item_number, site, order_type, level, order_id, account,
                order_date, delivery_date, confirmed_date, qty, overdue
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            chunk,
        )
    connection.commit()
    cur.close()
    connection.close()

    probe = master()
    check = probe.cursor()
    after = {"goa": count_items(check, "goa"), "consumables": count_items(check, "consumables")}
    check.execute(
        """
        SELECT level, delivery_date, ROUND(qty, 1)
        FROM kfc.m7_supply_order
        WHERE item_number = '2030' AND site = '10'
        ORDER BY delivery_date
        """
    )
    dc = check.fetchall()
    check.execute("SELECT COUNT(*) FROM kfc.m7_supply_order WHERE level = 'Open'")
    open_n = int(check.fetchone()[0])
    check.close()
    probe.close()
    if after != before:
        raise SystemExit(f"Item counts changed outside kfc: before {before} after {after}")
    print(
        f"kfc supply reloaded skipped {supply_skipped}; open {open_n}; "
        f"2030/10 {dc}; goa items {after['goa']}; consumables items {after['consumables']}"
    )
    return 0


def reload_movement() -> int:
    """Replace supply orders, stock history, and shipped transfers. Leaves items and sales."""
    probe = master()
    check = probe.cursor()
    before = {"goa": count_items(check, "goa"), "consumables": count_items(check, "consumables")}
    check.close()
    probe.close()

    connection = connect()
    cur = connection.cursor()
    ensure_site_columns(cur)
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS m7_transfer_out (
            item_number VARCHAR(64) NOT NULL,
            from_site VARCHAR(16) NOT NULL,
            to_site VARCHAR(16) NOT NULL,
            transfer_year SMALLINT NOT NULL,
            transfer_month TINYINT NOT NULL,
            qty DECIMAL(18, 4) NOT NULL,
            line_count INT NOT NULL DEFAULT 0,
            PRIMARY KEY (item_number, from_site, to_site, transfer_year, transfer_month)
        )
        """
    )
    cur.execute("DELETE FROM m7_supply_order")
    cur.execute("DELETE FROM m7_stock_week")
    cur.execute("DELETE FROM m7_transfer_out")

    supply_values = []
    supply_skipped = 0
    for row in rows("08_supply_orders.csv"):
        item = blank(row.get("ItemId"))
        site = blank(row.get("Site"))
        delivery = day(row.get("DeliveryDate"))
        qty = num(row.get("Qty"))
        if not item or not site or site == "HOF" or not delivery or qty is None or qty <= 0:
            supply_skipped += 1
            continue
        supply_values.append((
            item, site, blank(row.get("OrderType"))[:16] or "Purchase",
            blank(row.get("Level"))[:16] or "Planned", blank(row.get("OrderId"))[:64],
            blank(row.get("Account"))[:64], day(row.get("OrderDate")), delivery,
            day(row.get("ConfirmedDate")), qty,
            1 if blank(row.get("Overdue")) in ("1", "true", "True") else 0,
        ))
    for chunk in chunks(supply_values):
        cur.executemany(
            """
            INSERT INTO m7_supply_order (
                item_number, site, order_type, level, order_id, account,
                order_date, delivery_date, confirmed_date, qty, overdue
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            chunk,
        )

    history_values = []
    for row in rows("09_stock_history.csv"):
        item = blank(row.get("ItemId"))
        site = blank(row.get("Site"))
        start = day(row.get("WeekStart"))
        end = day(row.get("WeekEnd"))
        stock_end = num(row.get("StockEndOfWeek"))
        if not item or not site or site == "HOF" or not start or stock_end is None:
            continue
        history_values.append((
            item, site, start, end or start, stock_end,
            num(row.get("MinStock")) or 0, int(num(row.get("DaysZeroOrBelow")) or 0),
            num(row.get("InQty")) or 0, num(row.get("OutQty")) or 0,
        ))
    for chunk in chunks(history_values):
        cur.executemany(
            """
            INSERT INTO m7_stock_week (
                item_number, site, week_start, week_end, stock_end, min_stock, days_zero, in_qty, out_qty
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            chunk,
        )

    transfer_values = []
    for row in rows("11_transfers_out.csv"):
        item = blank(row.get("ItemId"))
        origin = blank(row.get("FromSite"))
        dest = blank(row.get("ToSite"))
        year = blank(row.get("Year"))
        month = blank(row.get("Month"))
        qty = num(row.get("ShippedQty"))
        if not item or not origin or not dest or not year or not month or qty is None:
            continue
        transfer_values.append((
            item, origin, dest, int(year), int(month), qty, int(num(row.get("Lines")) or 0),
        ))
    for chunk in chunks(transfer_values):
        cur.executemany(
            """
            INSERT INTO m7_transfer_out (
                item_number, from_site, to_site, transfer_year, transfer_month, qty, line_count
            ) VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            chunk,
        )
    connection.commit()
    cur.close()
    connection.close()

    probe = master()
    check = probe.cursor()
    after = {"goa": count_items(check, "goa"), "consumables": count_items(check, "consumables")}
    check.execute("SELECT COUNT(*) FROM kfc.m7_supply_order")
    supply_n = check.fetchone()[0]
    check.execute("SELECT COUNT(*) FROM kfc.m7_stock_week")
    week_n = check.fetchone()[0]
    check.execute("SELECT COUNT(*) FROM kfc.m7_transfer_out")
    transfer_n = check.fetchone()[0]
    check.execute("SELECT COUNT(*) FROM kfc.item_histories")
    sales_n = check.fetchone()[0]
    check.close()
    probe.close()
    if after != before:
        raise SystemExit(f"Item counts changed outside kfc: before {before} after {after}")
    print(
        f"kfc supply {supply_n} skipped {supply_skipped}; weeks {week_n}; "
        f"transfers {transfer_n}; sales left {sales_n}; "
        f"goa items {after['goa']}; consumables items {after['consumables']}"
    )
    return 0


def main() -> int:
    probe = master()
    check = probe.cursor()
    before = {"goa": count_items(check, "goa"), "consumables": count_items(check, "consumables")}
    check.close()
    probe.close()

    connection = connect()
    cur = connection.cursor()
    ensure_site_columns(cur)
    for table in (
        "item_histories",
        "m7_item_class",
        "m7_item_link",
        "m7_site",
        "m7_item_site",
        "m7_site_stock",
        "m7_stock_week",
        "m7_supply_order",
        "m7_forecast",
        "m7_forecast_override",
        "items",
    ):
        cur.execute(f"DELETE FROM `{table}`")
    connection.commit()

    item_rows = rows("05_items.csv")
    item_values = []
    for row in item_rows:
        item = blank(row.get("ItemId"))
        if not item:
            continue
        stopped = blank(row.get("PurchaseStopped"))
        item_values.append((
            item,
            blank(row.get("ItemName")) or item,
            blank(row.get("VendorName")),
            num(row.get("CostPrice")),
            blank(row.get("ItemGroup")),
            num(row.get("PurchaseLeadTimeDays")),
            num(row.get("MOQ")),
            num(row.get("OrderMultiple")),
            "1" if stopped in ("1", "true", "True") else "0",
            DATABASE,
        ))
    for chunk in chunks(item_values):
        cur.executemany(
            """
            INSERT INTO items (
                item_number, description, vendor_name, price, product_group_name,
                del_time, moq, order_multiple, innkaupum_haett, organisation, service_level
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 0.95)
            """,
            chunk,
        )
    cur.execute("SELECT id, item_number FROM items")
    ids = {str(number): item_id for item_id, number in cur.fetchall()}

    class_rows = rows("04_class.csv")
    class_values = []
    type_values = []
    for row in class_rows:
        item = blank(row.get("ItemId"))
        code = blank(row.get("ClassCode"))
        if item and code:
            class_values.append((item, code[:16]))
        if item and item in ids:
            type_values.append((blank(row.get("ItemType"))[:16], item))
    for chunk in chunks(class_values):
        cur.executemany("INSERT INTO m7_item_class (item_number, class_code) VALUES (%s, %s)", chunk)
    for chunk in chunks(type_values):
        cur.executemany("UPDATE items SET item_type=%s WHERE item_number=%s", chunk)

    link_values = []
    for row in rows("02_links.csv"):
        receiving = blank(row.get("ReceivingItemId"))
        source = blank(row.get("SourceItemId"))
        factor = num(row.get("Factor"))
        if receiving and source and factor is not None:
            link_values.append((receiving, source, factor))
    if link_values:
        cur.executemany(
            """
            INSERT INTO m7_item_link (receiving_item_number, source_item_number, factor, active)
            VALUES (%s, %s, %s, 1)
            """,
            link_values,
        )

    site_values = []
    for row in rows("00_sites.csv"):
        site = blank(row.get("Site"))
        if not site or site == "HOF":
            continue
        site_values.append((site, blank(row.get("SiteName"))))
    cur.executemany("INSERT INTO m7_site (site, name) VALUES (%s, %s)", site_values)

    coverage = []
    seen_coverage = set()
    for row in rows("05_item_site.csv"):
        item = blank(row.get("ItemId"))
        site = blank(row.get("Site"))
        warehouse = blank(row.get("Warehouse"))
        key = (item, site, warehouse)
        if not item or not site or site == "HOF" or key in seen_coverage:
            continue
        seen_coverage.add(key)
        coverage.append((
            item,
            site,
            warehouse,
            num(row.get("MinOnHand")),
            num(row.get("MaxOnHand")),
            num(row.get("LeadTimePurchase")),
            num(row.get("LeadTimeTransfer")),
            blank(row.get("PlannedOrderType"))[:8],
            blank(row.get("VendorId"))[:32],
            blank(row.get("RefillFromWarehouse"))[:32],
        ))
    for chunk in chunks(coverage):
        cur.executemany(
            """
            INSERT INTO m7_item_site (
                item_number, site, warehouse, min_on_hand, max_on_hand,
                lead_time_purchase, lead_time_transfer, planned_order_type,
                vendor_id, refill_from_warehouse
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            chunk,
        )

    stock_values = []
    for row in rows("06_stock.csv"):
        item = blank(row.get("ItemId"))
        site = blank(row.get("Site"))
        if not item or not site or site == "HOF":
            continue
        stock_values.append((item, site, num(row.get("PhysicalInventory")), num(row.get("Ordered"))))
    for chunk in chunks(stock_values):
        cur.executemany(
            "INSERT INTO m7_site_stock (item_number, site, stock_level, qty_on_order) VALUES (%s, %s, %s, %s)",
            chunk,
        )

    sales_values = []
    skipped_sales = 0
    for row in rows("01_sales.csv"):
        item = blank(row.get("ItemId"))
        site = blank(row.get("Site"))
        item_id = ids.get(item)
        year = blank(row.get("Year"))
        month = blank(row.get("Month"))
        qty = num(row.get("SalesQty"))
        if not item_id or not site or site == "HOF" or not year or not month or qty is None:
            skipped_sales += 1
            continue
        sales_values.append((item_id, f"{int(year):04d}-{int(month):02d}-01", qty, site))
    for chunk in chunks(sales_values):
        cur.executemany(
            "INSERT INTO item_histories (item_id, consumption_date, qty, site) VALUES (%s, %s, %s, %s)",
            chunk,
        )

    history_values = []
    for row in rows("09_stock_history.csv"):
        item = blank(row.get("ItemId"))
        site = blank(row.get("Site"))
        start = day(row.get("WeekStart"))
        end = day(row.get("WeekEnd"))
        stock_end = num(row.get("StockEndOfWeek"))
        if not item or not site or site == "HOF" or not start or stock_end is None:
            continue
        history_values.append((
            item,
            site,
            start,
            end or start,
            stock_end,
            num(row.get("MinStock")) or 0,
            int(num(row.get("DaysZeroOrBelow")) or 0),
            num(row.get("InQty")) or 0,
            num(row.get("OutQty")) or 0,
        ))
    for chunk in chunks(history_values):
        cur.executemany(
            """
            INSERT INTO m7_stock_week (
                item_number, site, week_start, week_end, stock_end, min_stock, days_zero, in_qty, out_qty
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            chunk,
        )

    supply_values = []
    supply_skipped = 0
    for row in rows("08_supply_orders.csv"):
        item = blank(row.get("ItemId"))
        site = blank(row.get("Site"))
        delivery = day(row.get("DeliveryDate"))
        qty = num(row.get("Qty"))
        if not item or not site or site == "HOF" or not delivery or qty is None or qty <= 0:
            supply_skipped += 1
            continue
        supply_values.append((
            item,
            site,
            blank(row.get("OrderType"))[:16] or "Purchase",
            blank(row.get("Level"))[:16] or "Planned",
            blank(row.get("OrderId"))[:64],
            blank(row.get("Account"))[:64],
            day(row.get("OrderDate")),
            delivery,
            day(row.get("ConfirmedDate")),
            qty,
            1 if blank(row.get("Overdue")) in ("1", "true", "True") else 0,
        ))
    for chunk in chunks(supply_values):
        cur.executemany(
            """
            INSERT INTO m7_supply_order (
                item_number, site, order_type, level, order_id, account,
                order_date, delivery_date, confirmed_date, qty, overdue
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            chunk,
        )

    cur.execute(
        """
        INSERT INTO m7_settings (setting_key, setting_value) VALUES ('stock_projection', '1')
        ON DUPLICATE KEY UPDATE setting_value = '1'
        """
    )
    connection.commit()
    cur.close()
    connection.close()

    probe = master()
    check = probe.cursor()
    after = {"goa": count_items(check, "goa"), "consumables": count_items(check, "consumables")}
    check.execute("SELECT COUNT(*) FROM kfc.items")
    kfc_items = int(check.fetchone()[0])
    check.execute("SELECT COUNT(*) FROM kfc.item_histories")
    kfc_sales = int(check.fetchone()[0])
    check.execute("SELECT COUNT(*) FROM kfc.m7_site")
    kfc_sites = int(check.fetchone()[0])
    check.execute("SELECT COUNT(*) FROM kfc.m7_site_stock")
    kfc_stock = int(check.fetchone()[0])
    check.execute("SELECT COUNT(*) FROM kfc.m7_stock_week")
    kfc_weeks = int(check.fetchone()[0])
    check.execute("SELECT COUNT(*) FROM kfc.m7_supply_order")
    kfc_supply = int(check.fetchone()[0])
    check.close()
    probe.close()
    if after != before:
        raise SystemExit(f"Item counts changed outside kfc: before {before} after {after}")
    print(
        f"kfc items {kfc_items}; sites {kfc_sites}; sales {kfc_sales} skipped {skipped_sales}; "
        f"stock {kfc_stock}; weeks {kfc_weeks}; supply {kfc_supply} skipped {supply_skipped}; "
        f"coverage {len(coverage)}; links {len(link_values)}; "
        f"goa items {after['goa']}; consumables items {after['consumables']}"
    )
    return 0


# AX requirement types, turned into the kind the M7 screen reads. The screen
# knows only the kinds, never the AX codes.
# 21 and 32 are forecast demand. 35 is planned-transfer demand and 16 is open
# transfer shipments at the DC. 14 safety stock is drawn, not subtracted.
# 1 is negative on-hand and is ignored. 101 and 13 are not demand.
REQUIREMENT_KIND = {
    "21": "demand",
    "32": "demand",
    "16": "transfer",
    "35": "transfer",
    "14": "safety",
}


def reload_usage() -> int:
    """Replace recipe consumption and future MRP demand. Leaves every other table."""
    probe = master()
    check = probe.cursor()
    before = {"goa": count_items(check, "goa"), "consumables": count_items(check, "consumables")}
    check.close()
    probe.close()

    connection = connect()
    cur = connection.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS m7_consumption (
            item_number VARCHAR(64) NOT NULL,
            site VARCHAR(16) NOT NULL,
            usage_year SMALLINT NOT NULL,
            usage_month TINYINT NOT NULL,
            qty DECIMAL(18, 4) NOT NULL,
            PRIMARY KEY (item_number, site, usage_year, usage_month)
        )
        """
    )
    cur.execute("DROP TABLE IF EXISTS m7_requirement")
    cur.execute(
        """
        CREATE TABLE m7_requirement (
            item_number VARCHAR(64) NOT NULL,
            site VARCHAR(16) NOT NULL,
            usage_year SMALLINT NOT NULL,
            usage_month TINYINT NOT NULL,
            ref_type SMALLINT NOT NULL,
            kind VARCHAR(16) NOT NULL,
            qty DECIMAL(18, 4) NOT NULL,
            PRIMARY KEY (item_number, site, usage_year, usage_month, ref_type)
        )
        """
    )
    if not has_column(cur, "items", "inventory_unit"):
        cur.execute("ALTER TABLE items ADD COLUMN inventory_unit VARCHAR(32) NOT NULL DEFAULT ''")
    cur.execute("DELETE FROM m7_consumption")
    cur.execute("DELETE FROM m7_requirement")

    consumption = []
    for row in rows("07_usage.csv"):
        item = blank(row.get("ItemId"))
        site = blank(row.get("Site"))
        year = blank(row.get("Year"))
        month = blank(row.get("Month"))
        qty = num(row.get("ConsumptionQty"))
        if not item or not site or site == "HOF" or not year or not month or qty is None or qty == 0:
            continue
        consumption.append((item, site, int(year), int(month), qty))
    for chunk in chunks(consumption):
        cur.executemany(
            """
            INSERT INTO m7_consumption (item_number, site, usage_year, usage_month, qty)
            VALUES (%s, %s, %s, %s, %s)
            """,
            chunk,
        )

    demand = {}
    for row in rows("13_consumption.csv"):
        item = blank(row.get("ItemId"))
        site = blank(row.get("Site"))
        ref = blank(row.get("RefType"))
        when = day(row.get("ReqDate"))
        qty = num(row.get("ReqQty"))
        if not item or not site or site == "HOF" or ref not in REQUIREMENT_KIND or not when or qty is None or qty == 0:
            continue
        if when.startswith("1900"):
            continue
        year, month = int(when[0:4]), int(when[5:7])
        key = (item, site, year, month, int(ref))
        demand[key] = demand.get(key, 0.0) + qty
    requirement = [(*key, REQUIREMENT_KIND[str(key[4])], round(qty, 4)) for key, qty in demand.items()]
    for chunk in chunks(requirement):
        cur.executemany(
            """
            INSERT INTO m7_requirement (item_number, site, usage_year, usage_month, ref_type, kind, qty)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            chunk,
        )
    units = []
    for row in rows("05_items.csv"):
        item = blank(row.get("ItemId"))
        unit = blank(row.get("InventoryUnit"))
        if item and unit:
            units.append((unit[:32], item))
    for chunk in chunks(units):
        cur.executemany("UPDATE items SET inventory_unit = %s WHERE item_number = %s", chunk)
    connection.commit()
    cur.close()
    connection.close()

    probe = master()
    check = probe.cursor()
    after = {"goa": count_items(check, "goa"), "consumables": count_items(check, "consumables")}
    check.execute("SELECT COUNT(*) FROM kfc.m7_consumption")
    consumption_n = int(check.fetchone()[0])
    check.execute("SELECT COUNT(*) FROM kfc.m7_requirement")
    requirement_n = int(check.fetchone()[0])
    check.execute(
        """
        SELECT usage_year, usage_month, ROUND(qty, 1)
        FROM kfc.m7_consumption
        WHERE item_number = '2030' AND site = '01' AND usage_year = 2026 AND usage_month >= 8
        ORDER BY usage_month
        """
    )
    flour_past = check.fetchall()
    check.execute(
        """
        SELECT site, ref_type, usage_year, usage_month, ROUND(qty, 1)
        FROM kfc.m7_requirement
        WHERE item_number = '2030' AND site IN ('01', '10')
        ORDER BY site, ref_type, usage_year, usage_month
        """
    )
    flour_future = check.fetchall()
    check.execute("SELECT inventory_unit FROM kfc.items WHERE item_number = '2030'")
    flour_unit = check.fetchone()
    check.close()
    probe.close()
    if after != before:
        raise SystemExit(f"Item counts changed outside kfc: before {before} after {after}")
    print(
        f"kfc consumption {consumption_n}; requirements {requirement_n}; "
        f"2030/01 past {flour_past}; future {flour_future}; unit {flour_unit}; "
        f"goa items {after['goa']}; consumables items {after['consumables']}"
    )
    return 0


# KFC's own rules for locations. They live here, in the KFC load, and reach the
# M7 screen only as rows in m7_location and m7_item_location.
RESTAURANTS = {f"{i:02d}" for i in range(1, 9)}
DC_SITE = "10"
# Counted in the total but not shown as a location of its own.
TOTAL_ONLY_SITES = {"09"}
TOTAL_LOCATION = "00"
DEFAULT_LOCATION = "01"
OPEN_ROLES = {"End item", "Raw material", "WIP"}
# Items made for the self-service stations.
SKIP_ITEM_SUFFIXES = ("7777", "8888")


def warehouse_zone(code: str) -> str:
    text = code.upper()
    if text.endswith("-F") or "-FG" in text:
        return "F"
    if text.endswith("-K"):
        return "K"
    return "A"


def location_code(zone: str) -> str:
    if zone == "F":
        return "10F"
    if zone == "K":
        return "10K"
    return "10"


def reload_locations() -> int:
    """Open items per location from settings. Does not use sales or stock history."""
    probe = master()
    check = probe.cursor()
    before = {"goa": count_items(check, "goa"), "consumables": count_items(check, "consumables")}
    check.close()
    probe.close()

    warehouse_name = {}
    for row in rows("00_Warehouses.csv"):
        code = blank(row.get("Warehouse"))
        if code:
            warehouse_name[code] = blank(row.get("WarehouseName"))
    site_name = {}
    for row in rows("00_sites.csv"):
        site_name[blank(row.get("Site"))] = blank(row.get("SiteName"))

    definition = {}
    for row in rows("05_item_definition.csv"):
        item = blank(row.get("ItemId"))
        if item:
            definition[item] = (blank(row.get("Role")), blank(row.get("Active")) == "1")

    zones = {}
    with (DATA / "00c_item_dc_zone.csv").open(newline="", encoding="utf-8-sig") as handle:
        for cells in csv.reader(handle, delimiter="\t"):
            if len(cells) < 2 or not cells[0].strip():
                continue
            zones[cells[0].strip()] = cells[1].strip() or "A"

    def dc_location(item: str, dc_warehouse: str, default_warehouse: str) -> str:
        # Refill warehouse first, then the zone file, then the site 10 default warehouse.
        if dc_warehouse:
            return location_code(warehouse_zone(dc_warehouse))
        if item in zones:
            return location_code(zones[item] or "A")
        if default_warehouse:
            return location_code(warehouse_zone(default_warehouse))
        return "10"

    pairs = []
    total_extra = []
    orders = []
    excluded = set()
    for row in rows("05c_order_settings.csv"):
        item = blank(row.get("ItemId"))
        site = blank(row.get("Site"))
        if not item:
            continue
        if blank(row.get("Excluded")):
            excluded.add(item)
        default = blank(row.get("IsDefault")) == "1"
        orders.append((
            item, site, 1 if default else 0,
            1 if blank(row.get("OpenAtSite")) == "1" else 0,
            blank(row.get("DefaultWarehouse"))[:32],
            num(row.get("MOQ")), num(row.get("OrderMultiple")), num(row.get("PurchaseLeadTimeDays")),
        ))
        if default or blank(row.get("OpenAtSite")) != "1" or item in excluded:
            continue
        if item.endswith(SKIP_ITEM_SUFFIXES):
            continue
        role, active = definition.get(item, ("", False))
        if role not in OPEN_ROLES or not active:
            continue
        if site in RESTAURANTS:
            pairs.append((item, site))
        elif site in TOTAL_ONLY_SITES:
            total_extra.append(item)
        elif site == DC_SITE:
            pairs.append((item, dc_location(
                item,
                blank(row.get("DcWarehouse")),
                blank(row.get("DefaultWarehouse")),
            )))

    total_items = {item for item, _location in pairs}
    total_items.update(total_extra)
    pairs.extend((item, TOTAL_LOCATION) for item in sorted(total_items))

    names = {site: site_name.get(site, site) for site in RESTAURANTS}
    names["10"] = site_name.get(DC_SITE, "Aðallager")
    names["10F"] = warehouse_name.get("ADAL-F", "Frystir")
    names["10K"] = warehouse_name.get("ADAL-K", "Kælir")
    names[TOTAL_LOCATION] = "Samtals"
    # Each location's role and the sites its facts are stored on. The three DC
    # locations all read site 10. The total lists the sites it adds up.
    location_role = {site: "store" for site in RESTAURANTS}
    location_role.update({"10": "dc", "10F": "dc", "10K": "dc", TOTAL_LOCATION: "total"})
    data_site = {site: site for site in RESTAURANTS}
    data_site.update({"10": DC_SITE, "10F": DC_SITE, "10K": DC_SITE})
    data_site[TOTAL_LOCATION] = ",".join(sorted(RESTAURANTS | TOTAL_ONLY_SITES | {DC_SITE}))
    used_locations = sorted({location for _, location in pairs})

    connection = connect()
    cur = connection.cursor()
    for statement in (
        "DROP TABLE IF EXISTS m7_location",
        """
        CREATE TABLE m7_location (
            location VARCHAR(16) NOT NULL PRIMARY KEY,
            name VARCHAR(128) NOT NULL DEFAULT '',
            data_site VARCHAR(255) NOT NULL,
            role VARCHAR(16) NOT NULL DEFAULT '',
            is_default TINYINT NOT NULL DEFAULT 0
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS m7_item_location (
            item_number VARCHAR(64) NOT NULL,
            location VARCHAR(16) NOT NULL,
            PRIMARY KEY (item_number, location)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS m7_order_setting (
            item_number VARCHAR(64) NOT NULL,
            site VARCHAR(16) NOT NULL,
            is_default TINYINT NOT NULL DEFAULT 0,
            open_at_site TINYINT NOT NULL DEFAULT 0,
            default_warehouse VARCHAR(32) NOT NULL DEFAULT '',
            moq DECIMAL(18, 4) NULL,
            order_multiple DECIMAL(18, 4) NULL,
            lead_days INT NULL,
            PRIMARY KEY (item_number, site, is_default)
        )
        """,
    ):
        cur.execute(statement)
    cur.execute("DELETE FROM m7_item_location")
    cur.execute("DELETE FROM m7_order_setting")
    cur.executemany(
        "INSERT INTO m7_location (location, name, data_site, role, is_default) VALUES (%s, %s, %s, %s, %s)",
        [
            (code, names.get(code, code), data_site[code], location_role[code], 1 if code == DEFAULT_LOCATION else 0)
            for code in used_locations
        ],
    )
    for chunk in chunks(sorted(set(pairs))):
        cur.executemany(
            "INSERT INTO m7_item_location (item_number, location) VALUES (%s, %s)",
            chunk,
        )
    for chunk in chunks(orders):
        cur.executemany(
            """
            INSERT INTO m7_order_setting (
                item_number, site, is_default, open_at_site, default_warehouse,
                moq, order_multiple, lead_days
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            chunk,
        )
    connection.commit()
    cur.close()
    connection.close()

    probe = master()
    check = probe.cursor()
    after = {"goa": count_items(check, "goa"), "consumables": count_items(check, "consumables")}
    check.execute(
        "SELECT location, COUNT(*) FROM kfc.m7_item_location GROUP BY location ORDER BY location"
    )
    counts = check.fetchall()
    check.execute(
        "SELECT location FROM kfc.m7_item_location WHERE item_number = '2030' ORDER BY location"
    )
    flour = [row[0] for row in check.fetchall()]
    check.execute(
        "SELECT location, role, data_site, is_default FROM kfc.m7_location ORDER BY location"
    )
    described = check.fetchall()
    check.close()
    probe.close()
    if after != before:
        raise SystemExit(f"Item counts changed outside kfc: before {before} after {after}")
    print(
        f"kfc locations {counts}; described {described}; 2030 {flour}; excluded {len(excluded)}; "
        f"goa items {after['goa']}; consumables items {after['consumables']}"
    )
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--movement":
        raise SystemExit(reload_movement())
    if len(sys.argv) > 1 and sys.argv[1] == "--supply":
        raise SystemExit(reload_supply())
    if len(sys.argv) > 1 and sys.argv[1] == "--usage":
        raise SystemExit(reload_usage())
    if len(sys.argv) > 1 and sys.argv[1] == "--locations":
        raise SystemExit(reload_locations())
    raise SystemExit(main())
