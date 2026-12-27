"""Read-only purchasing tools. The database comes from the login, never from the model."""

from __future__ import annotations

import os
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import httpx

from app import db
from app import forecast as forecast_module
from app.sql_filter import append_sql_filter

METHOD_MODELS = {
    "seasonal": "ets_seasonal",
    "trend": "ets_trend",
    "flat_line": "ets_flat",
}

ITEM_FIELDS = (
    "id",
    "item_number",
    "description",
    "stock_level",
    "purchase_suggestion",
    "purch_sugg_creation_date",
    "buy_freq",
    "del_time",
    "service_level",
    "vendor_name",
    "forecasting_method",
    "purchasing_method",
    "price",
    "unit_cost",
)

TOOL_SPECS = [
    {
        "name": "find_items",
        "description": "Finna vörur eftir P/N, lýsingu eða birgi í gagnagrunni innskráningarinnar.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Leitartexti"},
                "limit": {"type": "integer", "description": "Hámarksfjöldi, sjálfgefið 15"},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_item",
        "description": "Lesa lager, tillögu, kauptíðni, lead time og spálíkan fyrir eitt P/N.",
        "parameters": {
            "type": "object",
            "properties": {"item_number": {"type": "string"}},
            "required": ["item_number"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_sales_history",
        "description": "Mánaðarleg sala fyrir eitt P/N.",
        "parameters": {
            "type": "object",
            "properties": {
                "item_number": {"type": "string"},
                "months": {"type": "integer", "description": "Fjöldi mánaða, sjálfgefið 24"},
            },
            "required": ["item_number"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_suggestion_history",
        "description": "Fyrri innkaupatillögur fyrir eitt P/N, eins og þær birtust á pöntunarlínum.",
        "parameters": {
            "type": "object",
            "properties": {"item_number": {"type": "string"}},
            "required": ["item_number"],
            "additionalProperties": False,
        },
    },
    {
        "name": "check_forecast_shape",
        "description": "Keyra mánaðarspá og segja hvort hún er flat line. Flat line á að fara í Monte Carlo, annars Classical inv sim.",
        "parameters": {
            "type": "object",
            "properties": {"item_number": {"type": "string"}},
            "required": ["item_number"],
            "additionalProperties": False,
        },
    },
    {
        "name": "run_monte_carlo",
        "description": "Keyra Monte Carlo hermun fyrir eitt P/N og skila tillögu og stuttri samantekt. Vistar ekki.",
        "parameters": {
            "type": "object",
            "properties": {"item_number": {"type": "string"}},
            "required": ["item_number"],
            "additionalProperties": False,
        },
    },
    {
        "name": "run_classical",
        "description": "Keyra Classical inv sim fyrir eitt P/N og skila stuttri samantekt. Vistar ekki.",
        "parameters": {
            "type": "object",
            "properties": {"item_number": {"type": "string"}},
            "required": ["item_number"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_purchase_suggestions",
        "description": "Lista vörur með opna innkaupatillögu í gagnagrunni innskráningarinnar.",
        "parameters": {
            "type": "object",
            "properties": {"limit": {"type": "integer"}},
            "required": [],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_zero_stock",
        "description": "Lista vörur með birgðir = 0 í gagnagrunni innskráningarinnar.",
        "parameters": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "description": "Hámarksfjöldi, sjálfgefið 20"}},
            "required": [],
            "additionalProperties": False,
        },
    },
]

TOOL_NAMES = {spec["name"] for spec in TOOL_SPECS}


def openai_tools() -> list[dict[str, Any]]:
    return [
        {"type": "function", "function": spec}
        for spec in TOOL_SPECS
    ]


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    return value


def _limit(value: Any, default: int, cap: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    return max(1, min(number, cap))


def is_flat_forecast(values: list[Any]) -> bool:
    nums = []
    for value in values or []:
        try:
            nums.append(float(value))
        except (TypeError, ValueError):
            continue
    if not nums:
        return False
    first = nums[0]
    scale = max(1.0, max(abs(value) for value in nums))
    tolerance = max(1e-8, scale * 1e-6)
    return all(abs(value - first) <= tolerance for value in nums)


def _model_for_item(item: dict[str, Any]) -> str:
    method = str(item.get("forecasting_method") or "").strip().lower()
    return METHOD_MODELS.get(method, "auto_ets")


def _item_columns(conn) -> set[str]:
    return {column.name for column in db.get_columns(conn, "items")}


def _public_item(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if not row:
        return None
    return {key: _jsonable(row.get(key)) for key in ITEM_FIELDS if key in row}


def _require_item(database: str, item_number: str) -> dict[str, Any]:
    item = db.get_item_by_item_number(item_number=item_number, database=database)
    if not item:
        raise ValueError(f"Vara fannst ekki: {item_number}")
    return item


def find_items(database: str, query: str, limit: int = 15) -> dict[str, Any]:
    text = str(query or "").strip()
    if not text:
        raise ValueError("query vantar")
    cap = _limit(limit, 15, 30)
    like = f"%{text}%"
    with db.connection(database) as conn:
        columns = _item_columns(conn)
        selected = [name for name in ITEM_FIELDS if name in columns]
        if "item_number" not in selected:
            raise ValueError("items vantar item_number")
        clauses = ["`item_number` LIKE %s"]
        params: list[Any] = [like]
        if "description" in columns:
            clauses.append("`description` LIKE %s")
            params.append(like)
        if "vendor_name" in columns:
            clauses.append("`vendor_name` LIKE %s")
            params.append(like)
        where = append_sql_filter("WHERE (" + " OR ".join(clauses) + ")", db._sql_filter_for_table(database, "items"))
        rows = db._get_rows(
            conn,
            f"SELECT {', '.join('`' + name + '`' for name in selected)} FROM items {where} ORDER BY item_number LIMIT %s",
            tuple([*params, cap]),
        )
    return {"database": database, "count": len(rows), "items": [_public_item(row) for row in rows]}


def get_item(database: str, item_number: str) -> dict[str, Any]:
    return {"database": database, "item": _public_item(_require_item(database, item_number))}


def get_sales_history(database: str, item_number: str, months: int = 24) -> dict[str, Any]:
    item = _require_item(database, item_number)
    cap = _limit(months, 24, 60)
    with db.connection(database) as conn:
        history = db._fetch_item_history_sales(conn, database, int(item["id"]), str(item.get("item_number") or ""))
    monthly: dict[str, float] = {}
    for row in history:
        day = str(row.get("consumption_date") or "")[:7]
        if len(day) != 7:
            continue
        monthly[day] = monthly.get(day, 0.0) + float(row.get("actual_sale") or 0)
    keys = sorted(monthly)[-cap:]
    return {
        "database": database,
        "item_number": item.get("item_number"),
        "months": [{"month": key, "qty": monthly[key]} for key in keys],
    }


def get_suggestion_history(database: str, item_number: str) -> dict[str, Any]:
    item = _require_item(database, item_number)
    with db.connection(database) as conn:
        tables = set(db.list_tables(database))
        if "order_lines" not in tables:
            return {"database": database, "item_number": item.get("item_number"), "count": 0, "lines": []}
        line_columns = {column.name for column in db.get_columns(conn, "order_lines")}
        order_columns = {column.name for column in db.get_columns(conn, "orders")} if "orders" in tables else set()
        selected = ["ol.order_id"]
        for name in ("qty_suggested", "qty_override", "progress", "deleted"):
            if name in line_columns:
                selected.append(f"ol.{name}")
        order_join = ""
        if "id" in order_columns:
            order_join = "LEFT JOIN orders o ON o.id = ol.order_id"
            if "order_date" in order_columns:
                selected.append("o.order_date")
            if "order_status" in order_columns:
                selected.append("o.order_status")
        rows = db._get_rows(
            conn,
            f"""
            SELECT {", ".join(selected)}
            FROM order_lines ol
            {order_join}
            WHERE ol.item_id = %s
            ORDER BY ol.id
            """,
            (int(item["id"]),),
        )
    lines = [_jsonable(row) for row in rows]
    return {
        "database": database,
        "item_number": item.get("item_number"),
        "current_suggestion": _jsonable(item.get("purchase_suggestion")),
        "current_suggestion_date": _jsonable(item.get("purch_sugg_creation_date")),
        "count": len(lines),
        "lines": lines,
    }


def check_forecast_shape(database: str, item_number: str) -> dict[str, Any]:
    item = _require_item(database, item_number)
    model = _model_for_item(item)
    payload = db.get_forecast_input_data(
        item_id=int(item["id"]),
        forecast_periods=30,
        mode="local",
        local_model=model,
        season_length=12,
        freq="M",
        database=database,
    )
    envelope = forecast_module.generate(payload)
    forecast = (envelope.get("forecasts") or [{}])[0]
    if forecast.get("error"):
        raise ValueError(str(forecast["error"]))
    values = forecast.get("forecast") or []
    flat = is_flat_forecast(values)
    return {
        "database": database,
        "item_number": item.get("item_number"),
        "model": forecast.get("model_used") or model,
        "flat_line": flat,
        "recommended_method": "monte_carlo" if flat else "classical",
        "forecast": [
            {"month": str(day)[:7], "qty": _jsonable(value)}
            for day, value in zip(forecast.get("forecast_dates") or [], values)
        ],
    }


def _pipeline_base() -> str:
    return (os.getenv("PIPELINE_API_URL") or "http://host.docker.internal:8002").rstrip("/")


def _pipeline_get(path: str, params: dict[str, Any], authorization: str) -> dict[str, Any]:
    headers = {"Authorization": authorization} if authorization else {}
    try:
        response = httpx.get(
            f"{_pipeline_base()}{path}",
            params=params,
            headers=headers,
            timeout=180.0,
        )
    except httpx.HTTPError as exc:
        raise RuntimeError(f"pipeline unreachable: {exc}") from exc
    if response.status_code >= 400:
        raise RuntimeError(f"pipeline {response.status_code}: {response.text[:400]}")
    return response.json()


def _sim_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return {"days": 0}
    ordered = sorted(rows, key=lambda row: str(row.get("sim_date") or row.get("day") or ""))
    inventory = [float(row.get("inv") or 0) for row in ordered]
    first = ordered[0]
    return {
        "days": len(ordered),
        "first_day": str(first.get("sim_date") or first.get("day") or "")[:10],
        "purchase_suggestion": _jsonable(first.get("purchase_qty")),
        "stockout_days": sum(1 for value in inventory if value <= 0),
        "avg_inventory": round(sum(inventory) / len(inventory), 2),
        "orders": sum(1 for row in ordered if float(row.get("purchase_qty") or 0) > 0),
        "purchased": round(sum(float(row.get("purchase_qty") or 0) for row in ordered), 2),
    }


def run_monte_carlo(database: str, item_number: str, authorization: str) -> dict[str, Any]:
    item = _require_item(database, item_number)
    service_level = float(item.get("service_level") or 0.95)
    if service_level > 1:
        service_level = service_level / 100
    result = _pipeline_get(
        f"/simulation/sim-prep/{int(item['id'])}",
        {
            "db": database,
            "number_of_days": 180,
            "number_of_simulations": 200,
            "service_level": min(max(service_level, 0.01), 0.99),
        },
        authorization,
    )
    summary = _sim_summary(result.get("sim_result") or [])
    summary.update({
        "database": database,
        "item_number": item.get("item_number"),
        "method": "monte_carlo",
        "saved": False,
    })
    return summary


def run_classical(database: str, item_number: str, authorization: str) -> dict[str, Any]:
    item = _require_item(database, item_number)
    lead = int(float(item.get("del_time") or 30))
    freq = int(float(item.get("buy_freq") or 30))
    service_level = float(item.get("service_level") or 0.95)
    if service_level > 1:
        service_level = service_level / 100
    result = _pipeline_get(
        f"/simulation/classical/{int(item['id'])}",
        {
            "db": database,
            "order_freq": max(freq, 1),
            "lead_time": max(lead, 0),
            "service_level": min(max(service_level, 0.01), 0.99),
            "forecast_periods": 12,
            "local_model": _model_for_item(item),
            "history_days": 900,
        },
        authorization,
    )
    summary = _sim_summary(result.get("simulation") or [])
    summary.update({
        "database": database,
        "item_number": item.get("item_number"),
        "method": "classical",
        "starting_stock": _jsonable(result.get("starting_stock")),
        "model": (result.get("forecast") or {}).get("model_used"),
        "saved": False,
    })
    return summary


def list_zero_stock(database: str, limit: int = 20) -> dict[str, Any]:
    cap = _limit(limit, 20, 50)
    with db.connection(database) as conn:
        columns = _item_columns(conn)
        if "stock_level" not in columns:
            return {"database": database, "count": 0, "total": 0, "items": []}
        selected = [name for name in ITEM_FIELDS if name in columns]
        where = append_sql_filter(
            "WHERE COALESCE(`stock_level`, 0) = 0",
            db._sql_filter_for_table(database, "items"),
        )
        total_rows = db._get_rows(
            conn,
            f"SELECT COUNT(*) AS total FROM items {where}",
            (),
        )
        total = int((total_rows[0] or {}).get("total") or 0) if total_rows else 0
        rows = db._get_rows(
            conn,
            f"SELECT {', '.join('`' + name + '`' for name in selected)} FROM items {where} ORDER BY item_number LIMIT %s",
            (cap,),
        )
    return {
        "database": database,
        "count": len(rows),
        "total": total,
        "items": [_public_item(row) for row in rows],
    }


def list_purchase_suggestions(database: str, limit: int = 20) -> dict[str, Any]:
    cap = _limit(limit, 20, 50)
    with db.connection(database) as conn:
        columns = _item_columns(conn)
        if "purchase_suggestion" not in columns:
            return {"database": database, "count": 0, "items": []}
        selected = [name for name in ITEM_FIELDS if name in columns]
        where = append_sql_filter(
            "WHERE COALESCE(`purchase_suggestion`, 0) > 0",
            db._sql_filter_for_table(database, "items"),
        )
        rows = db._get_rows(
            conn,
            f"SELECT {', '.join('`' + name + '`' for name in selected)} FROM items {where} ORDER BY purchase_suggestion DESC LIMIT %s",
            (cap,),
        )
    return {"database": database, "count": len(rows), "items": [_public_item(row) for row in rows]}


def call_tool(database: str, name: str, arguments: dict[str, Any] | None, authorization: str = "") -> dict[str, Any]:
    if not database:
        raise ValueError("database vantar")
    args = dict(arguments or {})
    args.pop("db", None)
    args.pop("database", None)
    if name == "find_items":
        return find_items(database, str(args.get("query") or ""), args.get("limit", 15))
    if name == "get_item":
        return get_item(database, str(args.get("item_number") or ""))
    if name == "get_sales_history":
        return get_sales_history(database, str(args.get("item_number") or ""), args.get("months", 24))
    if name == "get_suggestion_history":
        return get_suggestion_history(database, str(args.get("item_number") or ""))
    if name == "check_forecast_shape":
        return check_forecast_shape(database, str(args.get("item_number") or ""))
    if name == "run_monte_carlo":
        return run_monte_carlo(database, str(args.get("item_number") or ""), authorization)
    if name == "run_classical":
        return run_classical(database, str(args.get("item_number") or ""), authorization)
    if name == "list_purchase_suggestions":
        return list_purchase_suggestions(database, args.get("limit", 20))
    if name == "list_zero_stock":
        return list_zero_stock(database, args.get("limit", 20))
    raise ValueError(f"Óþekkt MCP tool: {name}")
