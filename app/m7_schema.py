"""New M7 tables. These are created only on a new customer database.

The statements never alter items, item_histories, or any other existing table.
drilling, smart_stock, and consumables are refused before any connection is used
to create tables.
"""

from __future__ import annotations

# demo is the registered name of the smart_stock database.
LIVE_PURCHASING_DATABASES = frozenset({"drilling", "smart_stock", "consumables", "demo"})


class LiveDatabaseRefused(Exception):
    """Raised when a caller asks to prepare M7 tables on a live purchasing database."""


def assert_m7_database_allowed(name: str) -> str:
    logical = (name or "").strip()
    if not logical:
        raise ValueError("Database name is required")
    if logical.casefold() in LIVE_PURCHASING_DATABASES:
        raise LiveDatabaseRefused(
            f"{logical} is a live purchasing database. M7 tables are not created there."
        )
    return logical


CREATE_TABLES: dict[str, str] = {
    "m7_settings": """
        CREATE TABLE IF NOT EXISTS m7_settings (
            setting_key VARCHAR(64) NOT NULL PRIMARY KEY,
            setting_value TEXT NOT NULL
        )
    """,
    "m7_forecast_class": """
        CREATE TABLE IF NOT EXISTS m7_forecast_class (
            code VARCHAR(16) NOT NULL PRIMARY KEY,
            label VARCHAR(64) NOT NULL,
            handling VARCHAR(16) NOT NULL,
            history_for_links TINYINT NOT NULL DEFAULT 1,
            in_export TINYINT NOT NULL DEFAULT 1,
            use_safety_stock TINYINT NOT NULL DEFAULT 0,
            note VARCHAR(255) NOT NULL DEFAULT ''
        )
    """,
    "m7_item_handling": """
        CREATE TABLE IF NOT EXISTS m7_item_handling (
            item_number VARCHAR(64) NOT NULL PRIMARY KEY,
            handling_override VARCHAR(16) NULL,
            easter TINYINT NOT NULL DEFAULT 0
        )
    """,
    "m7_item_class": """
        CREATE TABLE IF NOT EXISTS m7_item_class (
            item_number VARCHAR(64) NOT NULL PRIMARY KEY,
            class_code VARCHAR(16) NOT NULL
        )
    """,
    "m7_abc_class": """
        CREATE TABLE IF NOT EXISTS m7_abc_class (
            code VARCHAR(1) NOT NULL PRIMARY KEY,
            use_safety_stock TINYINT NOT NULL DEFAULT 0
        )
    """,
    "m7_item_revenue_abc": """
        CREATE TABLE IF NOT EXISTS m7_item_revenue_abc (
            item_number VARCHAR(64) NOT NULL PRIMARY KEY,
            abc_code VARCHAR(1) NOT NULL
        )
    """,
    "m7_item_safety": """
        CREATE TABLE IF NOT EXISTS m7_item_safety (
            item_number VARCHAR(64) NOT NULL PRIMARY KEY,
            mode VARCHAR(16) NOT NULL DEFAULT '',
            service_level DECIMAL(8, 4) NULL,
            qty_override DECIMAL(18, 4) NULL
        )
    """,
    "m7_item_link": """
        CREATE TABLE IF NOT EXISTS m7_item_link (
            id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
            receiving_item_number VARCHAR(64) NOT NULL,
            source_item_number VARCHAR(64) NOT NULL,
            factor DECIMAL(18, 4) NOT NULL,
            active TINYINT NOT NULL DEFAULT 1,
            to_date DATE NULL,
            KEY idx_m7_item_link_receiving (receiving_item_number),
            KEY idx_m7_item_link_source (source_item_number)
        )
    """,
    "m7_market_forecast": """
        CREATE TABLE IF NOT EXISTS m7_market_forecast (
            item_number VARCHAR(64) NOT NULL,
            forecast_year SMALLINT NOT NULL,
            forecast_month TINYINT NOT NULL,
            qty DECIMAL(18, 4) NOT NULL,
            PRIMARY KEY (item_number, forecast_year, forecast_month)
        )
    """,
    "m7_production_usage": """
        CREATE TABLE IF NOT EXISTS m7_production_usage (
            item_number VARCHAR(64) NOT NULL,
            usage_year SMALLINT NOT NULL,
            usage_month TINYINT NOT NULL,
            qty DECIMAL(18, 4) NOT NULL,
            PRIMARY KEY (item_number, usage_year, usage_month)
        )
    """,
    # Weekly stock from the ERP, in the inventory unit. One row per item and week.
    "m7_stock_week": """
        CREATE TABLE IF NOT EXISTS m7_stock_week (
            item_number VARCHAR(64) NOT NULL,
            week_start DATE NOT NULL,
            week_end DATE NOT NULL,
            stock_end DECIMAL(18, 4) NOT NULL,
            min_stock DECIMAL(18, 4) NOT NULL,
            days_zero SMALLINT NOT NULL DEFAULT 0,
            in_qty DECIMAL(18, 4) NOT NULL DEFAULT 0,
            out_qty DECIMAL(18, 4) NOT NULL DEFAULT 0,
            PRIMARY KEY (item_number, week_start)
        )
    """,
    # Supply orders from the ERP: planned (MRP) and firmed production and purchase lines.
    # Qty is in the item's inventory unit. Level says how committed the line is:
    # Planned, PlannedApproved, Firmed, Scheduled, Confirmed, Started.
    "m7_supply_order": """
        CREATE TABLE IF NOT EXISTS m7_supply_order (
            id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
            item_number VARCHAR(64) NOT NULL,
            order_type VARCHAR(16) NOT NULL,
            level VARCHAR(16) NOT NULL,
            order_id VARCHAR(64) NOT NULL DEFAULT '',
            account VARCHAR(64) NOT NULL DEFAULT '',
            order_date DATE NULL,
            delivery_date DATE NOT NULL,
            confirmed_date DATE NULL,
            qty DECIMAL(18, 4) NOT NULL,
            overdue TINYINT NOT NULL DEFAULT 0,
            KEY idx_m7_supply_order_item (item_number)
        )
    """,
    "m7_forecast": """
        CREATE TABLE IF NOT EXISTS m7_forecast (
            id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
            item_number VARCHAR(64) NOT NULL,
            forecast_year SMALLINT NOT NULL,
            forecast_month TINYINT NOT NULL,
            qty DECIMAL(18, 4) NOT NULL,
            model VARCHAR(64) NULL,
            forecast_group VARCHAR(32) NULL,
            run_id VARCHAR(64) NULL,
            UNIQUE KEY uq_m7_forecast_item_month (item_number, forecast_year, forecast_month)
        )
    """,
    "m7_forecast_override": """
        CREATE TABLE IF NOT EXISTS m7_forecast_override (
            id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
            item_number VARCHAR(64) NOT NULL,
            forecast_year SMALLINT NOT NULL,
            forecast_month TINYINT NOT NULL,
            qty DECIMAL(18, 4) NOT NULL,
            UNIQUE KEY uq_m7_forecast_override_item_month (item_number, forecast_year, forecast_month)
        )
    """,
    "m7_forecast_run": """
        CREATE TABLE IF NOT EXISTS m7_forecast_run (
            id VARCHAR(64) NOT NULL PRIMARY KEY,
            started_at DATETIME NOT NULL,
            finished_at DATETIME NULL,
            status VARCHAR(16) NOT NULL,
            model VARCHAR(64) NULL,
            scope VARCHAR(64) NULL,
            item_count INT NOT NULL DEFAULT 0,
            message TEXT NOT NULL
        )
    """,
    "m7_sync_log": """
        CREATE TABLE IF NOT EXISTS m7_sync_log (
            id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
            started_at DATETIME NOT NULL,
            status VARCHAR(16) NOT NULL,
            message TEXT NOT NULL
        )
    """,
    "m7_sync_feed": """
        CREATE TABLE IF NOT EXISTS m7_sync_feed (
            id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
            run_id VARCHAR(64) NOT NULL,
            feed VARCHAR(40) NOT NULL,
            started_at DATETIME NOT NULL,
            finished_at DATETIME NULL,
            rows_loaded INT NULL,
            status VARCHAR(16) NOT NULL,
            message TEXT NULL,
            KEY idx_m7_sync_feed_run (run_id, id)
        )
    """,
}


