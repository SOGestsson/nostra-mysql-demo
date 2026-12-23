"""Read AX through a SQL login and merge the nine feeds into one company database.

The browser never opens SQL Server. This module runs inside the API process,
which is the machine that must be able to reach the SQL Server.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import re
import threading
import time
import uuid
from pathlib import Path

from app import db
from app.m7_schema import (
    LiveDatabaseRefused,
    SUPPLY_LEVELS,
    SUPPLY_TYPES,
    assert_m7_database_allowed,
    create_m7_tables,
    ensure_item_supply_columns,
    replace_stock_history,
    replace_supply_orders,
)

log = logging.getLogger(__name__)

SQL_DIR = Path(__file__).resolve().parent / "ax_sql"
AREA_LINE = re.compile(r"DECLARE @DataArea nvarchar\(4\)\s*=\s*N'[^']*'\s*;", re.IGNORECASE)
FROM_LINE = re.compile(r"DECLARE @FromDate date\s*=\s*'[^']*'\s*;", re.IGNORECASE)

FEEDS = (
    ("class", "04_class.sql", False),
    ("items", "05_items.sql", False),
    ("stock", "06_stock.sql", False),
    ("links", "02_links.sql", False),
    ("sales", "01_sales.sql", True),
    ("markadsinngrip", "03_markadsinngrip.sql", False),
    ("productionusage", "07_production_usage.sql", True),
    ("supplyorders", "08_supply_orders.sql", False),
    ("stockhist", "09_stock_history.sql", False),
)

_lock = threading.Lock()
_running = False
_detail = ""


def _settings(conn) -> dict[str, str]:
    with conn.cursor(dictionary=True) as cursor:
        cursor.execute("SELECT setting_key, setting_value FROM m7_settings")
        found = {row["setting_key"]: row["setting_value"] or "" for row in cursor.fetchall()}
    return found


def _require_connection(settings: dict[str, str]) -> None:
    missing = [name for name in ("sql_server", "sql_database", "sql_user", "sql_password") if not settings.get(name, "").strip()]
    if missing:
        raise RuntimeError("Missing " + ", ".join(missing))
    area = (settings.get("sql_data_area") or settings.get("sql_company") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9]{1,4}", area):
        raise RuntimeError("DataAreaId must be 1 to 4 letters or digits")
    settings["sql_data_area"] = area


def _connect(settings: dict[str, str]):
    try:
        import pyodbc
    except ImportError as exc:
        raise RuntimeError("The ODBC driver for SQL Server is not installed on this machine") from exc
    drivers = {item.strip() for item in pyodbc.drivers()}
    driver = next((name for name in ("ODBC Driver 18 for SQL Server", "ODBC Driver 17 for SQL Server") if name in drivers), None)
    if driver is None:
        raise RuntimeError("The ODBC driver for SQL Server is not installed on this machine")
    server = settings["sql_server"].strip()
    database = settings["sql_database"].strip()
    user = settings["sql_user"].strip()
    password = settings["sql_password"]
    connection_string = (
        f"DRIVER={{{driver}}};SERVER={server};DATABASE={database};UID={user};PWD={password};"
        "Encrypt=yes;TrustServerCertificate=yes;Connection Timeout=15;"
    )
    return pyodbc.connect(connection_string, autocommit=True, timeout=15)


def _prepare_sql(name: str, area: str, from_date: str | None) -> str:
    text = (SQL_DIR / name).read_text(encoding="utf-8-sig")
    text, count = AREA_LINE.subn(f"DECLARE @DataArea nvarchar(4) = N'{area}';", text, count=1)
    if count != 1:
        raise RuntimeError(f"{name} has no DataAreaId declaration")
    if from_date:
        text, count = FROM_LINE.subn(f"DECLARE @FromDate date = '{from_date}';", text, count=1)
        if count != 1:
            raise RuntimeError(f"{name} has no from-date declaration")
    return text


def _fetch(connection, sql: str) -> list[dict]:
    cursor = connection.cursor()
    cursor.execute(sql)
    while cursor.description is None:
        if not cursor.nextset():
            raise RuntimeError("The query returned no rows")
    columns = [column[0] for column in cursor.description]
    rows = []
    while True:
        chunk = cursor.fetchmany(5000)
        if not chunk:
            break
        rows.extend(dict(zip(columns, record)) for record in chunk)
    return rows


def _text(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return None if text == "" or text.upper() == "NULL" else text


def _letter(value) -> str | None:
    """AX ABCREVENUE: 1=A, 2=B, 3=C. Anything else is blank.

    This is not the forecast class. SPAFACTOR is 0=A through 6=G.
    """
    text = _text(value)
    if text is None:
        return None
    text = text.upper()
    if text in ("1", "A"):
        return "A"
    if text in ("2", "B"):
        return "B"
    if text in ("3", "C"):
        return "C"
    return None


def _from_date(conn, settings: dict[str, str], full: bool) -> tuple[str, bool]:
    year = int(settings.get("history_start_year") or "2021")
    full_date = f"{year:04d}-01-01"
    if full:
        return full_date, True
    with conn.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM item_histories")
        existing = cursor.fetchone()[0]
    if not existing:
        return full_date, True
    months = int(settings.get("sales_reload_months") or "3")
    if months < 1:
        months = 1
    today = dt.date.today()
    month = today.month - months
    year = today.year
    while month <= 0:
        month += 12
        year -= 1
    return dt.date(year, month, 1).isoformat(), False


def _log(conn, run_id: str, feed: str, started: dt.datetime, status: str, loaded: int | None, message: str):
    with conn.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO m7_sync_feed
                (run_id, feed, started_at, finished_at, rows_loaded, status, message)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (run_id, feed, started, dt.datetime.now(), loaded, status, (message or "")[:4000] or None),
        )
    conn.commit()


def _log_start(conn, run_id: str, feed: str, started: dt.datetime) -> int:
    """Write the line before the query, so a feed that never returns is visible."""
    with conn.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO m7_sync_feed
                (run_id, feed, started_at, finished_at, rows_loaded, status, message)
            VALUES (%s, %s, %s, NULL, NULL, 'running', NULL)
            """,
            (run_id, feed, started),
        )
        log_id = cursor.lastrowid
    conn.commit()
    return int(log_id)


