#!/usr/bin/env python3
"""Load a manual Goa AX export into staging tables, then into the app tables.

The folder is the nine extracts (the names from run_all.cmd, or the 3 Nov
csv names). Staging keeps the file columns. The merge updates AX-owned item
columns, replaces history and snapshots, and leaves planner settings, typed
forecasts, class rules, and link end dates in place.

Refuses every database except goa. Checks that the consumables item count
does not change.
"""

from __future__ import annotations

import os
import pathlib
import sys
import uuid
from datetime import date, datetime

import mysql.connector

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.m7_schema import (  # noqa: E402
    SUPPLY_LEVELS,
    SUPPLY_TYPES,
    assert_m7_database_allowed,
    create_m7_tables,
    replace_stock_history,
    replace_supply_orders,
)
from scripts.reload_goa_extracts import blank, num, rows, summed  # noqa: E402

DATABASE = "goa"

FEED_FILES = {
    "items": ("Itemlist_goa.txt", "items.csv"),
    "class": ("ItemClass_goa.txt", "class.csv"),
    "stock": ("currentstock_goa.txt", "stock.csv"),
    "links": ("ItemLinks_goa.txt", "links.csv", "Sparepair.csv"),
    "sales": ("ItemIdYearMonthSalesQty_goa.txt", "sales.csv"),
    "markadsinngrip": ("Markadsinngrip_goa.txt", "markadsinngrip.csv"),
    "productionusage": ("ItemIdYearMonthProductionUsageQty_goa.txt", "productionusage.csv", "produsage.csv"),
    "supplyorders": ("SupplyOrders_goa.txt", "supplyorders.csv", "SupplyOrders.txt"),
    "stockhist": ("StockHistory_goa.txt", "stockhist.csv", "StockHistory.txt"),
}

STAGING = {
    "items": "ax_items",
    "class": "ax_item_class",
    "stock": "ax_stock",
    "links": "ax_item_links",
    "sales": "ax_sales",
    "markadsinngrip": "ax_markadsinngrip",
    "productionusage": "ax_production_usage",
    "supplyorders": "ax_supply_orders",
    "stockhist": "ax_stock_history",
}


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


def master_connect():
    return mysql.connector.connect(
        host=os.getenv("MASTER_DB_HOST", "100.108.73.62"),
        port=int(os.getenv("MASTER_DB_PORT", "4406")),
        user=os.getenv("MASTER_DB_USER", "root"),
        password=_password(),
        connection_timeout=20,
    )


def find_file(folder: pathlib.Path, names: tuple[str, ...]) -> pathlib.Path | None:
    for name in names:
        path = folder / name
        if path.exists():
            return path
    return None


def load_folder(folder: pathlib.Path) -> dict[str, list[dict]]:
    missing = []
    found = {}
    for feed, names in FEED_FILES.items():
        path = find_file(folder, names)
        if path is None:
            missing.append(feed)
            continue
        found[feed] = rows(folder, path.name)
    if missing:
        raise SystemExit(f"Missing feeds in {folder}: {', '.join(missing)}")
    return found


def stage(cursor, table: str, data: list[dict]) -> int:
    cursor.execute(f"DROP TABLE IF EXISTS `{table}`")
    if not data:
        cursor.execute(
            f"CREATE TABLE `{table}` (id INT AUTO_INCREMENT PRIMARY KEY) "
            "DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
        )
        return 0
    cols = [column for column in data[0].keys() if column.replace("_", "").isalnum()]
    colsql = ", ".join(f"`{column}` TEXT NULL" for column in cols)
    cursor.execute(
        f"CREATE TABLE `{table}` (id INT AUTO_INCREMENT PRIMARY KEY, {colsql}) "
        "DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
    )
    names = ", ".join(f"`{column}`" for column in cols)
    placeholders = ", ".join(["%s"] * len(cols))
    values = [[row.get(column) for column in cols] for row in data]
    for start in range(0, len(values), 2000):
        cursor.executemany(
            f"INSERT INTO `{table}` ({names}) VALUES ({placeholders})",
            values[start:start + 2000],
        )
    return len(data)