def ensure_forecast_class_safety_stock(conn) -> str:
    """Add the class flag that marks items whose safety stock is exported."""
    with conn.cursor() as cursor:
        cursor.execute("SHOW COLUMNS FROM m7_forecast_class LIKE 'use_safety_stock'")
        if cursor.fetchone():
            return "already present"
        cursor.execute(
            "ALTER TABLE m7_forecast_class ADD COLUMN use_safety_stock TINYINT NOT NULL DEFAULT 0"
        )
    conn.commit()
    return "added"


def ensure_abc_classes(conn) -> None:
    """Seed the revenue ABC letters. Safety stock is decided here, not on the forecast class."""
    with conn.cursor() as cursor:
        cursor.executemany(
            "INSERT IGNORE INTO m7_abc_class (code, use_safety_stock) VALUES (%s, 0)",
            [("A",), ("B",), ("C",)],
        )
    conn.commit()


def ensure_item_handling_easter(conn) -> str:
    """Mark an item as páska so its forecast uses the Easter month placement."""
    with conn.cursor() as cursor:
        cursor.execute("SHOW COLUMNS FROM m7_item_handling LIKE 'easter'")
        if cursor.fetchone():
            return "already present"
        cursor.execute(
            "ALTER TABLE m7_item_handling ADD COLUMN easter TINYINT NOT NULL DEFAULT 0"
        )
    conn.commit()
    return "added"


