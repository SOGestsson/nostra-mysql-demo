"""Read-only M7 tools for a model connected over MCP.

The login chooses the company. A company user can read only the database
named on that user. From the nostra-mysql-demo directory this listens at
http://127.0.0.1:8765/mcp :

    python -m app.m7_mcp
"""

from __future__ import annotations

import os
from collections import Counter, defaultdict
from datetime import date

import mysql.connector

from app import auth as auth_module
from app import db
from app.m7_access import user_may_open_database
from app.m7_mcp_data import (
    COMMITTED_LEVELS,
    Company,
    add_month,
    as_day,
    attention,
    data_problems,
    day_text,
    effective_handling,
    final_qty,
    history_periods,
    horizon,
    idle_stock,
    item_outlook,
    item_page,
    late_orders,
    named,
    not_covered,
    num,
    order_settings_risks,
    orders_to_place,
    override_changes,
    overstock,
    period_of,
    plan_status,
    round_qty,
    short_items,
    stock_freshness,
    within_days,
)

_session: dict | None = None
# Login from M7_MCP_EMAIL / M7_MCP_PASSWORD that has not succeeded yet. The server
# must start even when the database cannot be reached (e.g. VPN not connected when
# the Claude app starts), so the login is retried on the first tool call instead.
_pending_login: tuple[str, str] | None = None


def company_connection(database: str):
    cfg = db._get_db_config(database)
    host = os.getenv("M7_DB_HOST", "").strip() or cfg["host"]
    return mysql.connector.connect(
        host=host,
        port=int(cfg["port"]),
        user=cfg["username"],
        password=cfg["password"],
        database=cfg["database_name"],
        autocommit=True,
    )


def current_user() -> dict:
    if _session is None and _pending_login is not None:
        email, password = _pending_login
        try:
            login_user(email, password)
        except Exception as e:  # database down, VPN off, wrong password ...
            raise RuntimeError(
                f"Cannot log in to the M7 database as {email}: {e}. "
                "Check the VPN / network connection to the database server and try again."
            ) from e
    if _session is None:
        raise RuntimeError("Log in first. This connection has no company user yet.")
    return _session


def login_user(email: str, password: str) -> dict:
    global _session, _pending_login
    result = auth_module.login_user(email=email.strip(), password=password)
    user = result["user"]
    _session = user
    _pending_login = None
    return {
        "email": user["email"],
        "database": user["database_name"],
        "is_m7_admin": bool(user.get("is_m7_admin")),
    }


def database_for_session() -> str:
    """The company this login may read. A company user cannot name another one."""
    user = current_user()
    name = str(user.get("database_name") or "").strip()
    if not name:
        raise RuntimeError("This login has no database.")
    product = ""
    if user.get("is_admin") or user.get("is_m7_admin"):
        product = auth_module.database_product(name)
    if not user_may_open_database(user, name, product):
        raise RuntimeError("This login cannot open that database.")
    return name


def _site() -> str:
    """The address people use for the M7 site. Item links are built on it."""
    return os.getenv("M7_SITE_URL", "")


def _rows(conn, sql: str, params: tuple = ()) -> list[dict]:
    with conn.cursor(dictionary=True) as cursor:
        cursor.execute(sql, params)
        return list(cursor.fetchall())


def _settings(conn) -> dict:
    found = {}
    for row in _rows(conn, "SELECT setting_key, setting_value FROM m7_settings"):
        found[row["setting_key"]] = row["setting_value"]
    return found


def _months(conn, table: str, year: str, month: str) -> dict[str, dict[str, float]]:
    found: dict[str, dict[str, float]] = defaultdict(dict)
    for row in _rows(conn, f"SELECT item_number, {year} AS y, {month} AS m, qty FROM {table}"):
        found[str(row["item_number"])][f"{int(row['y']):04d}-{int(row['m']):02d}"] = num(row["qty"])
    return dict(found)