def stock_column(stock_rows: list[dict], history_rows: list[dict]) -> tuple[str, str]:
    """Which on-hand column meets the latest stock-history week for more items."""
    latest: dict[str, tuple[str, float]] = {}
    for row in history_rows:
        item = blank(row.get("ItemId"))
        week = blank(row.get("WeekEnd")) or ""
        qty = num(row.get("StockEndOfWeek"))
        if not item or qty is None:
            continue
        if item not in latest or week > latest[item][0]:
            latest[item] = (week, qty)
    physical = available = compared = 0
    for row in stock_rows:
        item = blank(row.get("ItemId"))
        if not item or item not in latest:
            continue
        target = latest[item][1]
        on_hand = num(row.get("PhysicalInventory"))
        free = num(row.get("AvailablePhysical"))
        compared += 1
        physical_gap = abs(on_hand - target) if on_hand is not None else None
        available_gap = abs(free - target) if free is not None else None
        if physical_gap is None and available_gap is None:
            continue
        if available_gap is None or (physical_gap is not None and physical_gap <= available_gap):
            physical += 1
        else:
            available += 1
    chosen = "PhysicalInventory" if physical >= available else "AvailablePhysical"
    message = (
        f"{chosen} meets the latest stock week on {physical if chosen == 'PhysicalInventory' else available}"
        f" of {compared} items (physical {physical}, available {available})"
    )
    return chosen, message


def unit_mismatch(items: list[dict]) -> int:
    count = 0
    for row in items:
        inventory = (blank(row.get("InventoryUnit")) or "").casefold()
        purchase = (blank(row.get("PurchaseUnit")) or "").casefold()
        if inventory and purchase and inventory != purchase:
            count += 1
    return count


def accepted_supply(rows_in: list[dict]) -> tuple[list[dict], int]:
    kept = []
    skipped = 0
    for row in rows_in:
        order_type = blank(row.get("OrderType")) or ""
        level = blank(row.get("Level")) or ""
        if order_type not in SUPPLY_TYPES or level not in SUPPLY_LEVELS:
            skipped += 1
            continue
        kept.append(row)
    return kept, skipped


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


def revenue_source(folder: pathlib.Path, items: list[dict]) -> tuple[list[dict], str]:
    """Item-file column when the extract has it, otherwise the standalone ABC file."""
    if items and any(key.upper() == "ABCREVENUE" for key in items[0]):
        return items, "items"
    candidates = (
        folder / "goaabc.txt",
        folder / "ITEMIDABCREVENUE.txt",
        folder.parent / "M7app_export" / "goaabc.txt",
        folder.parent / "ITEMIDABCREVENUE.txt",
    )
    for path in candidates:
        if path.exists():
            return rows(path.parent, path.name), path.name
    return [], ""


def write_feed(cursor, run_id: str, feed: str, started: datetime, status: str, loaded: int | None, message: str):
    cursor.execute(
        """
        INSERT INTO m7_sync_feed
            (run_id, feed, started_at, finished_at, rows_loaded, status, message)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        """,
        (run_id, feed, started, datetime.now(), loaded, status, (message or "")[:4000] or None),
    )