def ensure_item_supply_columns(conn) -> str:
    """Lead-time source and coverage (þekja) on the item. Empty until an item feed brings them."""
    columns = (
        ("lead_source", "VARCHAR(20) NULL"),
        ("coverage_code", "TINYINT NULL"),
        ("coverage_days", "INT NULL"),
        ("coverage_group", "VARCHAR(40) NULL"),
    )
    added = []
    with conn.cursor() as cursor:
        for name, definition in columns:
            cursor.execute("SHOW COLUMNS FROM items LIKE %s", (name,))
            if cursor.fetchone():
                continue
            cursor.execute(f"ALTER TABLE items ADD COLUMN {name} {definition}")
            added.append(name)
    conn.commit()
    return "added " + ", ".join(added) if added else "already present"


def ensure_item_safety_columns(conn) -> str:
    """Per-item production time, and the safety stock last returned by the engine."""
    columns = (
        ("production_days", "INT NULL"),
        ("calculated_qty", "DECIMAL(18, 4) NULL"),
        ("calculated_source", "VARCHAR(20) NULL"),
        ("calculated_check", "VARCHAR(20) NULL"),
        ("calculated_days", "INT NULL"),
        ("calculated_service_level", "DECIMAL(8, 4) NULL"),
        ("calculated_history_end", "DATE NULL"),
        ("calculated_model", "VARCHAR(64) NULL"),
        ("calculated_monthly", "MEDIUMTEXT NULL"),
    )
    added = []
    with conn.cursor() as cursor:
        cursor.execute("SHOW TABLES LIKE 'm7_item_safety'")
        if not cursor.fetchone():
            return "missing table"
        for name, definition in columns:
            cursor.execute("SHOW COLUMNS FROM m7_item_safety LIKE %s", (name,))
            if cursor.fetchone():
                continue
            cursor.execute(f"ALTER TABLE m7_item_safety ADD COLUMN {name} {definition}")
            added.append(name)
    conn.commit()
    return "added " + ", ".join(added) if added else "already present"


def ensure_forecast_group(conn) -> str:
    """The history group chosen with the model, for example season."""
    with conn.cursor() as cursor:
        cursor.execute("SHOW TABLES LIKE 'm7_forecast'")
        if not cursor.fetchone():
            return "missing table"
        cursor.execute("SHOW COLUMNS FROM m7_forecast LIKE 'forecast_group'")
        if cursor.fetchone():
            return "already present"
        cursor.execute("ALTER TABLE m7_forecast ADD COLUMN forecast_group VARCHAR(32) NULL")
    conn.commit()
    return "added"


def ensure_item_link_to_date(conn) -> str:
    """Add to_date on an existing m7_item_link. New databases get it from CREATE TABLE."""
    with conn.cursor() as cursor:
        cursor.execute("SHOW COLUMNS FROM m7_item_link LIKE 'to_date'")
        if cursor.fetchone():
            return "already present"
        cursor.execute("ALTER TABLE m7_item_link ADD COLUMN to_date DATE NULL")
    conn.commit()
    return "added"


def create_m7_tables(conn) -> dict[str, str]:
    """Create the new tables on an already-checked customer connection."""
    states: dict[str, str] = {}
    with conn.cursor() as cursor:
        for name, statement in CREATE_TABLES.items():
            cursor.execute("SHOW TABLES LIKE %s", (name,))
            states[name] = "already present" if cursor.fetchone() else "created"
            cursor.execute(statement)
    conn.commit()
    ensure_item_link_to_date(conn)
    ensure_item_handling_easter(conn)
    ensure_item_supply_columns(conn)
    ensure_item_safety_columns(conn)
    ensure_forecast_group(conn)
    ensure_forecast_class_safety_stock(conn)
    ensure_abc_classes(conn)
    return states


SUPPLY_LEVELS = ("Planned", "PlannedApproved", "Firmed", "Scheduled", "Confirmed", "Started")
SUPPLY_TYPES = ("Production", "Purchase")