def load_company(conn, today: date, database: str) -> Company:
    """Read the company once. Every list and every item answer is worked out from this."""
    periods = horizon(_settings(conn), today)
    items: dict[str, dict] = {}
    number_by_id = {}
    for row in _rows(
        conn,
        """
        SELECT id, item_number, description, vendor_name, product_group_name, price,
               stock_level, qty_on_order, del_time, moq, order_multiple
        FROM items
        WHERE item_number IS NOT NULL AND item_number <> ''
        """,
    ):
        number = str(row["item_number"])
        items[number] = row
        number_by_id[row["id"]] = number
    class_rules = {
        str(row["code"]).upper(): row
        for row in _rows(conn, "SELECT code, handling, in_export FROM m7_forecast_class")
    }
    for row in _rows(conn, "SELECT item_number, class_code FROM m7_item_class"):
        item = items.get(str(row["item_number"]))
        if item is None:
            continue
        code = str(row["class_code"] or "").upper() or None
        item["class_code"] = code
        rule = class_rules.get(code or "")
        item["in_export"] = bool(rule and int(rule["in_export"] or 0) == 1)
    for row in _rows(conn, "SELECT item_number, handling_override, easter FROM m7_item_handling"):
        item = items.get(str(row["item_number"]))
        if item is not None:
            item["handling_override"] = row["handling_override"] or None
            item["easter"] = bool(row["easter"])

    model = _months(conn, "m7_forecast", "forecast_year", "forecast_month")
    market = _months(conn, "m7_market_forecast", "forecast_year", "forecast_month")
    saved = _months(conn, "m7_forecast_override", "forecast_year", "forecast_month")
    takes_forecast: set[str] = set()
    override: dict[str, dict[str, float]] = {}
    baseline: dict[str, dict[str, float]] = {}
    demand: dict[str, dict[str, float]] = {}
    for number, item in items.items():
        rule = class_rules.get(item.get("class_code") or "")
        handling = effective_handling(item.get("handling_override"), rule["handling"] if rule else None)
        takes = handling == "forecast"
        if takes:
            takes_forecast.add(number)
        manual = {period: qty for period, qty in saved.get(number, {}).items() if period in periods}
        if manual:
            override[number] = manual
        before, final = {}, {}
        for period in periods:
            model_qty = model.get(number, {}).get(period)
            market_qty = market.get(number, {}).get(period)
            base = final_qty(model_qty, market_qty, None, takes)
            qty = final_qty(model_qty, market_qty, manual.get(period), takes)
            if base is not None:
                before[period] = base
            if qty is not None:
                final[period] = qty
        if before:
            baseline[number] = before
        if final:
            demand[number] = final

    window = history_periods(today)
    window_start = int(window[0].replace("-", ""))
    sold: dict[str, dict[str, float]] = defaultdict(dict)
    for row in _rows(
        conn,
        """
        SELECT i.item_number, h.consumption_date, h.qty
        FROM item_histories h
        JOIN items i ON i.id = h.item_id
        WHERE h.consumption_date >= %s
        """,
        (f"{window[0]}-01",),
    ):
        period = (day_text(row["consumption_date"]) or "")[:7]
        if period in window:
            sold[str(row["item_number"])][period] = sold[str(row["item_number"])].get(period, 0.0) + num(row["qty"])
    used: dict[str, dict[str, float]] = defaultdict(dict)
    for row in _rows(
        conn,
        """
        SELECT item_number, usage_year, usage_month, qty
        FROM m7_production_usage
        WHERE usage_year * 100 + usage_month >= %s
        """,
        (window_start,),
    ):
        period = f"{int(row['usage_year']):04d}-{int(row['usage_month']):02d}"
        if period in window:
            used[str(row["item_number"])][period] = num(row["qty"])

    supply: dict[str, list[dict]] = defaultdict(list)
    for row in _rows(
        conn,
        """
        SELECT item_number, order_type, level, order_id, order_date, delivery_date, confirmed_date, qty
        FROM m7_supply_order
        ORDER BY delivery_date, id
        """,
    ):
        supply[str(row["item_number"])].append(row)
    on_order: dict[str, list[tuple[date, float]]] = defaultdict(list)
    for row in _rows(conn, "SELECT item_id, item_number, est_deliv_date, est_deliv_qty FROM on_order"):
        number = str(row["item_number"] or "") or number_by_id.get(row["item_id"])
        day = as_day(row["est_deliv_date"])
        if number and day:
            on_order[number].append((day, num(row["est_deliv_qty"])))
    stock_dates = {
        str(row["item_number"]): day_text(row["stock_date"])
        for row in _rows(conn, "SELECT item_number, MAX(week_end) AS stock_date FROM m7_stock_week GROUP BY item_number")
    }
    return Company(
        today=today,
        periods=periods,
        site=_site(),
        database=database,
        items=items,
        takes_forecast=takes_forecast,
        model=model,
        market=market,
        override=override,
        baseline=baseline,
        demand=demand,
        sold=dict(sold),
        used=dict(used),
        supply=dict(supply),
        on_order=dict(on_order),
        stock_dates=stock_dates,
    )