def _log_finish(conn, log_id: int, status: str, loaded: int | None, message: str) -> None:
    with conn.cursor() as cursor:
        cursor.execute(
            """
            UPDATE m7_sync_feed
            SET finished_at = %s, rows_loaded = %s, status = %s, message = %s
            WHERE id = %s
            """,
            (dt.datetime.now(), loaded, status, (message or "")[:4000] or None, log_id),
        )
    conn.commit()


def _merge(conn, feed: str, rows: list[dict], database: str, from_date: str, full: bool) -> str:
    if feed == "items":
        return _merge_items(conn, rows, database)
    if feed == "class":
        return _merge_class(conn, rows)
    if feed == "stock":
        return _merge_stock(conn, rows)
    if feed == "links":
        return _merge_links(conn, rows)
    if feed == "sales":
        return _merge_sales(conn, rows, from_date, full)
    if feed == "markadsinngrip":
        return _merge_market(conn, rows)
    if feed == "productionusage":
        return _merge_usage(conn, rows, from_date, full)
    if feed == "supplyorders":
        return _merge_supply(conn, rows)
    if feed == "stockhist":
        loaded = replace_stock_history(conn, rows)["inserted_rows"]
        return f"{loaded} weeks"
    raise RuntimeError(f"Unknown feed {feed}")


def _order_cycle_days(code, days):
    """Coverage period is the order cycle only for Tímabil (code 0)."""
    if code is None or days is None:
        return None
    return days if int(code) == 0 else None


def coverage_days_for_code(code, days):
    """Only period planning keeps coverage days. Every other code stores 0.

    A period item with no days stays empty so the app can show it as missing.
    """
    if code is None:
        return None
    if int(code) != 0:
        return 0
    if days is None or int(days) == 0:
        return None
    return int(days)


def apply_coverage_period_rule(conn) -> None:
    """Bring stored coverage days in line with the period rule. Runs on load."""
    with conn.cursor() as cursor:
        cursor.execute(
            """
            UPDATE items
            SET coverage_days = 0, buy_freq = NULL
            WHERE coverage_code IS NOT NULL AND coverage_code <> 0
            """
        )
        cursor.execute(
            """
            UPDATE items
            SET coverage_days = NULL, buy_freq = NULL
            WHERE coverage_code = 0 AND (coverage_days IS NULL OR coverage_days = 0)
            """
        )
    conn.commit()