def load(folder: pathlib.Path) -> dict:
    feeds = load_folder(folder)
    revenue_rows, revenue_from = revenue_source(folder, feeds["items"])
    started = datetime.now()
    run_id = str(uuid.uuid4())
    column, column_message = stock_column(feeds["stock"], feeds["stockhist"])
    mismatched = unit_mismatch(feeds["items"])
    supply_rows, supply_skipped = accepted_supply(feeds["supplyorders"])
    sales = summed(feeds["sales"], "Year", "Month", "SalesQty")
    market = summed(feeds["markadsinngrip"], "Year", "Month", "Qty")
    usage = summed(feeds["productionusage"], "Year", "Month", "ProductionUsageQty")
    item_type = {blank(row.get("ItemId")): blank(row.get("ItemType")) for row in feeds["class"]}

    conn = connect()
    try:
        create_m7_tables(conn)
        master = master_connect()
        with master.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM consumables.items")
            consumables_before = cursor.fetchone()[0]
        master.close()

        with conn.cursor() as cursor:
            staged = {feed: stage(cursor, STAGING[feed], data) for feed, data in feeds.items()}

            cursor.execute("SELECT id, item_number FROM items")
            ids = {str(number): item_id for item_id, number in cursor.fetchall()}
            inserted = updated = 0
            for row in feeds["items"]:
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

            cursor.execute("UPDATE items SET stock_level=NULL, qty_on_order=NULL")
            stock_set = 0
            for row in feeds["stock"]:
                item_number = blank(row.get("ItemId"))
                if item_number not in ids:
                    continue
                cursor.execute(
                    "UPDATE items SET stock_level=%s, qty_on_order=%s WHERE item_number=%s",
                    (num(row.get(column)), num(row.get("Ordered")), item_number),
                )
                stock_set += 1

            cursor.execute("DELETE FROM item_histories")
            history = [
                (ids[item], date(year, month, 1), qty)
                for (item, year, month), qty in sales.items()
                if item in ids and qty is not None
            ]
            for start in range(0, len(history), 4000):
                cursor.executemany(
                    "INSERT INTO item_histories (item_id, consumption_date, qty) VALUES (%s, %s, %s)",
                    history[start:start + 4000],
                )

            cursor.execute("DELETE FROM m7_item_class")
            class_rows = []
            for row in feeds["class"]:
                item_number = blank(row.get("ItemId"))
                code = blank(row.get("ClassCode"))
                if item_number and code:
                    class_rows.append((item_number, code.upper()[:16]))
            cursor.executemany(
                "INSERT INTO m7_item_class (item_number, class_code) VALUES (%s, %s)",
                class_rows,
            )

            cursor.execute(
                """
                SELECT receiving_item_number, source_item_number, factor, active, to_date
                FROM m7_item_link WHERE to_date IS NOT NULL
                """
            )
            dated_links = cursor.fetchall()
            cursor.execute("DELETE FROM m7_item_link")
            link_rows = []
            for row in feeds["links"]:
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
            restored = 0
            for receiving, source, factor, active, to_date in dated_links:
                cursor.execute(
                    """
                    UPDATE m7_item_link SET to_date = %s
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
                restored += 1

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
            usage_rows = [
                (item, year, month, qty) for (item, year, month), qty in usage.items() if item in ids
            ]
            for start in range(0, len(usage_rows), 4000):
                cursor.executemany(
                    """
                    INSERT INTO m7_production_usage
                        (item_number, usage_year, usage_month, qty)
                    VALUES (%s, %s, %s, %s)
                    """,
                    usage_rows[start:start + 4000],
                )

            revenue_loaded = 0
            if revenue_rows:
                end_items = {item for item, code in class_rows if code in {"B", "C"}}
                loaded = []
                for row in revenue_rows:
                    item_number = blank(row.get("ITEMID") or row.get("ItemId"))
                    mapped = revenue_letter(row.get("ABCREVENUE") or row.get("AbcRevenue"))
                    if item_number in end_items and mapped:
                        loaded.append((item_number, mapped))
                cursor.execute("DELETE FROM m7_item_revenue_abc")
                if loaded:
                    cursor.executemany(
                        "INSERT INTO m7_item_revenue_abc (item_number, abc_code) VALUES (%s, %s)",
                        loaded,
                    )
                revenue_loaded = len(loaded)

            messages = {
                "items": (
                    f"updated {updated}, inserted {inserted}; {mismatched} items have a different purchase unit, "
                    f"MOQ left in that unit; revenue ABC {revenue_loaded} for classes B and C from {revenue_from or 'nowhere'}"
                ),
                "class": f"{len(class_rows)} class letters; service type written to item_type",
                "stock": f"{stock_set} items. {column_message}",
                "links": f"{len(link_rows)} links; {restored} end dates kept",
                "sales": f"{len(history)} months, including negative months",
                "markadsinngrip": f"{len(market)} months",
                "productionusage": f"{len(usage_rows)} months",
            }
            for feed, message in messages.items():
                write_feed(cursor, run_id, feed, started, "ok", staged[feed], message)
        conn.commit()

        supply_loaded = replace_supply_orders(conn, supply_rows)["inserted_rows"]
        history_loaded = replace_stock_history(conn, feeds["stockhist"])["inserted_rows"]
        with conn.cursor() as cursor:
            write_feed(
                cursor, run_id, "supplyorders", started, "ok", supply_loaded,
                f"{supply_loaded} lines kept; {supply_skipped} skipped because the level or type is not used",
            )
            write_feed(cursor, run_id, "stockhist", started, "ok", history_loaded, f"{history_loaded} weeks")
        conn.commit()

        master = master_connect()
        with master.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM consumables.items")
            consumables_after = cursor.fetchone()[0]
        master.close()
        if consumables_after != consumables_before:
            raise SystemExit("consumables item count changed")
        return {
            "run_id": run_id,
            "staged": staged,
            "items_updated": updated,
            "items_inserted": inserted,
            "unit_mismatch": mismatched,
            "stock_column": column,
            "stock": stock_set,
            "sales": len(history),
            "classes": len(class_rows),
            "links": len(link_rows),
            "dated_links": restored,
            "market": len(market),
            "production_usage": len(usage_rows),
            "supply_orders": supply_loaded,
            "supply_skipped": supply_skipped,
            "stock_history": history_loaded,
            "revenue_abc": revenue_loaded,
            "consumables_items": consumables_after,
        }
    finally:
        conn.close()


def load_items_columns(path: pathlib.Path) -> dict:
    """Load an item result that has one column per field and no header row."""
    parsed = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():
            continue
        parts = line.rstrip("\r").split("\t")
        if len(parts) != 16 or parts[0] in {"ItemId", "Line"}:
            continue
        parsed.append(parts)
    if len(parsed) < 100:
        raise SystemExit(f"{path} does not look like a column item result ({len(parsed)} rows)")

    def empty(value):
        text = value.strip()
        return None if text == "" or text.upper() == "NULL" else text

    started = datetime.now()
    run_id = str(uuid.uuid4())
    conn = connect()
    try:
        create_m7_tables(conn)
        master = master_connect()
        with master.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM consumables.items")
            before = cursor.fetchone()[0]
        master.close()
        with conn.cursor() as cursor:
            cursor.execute("SELECT id, item_number FROM items")
            ids = {str(number): item_id for item_id, number in cursor.fetchall()}
            cursor.execute("SELECT item_number FROM m7_item_class WHERE class_code IN ('B', 'C')")
            end_items = {row[0] for row in cursor.fetchall()}
            updated = inserted = mismatched = 0
            letters = []
            for row in parsed:
                item_number = row[0].strip()
                inventory = empty(row[7]) or ""
                purchase = empty(row[12]) or ""
                if inventory and purchase and inventory.casefold() != purchase.casefold():
                    mismatched += 1
                values = (
                    empty(row[3]),
                    empty(row[6]),
                    empty(row[4]),
                    empty(row[1]) or item_number,
                    empty(row[11]),
                    empty(row[8]),
                    empty(row[10]),
                    empty(row[14]),
                    item_number,
                )
                if item_number in ids:
                    cursor.execute(
                        """
                        UPDATE items SET
                            vendor_name=%s, price=%s, product_group_name=%s, description=%s,
                            del_time=%s, moq=%s, order_multiple=%s, innkaupum_haett=%s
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
                            del_time, moq, order_multiple, innkaupum_haett,
                            item_number, organisation, service_level
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'goa', 0.95)
                        """,
                        values,
                    )
                    ids[item_number] = cursor.lastrowid
                    inserted += 1
                letter = revenue_letter(row[15])
                if item_number in end_items and letter:
                    letters.append((item_number, letter))
            cursor.execute("DELETE FROM m7_item_revenue_abc")
            if letters:
                cursor.executemany(
                    "INSERT INTO m7_item_revenue_abc (item_number, abc_code) VALUES (%s, %s)",
                    letters,
                )
            write_feed(
                cursor, run_id, "items", started, "ok", len(parsed),
                f"updated {updated}, inserted {inserted}; {mismatched} items have a different purchase unit, "
                f"MOQ left in that unit; revenue ABC {len(letters)} for classes B and C",
            )
        conn.commit()
        master = master_connect()
        with master.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM consumables.items")
            after = cursor.fetchone()[0]
        master.close()
        if after != before:
            raise SystemExit("consumables item count changed")
        return {
            "updated": updated,
            "inserted": inserted,
            "mismatch": mismatched,
            "revenue_abc": len(letters),
            "consumables_items": after,
        }
    finally:
        conn.close()


def load_items_paste(path: pathlib.Path) -> dict:
    """Load an items result whose tabs were saved as spaces.

    Item id is the first field. Purchase price, stopped and revenue ABC are the
    last three. Names and the quantity columns cannot be split once the tabs
    are gone, so those columns are left as they are.
    """
    lines = [line for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    parsed = []
    for line in lines:
        parts = line.split()
        if len(parts) < 4 or not parts[-1].isdigit() or parts[-2] not in {"0", "1"} or "." not in parts[-3]:
            continue
        if parts[0] in {"Line", "ItemId"}:
            continue
        parsed.append((parts[0], parts[-3], parts[-2], parts[-1]))
    if len(parsed) < 100:
        raise SystemExit(f"{path} does not look like an items result ({len(parsed)} rows)")
    started = datetime.now()
    run_id = str(uuid.uuid4())
    conn = connect()
    try:
        create_m7_tables(conn)
        master = master_connect()
        with master.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM consumables.items")
            before = cursor.fetchone()[0]
        master.close()
        with conn.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS ax_items_paste")
            cursor.execute(
                """
                CREATE TABLE ax_items_paste (
                    item_id VARCHAR(40) NOT NULL PRIMARY KEY,
                    purchase_price DECIMAL(18,4) NULL,
                    purchase_stopped TINYINT NULL,
                    abc_revenue TINYINT NULL
                ) DEFAULT CHARSET=utf8mb4
                """
            )
            cursor.executemany(
                "INSERT INTO ax_items_paste (item_id, purchase_price, purchase_stopped, abc_revenue) VALUES (%s, %s, %s, %s)",
                parsed,
            )
            cursor.execute("SELECT item_number FROM m7_item_class WHERE class_code IN ('B', 'C')")
            end_items = {row[0] for row in cursor.fetchall()}
            letters = []
            for item_id, _price, _stopped, abc in parsed:
                letter = revenue_letter(abc)
                if item_id in end_items and letter:
                    letters.append((item_id, letter))
            cursor.execute("DELETE FROM m7_item_revenue_abc")
            cursor.executemany(
                "INSERT INTO m7_item_revenue_abc (item_number, abc_code) VALUES (%s, %s)",
                letters,
            )
            cursor.executemany(
                "UPDATE items SET innkaupum_haett=%s WHERE item_number=%s",
                [(stopped, item_id) for item_id, _price, stopped, _abc in parsed],
            )
            write_feed(
                cursor, run_id, "items", started, "ok", len(parsed),
                f"paste: {len(parsed)} items; revenue ABC {len(letters)} for classes B and C "
                f"(0=A, 1=B, 2=C, 3=D). Names, cost and MOQ were not split.",
            )
        conn.commit()
        master = master_connect()
        with master.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM consumables.items")
            after = cursor.fetchone()[0]
        master.close()
        if after != before:
            raise SystemExit("consumables item count changed")
        return {"items": len(parsed), "revenue_abc": len(letters), "consumables_items": after}
    finally:
        conn.close()


def load_class_paste(path: pathlib.Path) -> dict:
    """Load a class result saved with spaces. The three values have no spaces inside them."""
    rows_in = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        parts = line.split()
        if len(parts) != 3 or parts[0] in {"Line", "ItemId"}:
            continue
        rows_in.append(parts)
    if len(rows_in) < 100:
        raise SystemExit(f"{path} does not look like a class result ({len(rows_in)} rows)")
    started = datetime.now()
    run_id = str(uuid.uuid4())
    conn = connect()
    try:
        create_m7_tables(conn)
        master = master_connect()
        with master.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM consumables.items")
            before = cursor.fetchone()[0]
        master.close()
        with conn.cursor() as cursor:
            cursor.execute("DELETE FROM m7_item_class")
            cursor.executemany(
                "INSERT INTO m7_item_class (item_number, class_code) VALUES (%s, %s)",
                [(item, code.upper()[:16]) for item, code, _kind in rows_in if code],
            )
            cursor.executemany(
                "UPDATE items SET item_type=%s WHERE item_number=%s",
                [(kind, item) for item, _code, kind in rows_in],
            )
            write_feed(
                cursor, run_id, "class", started, "ok", len(rows_in),
                f"{len(rows_in)} class letters; item type updated",
            )
        conn.commit()
        master = master_connect()
        with master.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM consumables.items")
            after = cursor.fetchone()[0]
        master.close()
        if after != before:
            raise SystemExit("consumables item count changed")
        return {"classes": len(rows_in), "consumables_items": after}
    finally:
        conn.close()


def load_links_paste(path: pathlib.Path) -> dict:
    """Load a tab-separated links result. An end date already stored is kept."""
    parsed = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        parts = line.rstrip("\r").split("\t")
        if len(parts) < 3 or parts[0] in {"ReceivingItemId", "Line"}:
            continue
        factor = parts[2].strip()
        if not parts[0].strip() or not parts[1].strip() or not factor:
            continue
        parsed.append((parts[0].strip(), parts[1].strip(), factor))
    if not parsed:
        raise SystemExit(f"{path} has no link rows")
    started = datetime.now()
    run_id = str(uuid.uuid4())
    conn = connect()
    try:
        create_m7_tables(conn)
        master = master_connect()
        with master.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM consumables.items")
            before = cursor.fetchone()[0]
        master.close()
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT receiving_item_number, source_item_number, factor, active, to_date
                FROM m7_item_link WHERE to_date IS NOT NULL
                """
            )
            dated = cursor.fetchall()
            cursor.execute("DELETE FROM m7_item_link")
            cursor.executemany(
                """
                INSERT INTO m7_item_link
                    (receiving_item_number, source_item_number, factor, active)
                VALUES (%s, %s, %s, 1)
                """,
                parsed,
            )
            restored = 0
            for receiving, source, factor, active, to_date in dated:
                cursor.execute(
                    """
                    UPDATE m7_item_link SET to_date = %s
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
                restored += 1
            write_feed(
                cursor, run_id, "links", started, "ok", len(parsed),
                f"{len(parsed)} links; {restored} end dates kept",
            )
        conn.commit()
        master = master_connect()
        with master.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM consumables.items")
            after = cursor.fetchone()[0]
        master.close()
        if after != before:
            raise SystemExit("consumables item count changed")
        return {"links": len(parsed), "dated": restored, "consumables_items": after}
    finally:
        conn.close()


def load_market_paste(path: pathlib.Path) -> dict:
    """Load a tab-separated markaðsinngrip result. Replaces the market table."""
    parsed = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        parts = line.rstrip("\r").split("\t")
        if len(parts) < 4 or parts[0] in {"ItemId", "Line"}:
            continue
        parsed.append((parts[0].strip(), int(parts[1]), int(parts[2]), parts[3].strip()))
    if not parsed:
        raise SystemExit(f"{path} has no markaðsinngrip rows")
    started = datetime.now()
    run_id = str(uuid.uuid4())
    conn = connect()
    try:
        create_m7_tables(conn)
        master = master_connect()
        with master.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM consumables.items")
            before = cursor.fetchone()[0]
        master.close()
        with conn.cursor() as cursor:
            cursor.execute("DELETE FROM m7_market_forecast")
            cursor.executemany(
                """
                INSERT INTO m7_market_forecast
                    (item_number, forecast_year, forecast_month, qty)
                VALUES (%s, %s, %s, %s)
                """,
                parsed,
            )
            write_feed(
                cursor, run_id, "markadsinngrip", started, "ok", len(parsed),
                f"{len(parsed)} months for {len({row[0] for row in parsed})} items",
            )
        conn.commit()
        master = master_connect()
        with master.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM consumables.items")
            after = cursor.fetchone()[0]
        master.close()
        if after != before:
            raise SystemExit("consumables item count changed")
        return {"months": len(parsed), "items": len({row[0] for row in parsed}), "consumables_items": after}
    finally:
        conn.close()


def load_history_paste(path: pathlib.Path) -> dict:
    """Load weekly stock history. The current unfinished week is kept."""
    text = path.read_text(encoding="utf-8-sig").splitlines()
    header = text[0].rstrip("\r").split("\t")
    rows_in = []
    for line in text[1:]:
        if not line.strip():
            continue
        rows_in.append(dict(zip(header, line.rstrip("\r").split("\t"))))
    if len(rows_in) < 100:
        raise SystemExit(f"{path} does not look like a stock-history result ({len(rows_in)} rows)")
    started = datetime.now()
    run_id = str(uuid.uuid4())
    conn = connect()
    try:
        create_m7_tables(conn)
        master = master_connect()
        with master.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM consumables.items")
            before = cursor.fetchone()[0]
        master.close()
        loaded = replace_stock_history(conn, rows_in)["inserted_rows"]
        with conn.cursor() as cursor:
            write_feed(
                cursor, run_id, "stockhist", started, "ok", loaded,
                f"{loaded} weeks for {len({row.get('ItemId') for row in rows_in})} items",
            )
        conn.commit()
        master = master_connect()
        with master.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM consumables.items")
            after = cursor.fetchone()[0]
        master.close()
        if after != before:
            raise SystemExit("consumables item count changed")
        return {"weeks": loaded, "items": len({row.get("ItemId") for row in rows_in}), "consumables_items": after}
    finally:
        conn.close()


def load_supply_paste(path: pathlib.Path) -> dict:
    """Load a supply-order result. Unknown levels and non-positive quantities are skipped."""
    text = path.read_text(encoding="utf-8-sig").splitlines()
    header = text[0].rstrip("\r").split("\t")
    rows_in = []
    for line in text[1:]:
        if not line.strip():
            continue
        parts = line.rstrip("\r").split("\t")
        rows_in.append(dict(zip(header, parts)))
    kept, skipped = accepted_supply(rows_in)
    if len(kept) < 10:
        raise SystemExit(f"{path} does not look like a supply result ({len(kept)} rows)")
    started = datetime.now()
    run_id = str(uuid.uuid4())
    conn = connect()
    try:
        create_m7_tables(conn)
        master = master_connect()
        with master.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM consumables.items")
            before = cursor.fetchone()[0]
        master.close()
        loaded = replace_supply_orders(conn, kept)["inserted_rows"]
        with conn.cursor() as cursor:
            write_feed(
                cursor, run_id, "supplyorders", started, "ok", loaded,
                f"{loaded} lines kept; {skipped} skipped; {len(rows_in) - skipped - loaded} dropped because the quantity is not positive",
            )
        conn.commit()
        master = master_connect()
        with master.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM consumables.items")
            after = cursor.fetchone()[0]
        master.close()
        if after != before:
            raise SystemExit("consumables item count changed")
        return {"file": len(rows_in), "loaded": loaded, "skipped": skipped, "consumables_items": after}
    finally:
        conn.close()


def load_usage_paste(path: pathlib.Path) -> dict:
    """Load production use. It is kept separate from sales."""
    parsed = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        parts = line.rstrip("\r").split("\t")
        if len(parts) < 4 or parts[0] in {"ItemId", "Line"}:
            continue
        parsed.append((parts[0].strip(), int(parts[1]), int(parts[2]), parts[3].strip()))
    if len(parsed) < 100:
        raise SystemExit(f"{path} does not look like a production-usage result ({len(parsed)} rows)")
    started = datetime.now()
    run_id = str(uuid.uuid4())
    conn = connect()
    try:
        create_m7_tables(conn)
        master = master_connect()
        with master.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM consumables.items")
            before = cursor.fetchone()[0]
        master.close()
        with conn.cursor() as cursor:
            cursor.execute("SELECT item_number FROM items")
            known = {str(row[0]) for row in cursor.fetchall()}
            rows_in = [row for row in parsed if row[0] in known]
            skipped = len(parsed) - len(rows_in)
            cursor.execute("DELETE FROM m7_production_usage")
            for start in range(0, len(rows_in), 4000):
                cursor.executemany(
                    """
                    INSERT INTO m7_production_usage
                        (item_number, usage_year, usage_month, qty)
                    VALUES (%s, %s, %s, %s)
                    """,
                    rows_in[start:start + 4000],
                )
            write_feed(
                cursor, run_id, "productionusage", started, "ok", len(rows_in),
                f"{len(rows_in)} months for {len({row[0] for row in rows_in})} items; {skipped} skipped with no item",
            )
        conn.commit()
        master = master_connect()
        with master.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM consumables.items")
            after = cursor.fetchone()[0]
        master.close()
        if after != before:
            raise SystemExit("consumables item count changed")
        return {"usage": len(rows_in), "items": len({row[0] for row in rows_in}), "skipped": skipped, "consumables_items": after}
    finally:
        conn.close()


def load_sales_paste(path: pathlib.Path) -> dict:
    """Load a sales result into item history. Negative months are returns and are kept."""
    parsed = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        parts = line.rstrip("\r").split("\t")
        if len(parts) < 4 or parts[0] in {"ItemId", "Line"}:
            continue
        parsed.append((parts[0].strip(), int(parts[1]), int(parts[2]), parts[3].strip()))
    if len(parsed) < 100:
        raise SystemExit(f"{path} does not look like a sales result ({len(parsed)} rows)")
    started = datetime.now()
    run_id = str(uuid.uuid4())
    conn = connect()
    try:
        create_m7_tables(conn)
        master = master_connect()
        with master.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM consumables.items")
            before = cursor.fetchone()[0]
        master.close()
        with conn.cursor() as cursor:
            cursor.execute("SELECT id, item_number FROM items")
            ids = {str(number): item_id for item_id, number in cursor.fetchall()}
            history = [
                (ids[item], date(year, month, 1), qty)
                for item, year, month, qty in parsed
                if item in ids
            ]
            skipped = len(parsed) - len(history)
            cursor.execute("DELETE FROM item_histories")
            for start in range(0, len(history), 4000):
                cursor.executemany(
                    "INSERT INTO item_histories (item_id, consumption_date, qty) VALUES (%s, %s, %s)",
                    history[start:start + 4000],
                )
            negatives = sum(1 for _item, _year, _month, qty in parsed if float(qty) < 0)
            write_feed(
                cursor, run_id, "sales", started, "ok", len(history),
                f"{len(history)} months, {negatives} negative, {skipped} skipped with no item. Latest month in the file is kept as sent.",
            )
        conn.commit()
        master = master_connect()
        with master.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM consumables.items")
            after = cursor.fetchone()[0]
        master.close()
        if after != before:
            raise SystemExit("consumables item count changed")
        return {
            "sales": len(history),
            "skipped": skipped,
            "negative": negatives,
            "consumables_items": after,
        }
    finally:
        conn.close()


def load_stock_paste(path: pathlib.Path) -> dict:
    """Load a stock result. On-hand is physical stock. On order is the purchase quantity, not open sales."""
    parsed = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        parts = line.rstrip("\r").split("\t")
        if len(parts) < 6 or parts[0] in {"ItemId", "Line"}:
            continue
        parsed.append((parts[1].strip(), parts[4].strip(), parts[0].strip()))
    if len(parsed) < 100:
        raise SystemExit(f"{path} does not look like a stock result ({len(parsed)} rows)")
    started = datetime.now()
    run_id = str(uuid.uuid4())
    conn = connect()
    try:
        create_m7_tables(conn)
        master = master_connect()
        with master.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM consumables.items")
            before = cursor.fetchone()[0]
        master.close()
        with conn.cursor() as cursor:
            cursor.execute("UPDATE items SET stock_level=NULL, qty_on_order=NULL")
            cursor.executemany(
                "UPDATE items SET stock_level=%s, qty_on_order=%s WHERE item_number=%s",
                parsed,
            )
            write_feed(
                cursor, run_id, "stock", started, "ok", len(parsed),
                f"{len(parsed)} items. stock_level is PhysicalInventory, qty_on_order is Ordered",
            )
        conn.commit()
        master = master_connect()
        with master.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM consumables.items")
            after = cursor.fetchone()[0]
        master.close()
        if after != before:
            raise SystemExit("consumables item count changed")
        return {"stock": len(parsed), "consumables_items": after}
    finally:
        conn.close()


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "--history-file":
        counts = load_history_paste(pathlib.Path(sys.argv[2]))
        print("goa stock history weeks {weeks}; items {items}; consumables items {consumables_items}".format(**counts))
        return 0
    if len(sys.argv) == 3 and sys.argv[1] == "--supply-file":
        counts = load_supply_paste(pathlib.Path(sys.argv[2]))
        print(
            "goa supply file {file}; loaded {loaded}; skipped {skipped}; consumables items {consumables_items}".format(**counts)
        )
        return 0
    if len(sys.argv) == 3 and sys.argv[1] == "--usage-file":
        counts = load_usage_paste(pathlib.Path(sys.argv[2]))
        print(
            "goa production usage {usage}; items {items}; skipped {skipped}; consumables items {consumables_items}".format(**counts)
        )
        return 0
    if len(sys.argv) == 3 and sys.argv[1] == "--sales-file":
        counts = load_sales_paste(pathlib.Path(sys.argv[2]))
        print(
            "goa sales {sales}; negative {negative}; skipped {skipped}; consumables items {consumables_items}".format(**counts)
        )
        return 0
    if len(sys.argv) == 3 and sys.argv[1] == "--stock-file":
        counts = load_stock_paste(pathlib.Path(sys.argv[2]))
        print("goa stock {stock}; consumables items {consumables_items}".format(**counts))
        return 0
    if len(sys.argv) == 3 and sys.argv[1] == "--market-file":
        counts = load_market_paste(pathlib.Path(sys.argv[2]))
        print("goa market months {months}; items {items}; consumables items {consumables_items}".format(**counts))
        return 0
    if len(sys.argv) == 3 and sys.argv[1] == "--links-file":
        counts = load_links_paste(pathlib.Path(sys.argv[2]))
        print("goa links {links}; end dates {dated}; consumables items {consumables_items}".format(**counts))
        return 0
    if len(sys.argv) == 3 and sys.argv[1] == "--class-file":
        counts = load_class_paste(pathlib.Path(sys.argv[2]))
        print("goa class {classes}; consumables items {consumables_items}".format(**counts))
        return 0
    if len(sys.argv) == 3 and sys.argv[1] == "--items-columns":
        counts = load_items_columns(pathlib.Path(sys.argv[2]))
        print(
            "goa items updated {updated}, inserted {inserted}; unit mismatch {mismatch}; "
            "revenue abc {revenue_abc}; consumables items {consumables_items}".format(**counts)
        )
        return 0
    if len(sys.argv) == 3 and sys.argv[1] == "--items-file":
        counts = load_items_paste(pathlib.Path(sys.argv[2]))
        print(
            "goa items paste {items}; revenue abc {revenue_abc}; consumables items {consumables_items}".format(**counts)
        )
        return 0
    if len(sys.argv) != 2:
        print("Usage: load_goa_ax_staging.py <folder> | --items-file <file> | --class-file <file>", file=sys.stderr)
        return 2
    counts = load(pathlib.Path(sys.argv[1]))
    print(
        "goa staged {staged}; items updated {items_updated}, inserted {items_inserted}, "
        "unit mismatch {unit_mismatch}; stock {stock} from {stock_column}; "
        "sales {sales}; classes {classes}; links {links} (end dates {dated_links}); "
        "market {market}; production usage {production_usage}; "
        "supply {supply_orders} skipped {supply_skipped}; stock history {stock_history}; "
        "revenue abc {revenue_abc}; consumables items {consumables_items}".format(**counts)
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