def _load() -> Company:
    database = database_for_session()
    with company_connection(database) as conn:
        return load_company(conn, date.today(), database)


def _known(company: Company, item_number: str) -> tuple[str, dict]:
    number = item_number.strip()
    item = company.items.get(number)
    if item is None:
        raise RuntimeError(f"No item {number}.")
    return number, item


def _shown(value) -> float | None:
    return None if value is None else round_qty(value)


def _limit(value, top: int = 100) -> int:
    return min(max(int(value), 1), top)


def _for_vendor(rows: list[dict], vendor: str) -> list[dict]:
    text = vendor.strip().lower()
    if not text:
        return rows
    return [row for row in rows if text in str(row.get("vendor_name") or "").lower()]


def _sales_by_month(conn, item_id, since: date) -> dict[str, float]:
    found: dict[str, float] = defaultdict(float)
    for row in _rows(
        conn,
        "SELECT consumption_date, qty FROM item_histories WHERE item_id = %s AND consumption_date >= %s",
        (item_id, since),
    ):
        found[day_text(row["consumption_date"])[:7]] += num(row["qty"])
    return dict(found)


def _moved_items(conn, today: date) -> set[str]:
    """Items sold or used in production in the last twelve months."""
    since = date(today.year - 1, today.month, 1)
    sold = _rows(
        conn,
        """
        SELECT DISTINCT i.item_number
        FROM item_histories h JOIN items i ON i.id = h.item_id
        WHERE h.consumption_date >= %s AND h.qty <> 0
        """,
        (since,),
    )
    used = _rows(
        conn,
        "SELECT DISTINCT item_number FROM m7_production_usage WHERE usage_year * 100 + usage_month >= %s AND qty <> 0",
        (since.year * 100 + since.month,),
    )
    return {str(row["item_number"]) for row in sold + used}


def find_items(query: str, limit: int = 15) -> dict:
    text = query.strip()
    if not text:
        raise RuntimeError("Enter an item number, a name, or a vendor.")
    like = f"%{text}%"
    database = database_for_session()
    with company_connection(database) as conn:
        rows = _rows(
            conn,
            """
            SELECT item_number, description, vendor_name, stock_level
            FROM items
            WHERE item_number LIKE %s OR description LIKE %s OR vendor_name LIKE %s
            ORDER BY item_number
            LIMIT %s
            """,
            (like, like, like, _limit(limit, 30)),
        )
    return {
        "items": [
            {
                "item_number": row["item_number"],
                "description": row["description"],
                "vendor_name": row["vendor_name"],
                "stock": round_qty(num(row["stock_level"])),
                "page": item_page(_site(), row["item_number"], database),
            }
            for row in rows
        ]
    }