def _merge_items(conn, rows: list[dict], database: str) -> str:
    ensure_item_supply_columns(conn)
    with conn.cursor() as cursor:
        cursor.execute("SELECT item_number FROM items")
        known = {str(row[0]) for row in cursor.fetchall()}
        cursor.execute("SELECT item_number FROM m7_item_class WHERE class_code IN ('B', 'C')")
        end_items = {row[0] for row in cursor.fetchall()}
        updated = inserted = mismatched = 0
        letters = []
        for row in rows:
            item = _text(row.get("ItemId"))
            if not item:
                continue
            inventory = _text(row.get("InventoryUnit")) or ""
            purchase = _text(row.get("PurchaseUnit")) or ""
            if inventory and purchase and inventory.casefold() != purchase.casefold():
                mismatched += 1
            values = (
                _text(row.get("VendorName")),
                row.get("CostPrice"),
                _text(row.get("ItemGroup")),
                _text(row.get("ItemName")) or item,
                row.get("PurchaseLeadTimeDays"),
                row.get("MOQ"),
                row.get("OrderMultiple"),
                _text(row.get("PurchaseStopped")),
                item,
            )
            if item in known:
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
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 0.95)
                    """,
                    (*values, database),
                )
                known.add(item)
                inserted += 1
            if "CoverageCode" in row:
                code = row.get("CoverageCode")
                code = None if code is None or str(code).strip() == "" else int(code)
                period = row.get("CoveragePeriodDays")
                period = None if period is None or str(period).strip() == "" else int(period)
                period = coverage_days_for_code(code, period)
                cursor.execute(
                    """
                    UPDATE items SET
                        lead_source=%s, coverage_code=%s, coverage_days=%s, coverage_group=%s,
                        buy_freq=%s
                    WHERE item_number=%s
                    """,
                    (
                        _text(row.get("PurchaseLeadTimeSource")) or None,
                        code,
                        period,
                        _text(row.get("CoverageGroup")) or None,
                        _order_cycle_days(code, period),
                        item,
                    ),
                )
            letter = _letter(row.get("ABCREVENUE"))
            if item in end_items and letter:
                letters.append((item, letter))
        cursor.execute("DELETE FROM m7_item_revenue_abc")
        if letters:
            cursor.executemany(
                "INSERT INTO m7_item_revenue_abc (item_number, abc_code) VALUES (%s, %s)",
                letters,
            )
    conn.commit()
    apply_coverage_period_rule(conn)
    return (
        f"updated {updated}, inserted {inserted}; {mismatched} items have a different purchase unit, "
        f"MOQ left in that unit; revenue ABC {len(letters)} for classes B and C"
    )


def _merge_class(conn, rows: list[dict]) -> str:
    with conn.cursor() as cursor:
        cursor.execute("DELETE FROM m7_item_class")
        values = [
            (_text(row.get("ItemId")), (_text(row.get("ClassCode")) or "")[:16])
            for row in rows
            if _text(row.get("ItemId")) and _text(row.get("ClassCode"))
        ]
        cursor.executemany("INSERT INTO m7_item_class (item_number, class_code) VALUES (%s, %s)", values)
        cursor.executemany(
            "UPDATE items SET item_type=%s WHERE item_number=%s",
            [(_text(row.get("ItemType")), _text(row.get("ItemId"))) for row in rows if _text(row.get("ItemId"))],
        )
    conn.commit()
    return f"{len(values)} class letters"


def _merge_stock(conn, rows: list[dict]) -> str:
    with conn.cursor() as cursor:
        cursor.execute("UPDATE items SET stock_level=NULL, qty_on_order=NULL")
        cursor.executemany(
            "UPDATE items SET stock_level=%s, qty_on_order=%s WHERE item_number=%s",
            [(row.get("PhysicalInventory"), row.get("Ordered"), _text(row.get("ItemId"))) for row in rows if _text(row.get("ItemId"))],
        )
    conn.commit()
    return f"{len(rows)} items. stock_level is PhysicalInventory, qty_on_order is Ordered"


def _merge_links(conn, rows: list[dict]) -> str:
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT receiving_item_number, source_item_number, factor, active, to_date
            FROM m7_item_link WHERE to_date IS NOT NULL
            """
        )
        dated = cursor.fetchall()
        cursor.execute("DELETE FROM m7_item_link")
        values = [
            (_text(row.get("ReceivingItemId")), _text(row.get("SourceItemId")), row.get("Factor"))
            for row in rows
            if _text(row.get("ReceivingItemId")) and _text(row.get("SourceItemId"))
        ]
        cursor.executemany(
            """
            INSERT INTO m7_item_link (receiving_item_number, source_item_number, factor, active)
            VALUES (%s, %s, %s, 1)
            """,
            values,
        )
        restored = 0
        for receiving, source, factor, active, to_date in dated:
            cursor.execute(
                """
                UPDATE m7_item_link SET to_date=%s
                WHERE receiving_item_number=%s AND source_item_number=%s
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
    conn.commit()
    return f"{len(values)} links; {restored} end dates kept"


def _merge_sales(conn, rows: list[dict], from_date: str, full: bool) -> str:
    with conn.cursor() as cursor:
        cursor.execute("SELECT id, item_number FROM items")
        ids = {str(number): item_id for item_id, number in cursor.fetchall()}
        history = []
        negative = 0
        for row in rows:
            item = _text(row.get("ItemId"))
            if item not in ids or row.get("SalesQty") is None:
                continue
            qty = row.get("SalesQty")
            if float(qty) < 0:
                negative += 1
            history.append((ids[item], dt.date(int(row["Year"]), int(row["Month"]), 1), qty))
        if full:
            cursor.execute("DELETE FROM item_histories")
        else:
            cursor.execute("DELETE FROM item_histories WHERE consumption_date >= %s", (from_date,))
        for start in range(0, len(history), 4000):
            cursor.executemany(
                "INSERT INTO item_histories (item_id, consumption_date, qty) VALUES (%s, %s, %s)",
                history[start:start + 4000],
            )
    conn.commit()
    return f"{len(history)} months, {negative} negative"


def _merge_market(conn, rows: list[dict]) -> str:
    with conn.cursor() as cursor:
        cursor.execute("DELETE FROM m7_market_forecast")
        values = [
            (_text(row.get("ItemId")), int(row["Year"]), int(row["Month"]), row.get("Qty"))
            for row in rows
            if _text(row.get("ItemId")) and row.get("Qty") is not None
        ]
        cursor.executemany(
            """
            INSERT INTO m7_market_forecast (item_number, forecast_year, forecast_month, qty)
            VALUES (%s, %s, %s, %s)
            """,
            values,
        )
    conn.commit()
    return f"{len(values)} months"


def _merge_usage(conn, rows: list[dict], from_date: str, full: bool) -> str:
    with conn.cursor() as cursor:
        cursor.execute("SELECT item_number FROM items")
        known = {str(row[0]) for row in cursor.fetchall()}
        values = [
            (_text(row.get("ItemId")), int(row["Year"]), int(row["Month"]), row.get("ProductionUsageQty"))
            for row in rows
            if _text(row.get("ItemId")) in known and row.get("ProductionUsageQty") is not None
        ]
        if full:
            cursor.execute("DELETE FROM m7_production_usage")
        else:
            year, month, _day = from_date.split("-")
            cursor.execute(
                """
                DELETE FROM m7_production_usage
                WHERE usage_year > %s OR (usage_year = %s AND usage_month >= %s)
                """,
                (int(year), int(year), int(month)),
            )
        for start in range(0, len(values), 4000):
            cursor.executemany(
                """
                INSERT INTO m7_production_usage (item_number, usage_year, usage_month, qty)
                VALUES (%s, %s, %s, %s)
                """,
                values[start:start + 4000],
            )
    conn.commit()
    return f"{len(values)} months"


def _merge_supply(conn, rows: list[dict]) -> str:
    kept = []
    skipped = 0
    for row in rows:
        order_type = _text(row.get("OrderType")) or ""
        level = _text(row.get("Level")) or ""
        if order_type not in SUPPLY_TYPES or level not in SUPPLY_LEVELS:
            skipped += 1
            continue
        kept.append(row)
    loaded = replace_supply_orders(conn, kept)["inserted_rows"]
    return f"{loaded} lines kept; {skipped} skipped"


def test_connection(database: str) -> dict:
    assert_m7_database_allowed(database)
    with db.connection(database) as conn:
        create_m7_tables(conn)
        settings = _settings(conn)
    _require_connection(settings)
    sql_connection = _connect(settings)
    try:
        cursor = sql_connection.cursor()
        cursor.execute("SELECT DB_NAME()")
        name = cursor.fetchone()[0]
        cursor.execute(
            "SELECT TOP 1 ITEMID FROM INVENTTABLE WHERE DATAAREAID = ?",
            settings["sql_data_area"],
        )
        cursor.fetchone()
    finally:
        sql_connection.close()
    return {
        "ok": True,
        "action": "test",
        "detail": f"Connected to {name} as {settings['sql_user'].strip()}, company {settings['sql_data_area']}.",
    }


def _run(database: str, full: bool) -> None:
    global _running
    run_id = str(uuid.uuid4())
    try:
        try:
            with db.connection(database) as conn:
                create_m7_tables(conn)
                settings = _settings(conn)
                from_date, use_full = _from_date(conn, settings, full)
            _require_connection(settings)
            sql_connection = _connect(settings)
        except Exception as exc:
            log.exception("AX run failed before the first feed")
            _set_detail(str(exc))
            with db.connection(database) as conn:
                _log(conn, run_id, "connect", dt.datetime.now(), "error", None, str(exc))
            return
        try:
            sql_connection.timeout = 1800
            failed = False
            for feed, filename, windowed in FEEDS:
                started = dt.datetime.now()
                _set_detail(feed)
                with db.connection(database) as conn:
                    log_id = _log_start(conn, run_id, feed, started)
                try:
                    sql = _prepare_sql(filename, settings["sql_data_area"], from_date if windowed else None)
                    rows = _fetch(sql_connection, sql)
                    with db.connection(database) as conn:
                        message = _merge(conn, feed, rows, database, from_date, use_full)
                        _log_finish(conn, log_id, "ok", len(rows), message)
                except Exception as exc:
                    log.exception("AX feed %s failed", feed)
                    failed = True
                    _set_detail(str(exc))
                    with db.connection(database) as conn:
                        _log_finish(conn, log_id, "error", None, str(exc))
            if not failed:
                _set_detail("Finished.")
        finally:
            sql_connection.close()
    finally:
        with _lock:
            _running = False


def _set_detail(text: str) -> None:
    global _detail
    with _lock:
        _detail = text


def run_status() -> dict[str, object]:
    with _lock:
        return {"running": _running, "detail": _detail}


def start_run(database: str, full: bool) -> bool:
    global _running
    assert_m7_database_allowed(database)
    with _lock:
        if _running:
            return False
        _running = True
        _detail = "Running."
    thread = threading.Thread(target=_run, args=(database, full), daemon=True)
    thread.start()
    return True


def maybe_run_scheduled() -> None:
    if os.getenv("M7_SYNC_SCHEDULE", "").strip() != "1":
        return
    database = (os.getenv("MYSQL_DATABASE") or "").strip()
    if not database:
        return
    try:
        assert_m7_database_allowed(database)
    except LiveDatabaseRefused:
        return
    with db.connection(database) as conn:
        settings = _settings(conn)
        if settings.get("ax_sync_enabled") != "1":
            return
        now = dt.datetime.now()
        hour, minute = (settings.get("ax_sync_time") or "05:30").split(":")
        if (now.hour, now.minute) < (int(hour), int(minute)):
            return
        today = now.date().isoformat()
        if settings.get("ax_sync_last_date") == today:
            return
        with conn.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO m7_settings (setting_key, setting_value) VALUES ('ax_sync_last_date', %s)
                ON DUPLICATE KEY UPDATE setting_value = VALUES(setting_value)
                """,
                (today,),
            )
        conn.commit()
    if not start_run(database, full=False):
        return


def schedule_loop() -> None:
    while True:
        time.sleep(30)
        try:
            maybe_run_scheduled()
        except Exception:
            log.exception("AX schedule check failed")