def normalize_supply_order_rows(rows: list[dict]) -> list[tuple]:
    """Validate ERP supply order lines (SupplyOrders extract) for one bulk replace.

    Expected keys: ItemId, OrderType, Level, OrderId, Account, OrderDate,
    DeliveryDate, ConfirmedDate, Qty, Overdue. Qty must be in the inventory unit.
    """
    def text(value) -> str:
        return "" if value is None else str(value).strip()

    def day(value) -> str | None:
        raw = text(value)
        if not raw or raw.upper() == "NULL":
            return None
        raw = raw[:10]
        if "." in raw:
            parts = raw.split(".")
            return f"{int(parts[2]):04d}-{int(parts[1]):02d}-{int(parts[0]):02d}"
        parts = raw.split("-")
        return f"{int(parts[0]):04d}-{int(parts[1]):02d}-{int(parts[2]):02d}"

    prepared: list[tuple] = []
    for row in rows or []:
        item_number = text(row.get("ItemId") or row.get("item_number"))
        if not item_number:
            continue
        order_type = text(row.get("OrderType") or row.get("order_type"))
        level = text(row.get("Level") or row.get("level"))
        if order_type not in SUPPLY_TYPES:
            raise ValueError(f"Unknown OrderType {order_type!r} for {item_number}")
        if level not in SUPPLY_LEVELS:
            raise ValueError(f"Unknown Level {level!r} for {item_number}")
        delivery = day(row.get("DeliveryDate") or row.get("delivery_date"))
        if not delivery:
            raise ValueError(f"DeliveryDate missing for {item_number}")
        qty = float(text(row.get("Qty") or row.get("qty")).replace(",", "."))
        if qty <= 0:
            continue
        overdue_raw = text(row.get("Overdue") or row.get("overdue"))
        prepared.append(
            (
                item_number,
                order_type,
                level,
                text(row.get("OrderId") or row.get("order_id"))[:64],
                text(row.get("Account") or row.get("account"))[:64],
                day(row.get("OrderDate") or row.get("order_date")),
                delivery,
                day(row.get("ConfirmedDate") or row.get("confirmed_date")),
                qty,
                1 if overdue_raw in ("1", "true", "True") else 0,
            )
        )
    return prepared


def replace_supply_orders(conn, rows: list[dict]) -> dict[str, int]:
    """Replace every supply order line. The extract is a full snapshot."""
    prepared = normalize_supply_order_rows(rows)
    with conn.cursor() as cursor:
        cursor.execute(CREATE_TABLES["m7_supply_order"])
        cursor.execute("DELETE FROM m7_supply_order")
        if prepared:
            cursor.executemany(
                """
                INSERT INTO m7_supply_order
                    (item_number, order_type, level, order_id, account,
                     order_date, delivery_date, confirmed_date, qty, overdue)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                prepared,
            )
    conn.commit()
    return {"inserted_rows": len(prepared), "items": len({row[0] for row in prepared})}


def _day(value) -> str | None:
    raw = "" if value is None else str(value).strip()
    if not raw or raw.upper() == "NULL":
        return None
    raw = raw[:10]
    if "." in raw:
        parts = raw.split(".")
        return f"{int(parts[2]):04d}-{int(parts[1]):02d}-{int(parts[0]):02d}"
    parts = raw.split("-")
    return f"{int(parts[0]):04d}-{int(parts[1]):02d}-{int(parts[2]):02d}"


def normalize_stock_history_rows(rows: list[dict]) -> list[tuple]:
    """Validate weekly stock history (StockHistory extract) for one bulk replace.

    Expected keys: ItemId, WeekStart, WeekEnd, StockEndOfWeek, MinStock,
    DaysZeroOrBelow, InQty, OutQty. Quantities are in the inventory unit.
    The current, unfinished week is kept; the chart stops it at today.
    """
    def text(value) -> str:
        return "" if value is None else str(value).strip()

    def qty(value, default=None):
        raw = text(value).replace(",", ".")
        if not raw:
            return default
        return float(raw)

    prepared: dict[tuple[str, str], tuple] = {}
    for row in rows or []:
        item_number = text(row.get("ItemId") or row.get("item_number"))
        if not item_number:
            continue
        week_start = _day(row.get("WeekStart") or row.get("week_start"))
        week_end = _day(row.get("WeekEnd") or row.get("week_end"))
        if not week_start or not week_end:
            raise ValueError(f"Week dates missing for {item_number}")
        stock_end = qty(row.get("StockEndOfWeek") if row.get("StockEndOfWeek") is not None else row.get("stock_end"))
        if stock_end is None:
            continue
        min_stock = qty(row.get("MinStock") if "MinStock" in row or "min_stock" in row else None, stock_end)
        if min_stock is None:
            min_stock = stock_end
        days = qty(row.get("DaysZeroOrBelow") if row.get("DaysZeroOrBelow") is not None else row.get("days_zero"), 0) or 0
        prepared[(item_number, week_start)] = (
            item_number,
            week_start,
            week_end,
            stock_end,
            min_stock,
            int(days),
            qty(row.get("InQty") if row.get("InQty") is not None else row.get("in_qty"), 0) or 0,
            qty(row.get("OutQty") if row.get("OutQty") is not None else row.get("out_qty"), 0) or 0,
        )
    return list(prepared.values())


def replace_stock_history(conn, rows: list[dict]) -> dict[str, int]:
    """Replace every weekly stock row. The extract is a full snapshot."""
    prepared = normalize_stock_history_rows(rows)
    with conn.cursor() as cursor:
        cursor.execute(CREATE_TABLES["m7_stock_week"])
        cursor.execute("DELETE FROM m7_stock_week")
        chunk = 4000
        for start in range(0, len(prepared), chunk):
            cursor.executemany(
                """
                INSERT INTO m7_stock_week
                    (item_number, week_start, week_end, stock_end, min_stock,
                     days_zero, in_qty, out_qty)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                prepared[start:start + chunk],
            )
    conn.commit()
    return {"inserted_rows": len(prepared), "items": len({row[0] for row in prepared})}