def get_item(item_number: str) -> dict:
    company = _load()
    number, item = _known(company, item_number)
    return {
        **named(company, number),
        "vendor_name": item["vendor_name"],
        "product_group": item["product_group_name"],
        "stock": _shown(None if item["stock_level"] is None else num(item["stock_level"])),
        "stock_date": company.stock_dates.get(number),
        "qty_on_order": round_qty(num(item["qty_on_order"])),
        "lead_days": num(item["del_time"]) or None,
        "moq": num(item["moq"]) or None,
        "order_multiple": num(item["order_multiple"]) or None,
        "forecast_class": item.get("class_code"),
        "final_forecast_uses": "model" if number in company.takes_forecast else "market",
        "easter": bool(item.get("easter")),
    }


def get_forecast(item_number: str) -> dict:
    database = database_for_session()
    with company_connection(database) as conn:
        company = load_company(conn, date.today(), database)
        number, item = _known(company, item_number)
        first = company.periods[0]
        sales = _sales_by_month(conn, item["id"], date(int(first[:4]) - 1, int(first[5:7]), 1))
    months = []
    for period in company.periods:
        months.append({
            "month": period,
            "model_qty": _shown(company.model.get(number, {}).get(period)),
            "market_qty": _shown(company.market.get(number, {}).get(period)),
            "override_qty": _shown(company.override.get(number, {}).get(period)),
            "final_qty": _shown(company.demand.get(number, {}).get(period)),
            "sold_same_month_last_year": _shown(sales.get(f"{int(period[:4]) - 1:04d}{period[4:]}")),
        })
    return {
        **named(company, number),
        "final_forecast_uses": "model" if number in company.takes_forecast else "market",
        "months": months,
    }


def get_sales_history(item_number: str, months: int = 24) -> dict:
    number = item_number.strip()
    today = date.today()
    count = _limit(months, 60)
    year, month = add_month(today.year, today.month, -count)
    database = database_for_session()
    with company_connection(database) as conn:
        found = _rows(conn, "SELECT id, description FROM items WHERE item_number = %s LIMIT 1", (number,))
        if not found:
            raise RuntimeError(f"No item {number}.")
        sales = _sales_by_month(conn, found[0]["id"], date(year, month, 1))
        usage = {
            f"{int(row['usage_year']):04d}-{int(row['usage_month']):02d}": num(row["qty"])
            for row in _rows(
                conn,
                "SELECT usage_year, usage_month, qty FROM m7_production_usage WHERE item_number = %s",
                (number,),
            )
        }
        links = _rows(
            conn,
            """
            SELECT source_item_number, factor, to_date
            FROM m7_item_link
            WHERE receiving_item_number = %s AND active = 1
            """,
            (number,),
        )
    history = []
    for _ in range(count + 1):
        period = f"{year:04d}-{month:02d}"
        history.append({
            "month": period,
            "sold": _shown(sales.get(period)),
            "used_in_production": _shown(usage.get(period)),
        })
        year, month = add_month(year, month)
    return {
        "item_number": number,
        "description": found[0]["description"],
        "page": item_page(_site(), number, database),
        "months": history,
        "forecast_also_uses_history_from": [
            {
                "item_number": row["source_item_number"],
                "factor": num(row["factor"]),
                "until": day_text(row["to_date"]),
            }
            for row in links
        ],
    }


def get_stock_outlook(item_number: str) -> dict:
    company = _load()
    number, item = _known(company, item_number)
    outlook = item_outlook(company, number)
    if outlook is None:
        raise RuntimeError(f"Item {number} has no stock level, so there is nothing to project.")
    firm = outlook["firm"]
    arriving: dict[str, float] = defaultdict(float)
    for day, qty in outlook["firm_arrivals"]:
        if day is not None:
            arriving[period_of(max(day, company.today))] += qty
    demand = company.demand.get(number, {})
    status, _ = plan_status(outlook)
    return {
        **named(company, number),
        "stock": round_qty(num(item["stock_level"])),
        "stock_date": company.stock_dates.get(number),
        "run_out": firm["stockouts"][0]["from"] if firm["stockouts"] else None,
        "stockouts": firm["stockouts"],
        "plan_status": status,
        "stockouts_with_plan": outlook["planned"]["stockouts"] if outlook["planned"] else None,
        "supply_source": outlook["source"],
        "months": [
            {
                "month": period,
                "forecast": _shown(demand.get(period)),
                "firm_arrivals": round_qty(arriving.get(period, 0.0)),
                "stock_at_month_end": round_qty(firm["month_end"][period]),
            }
            for period in company.periods
            if period in firm["month_end"]
        ],
        "orders": [
            {
                "level": line["level"],
                "order_type": line["order_type"],
                "delivery_date": day_text(line["delivery_date"]),
                "qty": round_qty(num(line["qty"])),
                "order_id": line["order_id"],
                "committed": line["level"] in COMMITTED_LEVELS,
            }
            for line in company.supply.get(number, [])[:30]
        ],
    }


def list_attention() -> dict:
    database = database_for_session()
    with company_connection(database) as conn:
        company = load_company(conn, date.today(), database)
    return {"database": database, **attention(company)}


def list_short_items(vendor: str = "", days: int = 0, only_not_covered: bool = False, limit: int = 30) -> dict:
    company = _load()
    rows = _for_vendor(short_items(company), vendor)
    day_key = "run_out"
    if only_not_covered:
        rows = not_covered(rows)
        day_key = "run_out_with_plan"
    if int(days) > 0:
        rows = within_days(rows, day_key, company.today, int(days))
    return {
        **stock_freshness(company),
        "count": len(rows),
        "not_covered_by_plan": len(not_covered(rows)),
        "order_by_passed": sum(1 for row in rows if row["order_by_passed"]),
        "items": rows[:_limit(limit)],
    }


def list_orders_to_place(days: int = 14, order_type: str = "", vendor: str = "", limit: int = 30) -> dict:
    company = _load()
    span = _limit(days, 365)
    rows = _for_vendor(orders_to_place(company, span), vendor)
    kind = order_type.strip().lower()
    if kind:
        rows = [row for row in rows if row["order_type"].lower() == kind]
    by_supplier = Counter(row["vendor_name"] or "no supplier" for row in rows if row["order_type"] == "Purchase")
    return {
        "days": span,
        "count": len(rows),
        "already_late": sum(1 for row in rows if row["days_late"] > 0),
        "purchase_lines_by_supplier": dict(by_supplier.most_common()),
        "lines": rows[:_limit(limit)],
    }


def list_late_orders(limit: int = 30) -> dict:
    rows = late_orders(_load())
    return {"count": len(rows), "orders": rows[:_limit(limit)]}


def list_overstock(months: float = 6, limit: int = 30) -> dict:
    database = database_for_session()
    with company_connection(database) as conn:
        company = load_company(conn, date.today(), database)
        moved = _moved_items(conn, company.today)
    over = overstock(company, float(months))
    idle = idle_stock(company, moved)
    return {
        **stock_freshness(company),
        "months": float(months),
        "overstock_count": len(over),
        "overstock_value": sum(row["value"] for row in over),
        "overstock": over[:_limit(limit)],
        "idle_count": len(idle),
        "idle_value": sum(row["value"] for row in idle),
        "idle_stock": idle[:_limit(limit)],
    }


def list_forecast_overrides(min_change_pct: float = 30, limit: int = 30) -> dict:
    rows = override_changes(_load(), float(min_change_pct))
    return {"count": len(rows), "items": rows[:_limit(limit)]}