def normalize_m7_forecast_rows(rows: list[dict]) -> tuple[list[tuple], list[str]]:
    """Validate forecast month rows for one bulk replace.

    Returns (insert tuples, distinct item numbers to clear first).
    """
    prepared: list[tuple] = []
    items: list[str] = []
    seen: set[str] = set()
    for row in rows or []:
        if not isinstance(row, dict):
            raise ValueError("Each forecast row must be an object")
        item_number = str(row.get("item_number") or "").strip()
        if not item_number:
            raise ValueError("item_number is required")
        try:
            year = int(row.get("forecast_year"))
            month = int(row.get("forecast_month"))
            qty = float(row.get("qty"))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Bad forecast row for {item_number}: {exc}") from exc
        if month < 1 or month > 12:
            raise ValueError(f"Bad forecast month {month} for {item_number}")
        model = row.get("model")
        run_id = row.get("run_id")
        group = row.get("forecast_group")
        site = str(row.get("site") or "").strip()[:16]
        prepared.append(
            (
                item_number,
                year,
                month,
                qty,
                None if model is None else str(model)[:64],
                None if run_id is None else str(run_id)[:64],
                site,
                None if group is None else str(group)[:32],
            )
        )
        if item_number not in seen:
            seen.add(item_number)
            items.append(item_number)
    return prepared, items


def replace_m7_forecast(conn, rows: list[dict]) -> dict[str, int]:
    """Delete existing months for the given items, then insert the new rows.

    One transaction. Items with no successful months must not be passed in;
    their previous forecast stays.
    """
    prepared, items = normalize_m7_forecast_rows(rows)
    with conn.cursor() as cursor:
        cursor.execute("SHOW TABLES LIKE %s", ("m7_forecast",))
        if not cursor.fetchone():
            raise ValueError("m7_forecast is missing")
        cursor.execute("SHOW COLUMNS FROM m7_forecast LIKE 'site'")
        has_site = cursor.fetchone() is not None
        deleted = 0
        if items and not has_site:
            for start in range(0, len(items), 500):
                chunk = items[start : start + 500]
                placeholders = ", ".join(["%s"] * len(chunk))
                cursor.execute(
                    f"DELETE FROM m7_forecast WHERE item_number IN ({placeholders})",
                    chunk,
                )
                deleted += cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0
        if items and has_site:
            pairs = sorted({(row[0], row[6]) for row in prepared})
            for item_number, site in pairs:
                cursor.execute(
                    "DELETE FROM m7_forecast WHERE item_number = %s AND site = %s",
                    (item_number, site),
                )
                deleted += cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0
        if prepared and has_site:
            cursor.executemany(
                """
                INSERT INTO m7_forecast
                    (item_number, forecast_year, forecast_month, qty, model, run_id, site, forecast_group)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                prepared,
            )
        elif prepared:
            cursor.executemany(
                """
                INSERT INTO m7_forecast
                    (item_number, forecast_year, forecast_month, qty, model, run_id, forecast_group)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                [(*row[:6], row[7]) for row in prepared],
            )
    conn.commit()
    return {
        "items": len(items),
        "deleted_rows": deleted,
        "inserted_rows": len(prepared),
    }