def list_order_settings_risks(moq_months: float = 6, line_months: float = 24, limit: int = 30) -> dict:
    rows = order_settings_risks(_load(), float(moq_months), float(line_months))
    return {
        "count": len(rows),
        "moq_months_over": float(moq_months),
        "planned_line_months_over": float(line_months),
        "items": rows[:_limit(limit)],
    }


def list_data_problems(limit: int = 20) -> dict:
    found = data_problems(_load())
    return {name: {"count": len(rows), "first": rows[:_limit(limit)]} for name, rows in found.items()}


def get_data_status() -> dict:
    database = database_for_session()
    with company_connection(database) as conn:
        company = load_company(conn, date.today(), database)
        # scope is 'all' for a run over the whole catalog, 'selected' for chosen items.
        whole = _rows(
            conn,
            """
            SELECT started_at, status, model, item_count
            FROM m7_forecast_run
            WHERE scope = 'all'
            ORDER BY started_at DESC
            LIMIT 1
            """,
        )
        latest = _rows(conn, "SELECT MAX(started_at) AS latest FROM m7_forecast_run")
        sold = _rows(conn, "SELECT MAX(consumption_date) AS latest FROM item_histories")
    lines = [line for rows in company.supply.values() for line in rows]
    last = whole[0] if whole else None
    return {
        "database": database,
        "as_of": company.today.isoformat(),
        **stock_freshness(company),
        "sales_through": (day_text(sold[0]["latest"]) or "")[:7] or None,
        "last_whole_catalog_forecast": None if last is None else {
            "started_at": str(last["started_at"]),
            "status": last["status"],
            "model": last["model"],
            "items": last["item_count"],
        },
        "last_forecast_of_any_item": None if latest[0]["latest"] is None else str(latest[0]["latest"]),
        "horizon": [company.periods[0], company.periods[-1]],
        "items": len(company.items),
        "items_with_final_forecast": len(company.demand),
        "firm_order_lines": sum(1 for line in lines if line["level"] in COMMITTED_LEVELS),
        "planned_order_lines": sum(1 for line in lines if line["level"] == "Planned"),
    }


def build_server():
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP(
        "m7",
        instructions=(
            "Read-only view of one company's forecast, stock and supply orders in M7. "
            "For an open question such as 'is there anything I need to do?', start with list_attention, "
            "then open the full list it points to. "
            "list_order_settings_risks finds minimums, multiples, and planned lines that cover too many months. "
            "Every item in an answer has `page`, the address of that item in M7. "
            "Give that address when someone asks for a link, and keep the ?db= part. Do not build one yourself. "
            "Stock answers carry `stock_date`, the day the stock was loaded. Say so when it is old."
        ),
        host="127.0.0.1",
        port=int(os.getenv("M7_MCP_PORT", "8765")),
    )

    @mcp.tool()
    def login(email: str, password: str) -> dict:
        """Sign in as a company user. Later tools read only that user's database."""
        return login_user(email, password)

    @mcp.tool()
    def whoami() -> dict:
        """Which company this connection is allowed to read."""
        user = current_user()
        return {"email": user["email"], "database": user["database_name"]}

    @mcp.tool(name="find_items")
    def find_items_tool(query: str) -> dict:
        """Find items by number, name, or vendor. Returns at most 15 matches."""
        return find_items(query)

    @mcp.tool(name="get_item")
    def get_item_tool(item_number: str) -> dict:
        """One item: name, vendor, stock, the date that stock was loaded, class, and lead time."""
        return get_item(item_number)

    @mcp.tool(name="get_forecast")
    def get_forecast_tool(item_number: str) -> dict:
        """Monthly model, market, and manual quantity for one item, the final forecast, and what sold in the same month last year."""
        return get_forecast(item_number)

    @mcp.tool(name="get_sales_history")
    def get_sales_history_tool(item_number: str, months: int = 24) -> dict:
        """What one item sold each month, and what production used of it, for the last months."""
        return get_sales_history(item_number, months)

    @mcp.tool(name="get_stock_outlook")
    def get_stock_outlook_tool(item_number: str) -> dict:
        """One item's stock run down day by day from today, as on its chart: the day it runs out on firm orders, whether the MRP plan covers it, month-end stock, and its orders."""
        return get_stock_outlook(item_number)

    @mcp.tool(name="list_attention")
    def list_attention_tool() -> dict:
        """What needs a person today, in short: items that run out, orders to place in the next 14 days, late orders, and data problems. Each part has its own tool with the full list."""
        return list_attention()

    @mcp.tool(name="list_short_items")
    def list_short_items_tool(vendor: str = "", days: int = 0, only_not_covered: bool = False, limit: int = 30) -> dict:
        """Items that run out on firm orders, soonest first: run_out is the day on firm orders alone, run_out_with_plan the day when the MRP plan is followed (empty when the plan covers it), order_by is run_out less the lead time. only_not_covered keeps the items the plan does not save. Narrow by vendor name or to the next days."""
        return list_short_items(vendor, days, only_not_covered, limit)

    @mcp.tool(name="list_orders_to_place")
    def list_orders_to_place_tool(days: int = 14, order_type: str = "", vendor: str = "", limit: int = 30) -> dict:
        """MRP planned orders that must be placed within the given days or are already late to place, with purchase lines counted per supplier. order_type is Purchase or Production."""
        return list_orders_to_place(days, order_type, vendor, limit)

    @mcp.tool(name="list_late_orders")
    def list_late_orders_tool(limit: int = 30) -> dict:
        """Firm purchase and production orders whose delivery day has passed, oldest first."""
        return list_late_orders(limit)

    @mcp.tool(name="list_overstock")
    def list_overstock_tool(months: float = 6, limit: int = 30) -> dict:
        """Items with more stock than the given months of forecast, and stock that has no forecast, no order, and no sales or production use in a year. Value is stock times the item price."""
        return list_overstock(months, limit)

    @mcp.tool(name="list_forecast_overrides")
    def list_forecast_overrides_tool(min_change_pct: float = 30, limit: int = 30) -> dict:
        """Items where a manual forecast moves the total by at least the given percent, biggest change first."""
        return list_forecast_overrides(min_change_pct, limit)

    @mcp.tool(name="list_order_settings_risks")
    def list_order_settings_risks_tool(moq_months: float = 6, line_months: float = 24, limit: int = 30) -> dict:
        """Items whose minimum order, order multiple, or a planned line covers too many months. Demand is the forecast, otherwise the larger of average sales and average production use. value is the price of a realistic order, one minimum within a year of demand or else one month, not the price of the oversized line. likely_cause is moq, moq_times_multiple, order_multiple, no_settings, or no_demand."""
        return list_order_settings_risks(moq_months, line_months, limit)

    @mcp.tool(name="list_data_problems")
    def list_data_problems_tool(limit: int = 20) -> dict:
        """Items missing a forecast, a market quantity, a class, a lead time, a stock level, stock history, or a supplier, and planned quantities that are far too large."""
        return list_data_problems(limit)

    @mcp.tool(name="get_data_status")
    def get_data_status_tool() -> dict:
        """How fresh the data is: the day stock was loaded, the last sales month, the last forecast run, and the horizon."""
        return get_data_status()

    return mcp


def main() -> None:
    email = os.getenv("M7_MCP_EMAIL", "").strip()
    password = os.getenv("M7_MCP_PASSWORD", "")
    if email and password:
        global _pending_login
        _pending_login = (email, password)
        try:
            login_user(email, password)
        except Exception as e:  # start anyway; current_user() retries on the first call
            import sys
            print(f"M7 MCP: login at startup failed, will retry on first call: {e}", file=sys.stderr)
    server = build_server()
    if os.getenv("M7_MCP_TRANSPORT", "http").strip().lower() == "stdio":
        server.run(transport="stdio")
    else:
        server.run(transport="streamable-http")


if __name__ == "__main__":
    main()
