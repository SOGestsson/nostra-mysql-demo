"""ZIP of CSV files with everything the forecast and purchasing algorithms read."""

from __future__ import annotations

import csv
import io
import zipfile
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Iterable

from app import db

ITEM_COLUMNS = [
    "id",
    "item_number",
    "description",
    "organisation",
    "location",
    "vendor_name",
    "price",
    "stock_level",
    "stock_value",
    "qty_on_order",
    "del_time",
    "buy_freq",
    "purchasing_method",
    "min",
    "max",
    "service_level",
    "moq",
    "order_multiple",
    "safety_stock",
    "forecasting_method",
]

README = """Algorithm input export

items.csv          One row per item: parameters the purchasing algorithms use
                   (lead time del_time in days, buy_freq in days, min/max,
                   service level, MOQ, order multiple, stock, price).
                   history_end_date is the last day of sales history the
                   simulations anchor on, when the database has one.
sales_history.csv  Sales history per item and day as stored (qty may be negative
                   for returns). stock_level is the stock at the end of that day
                   when the database has it.
stock_history.csv  Stock level per item and date.
on_order.csv       Open purchase orders with expected delivery date and quantity.
forecasts.csv      Stored monthly forecasts with upper bounds (70/90/95%) and model.

All files join on item_id (= items.id).
"""


def _cell(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value.normalize(), "f") if value == value.to_integral() else str(value)
    return value


def _csv_bytes(columns: list[str], rows: Iterable[dict[str, Any]]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow([_cell(row.get(col)) for col in columns])
    return buffer.getvalue().encode("utf-8-sig")


def _in_clause(item_ids: list[int]) -> str:
    return ",".join(["%s"] * len(item_ids))


def build_algorithm_export(item_ids: list[int], database: str) -> bytes:
    ids = sorted({int(i) for i in item_ids})
    if not ids:
        raise ValueError("item_ids must not be empty")
    params = tuple(ids)
    in_ids = _in_clause(ids)
    files: dict[str, bytes] = {}

    with db.connection(database) as conn:
        item_cols = {c.name for c in db.get_columns(conn, "items")}
        selected = [c for c in ITEM_COLUMNS if c in item_cols]
        select_sql = ", ".join(f"i.{db.quote_ident(c)}" for c in selected)
        join_sql = ""
        if db._table_exists(conn, "bc_app_dev_items"):
            select_sql += ", b.org_latest_date AS history_end_date"
            join_sql = "LEFT JOIN bc_app_dev_items b ON b.item_id = i.id"
            selected.append("history_end_date")
        items = db._get_rows(
            conn,
            f"SELECT {select_sql} FROM items i {join_sql} WHERE i.id IN ({in_ids}) ORDER BY i.id",
            params,
        )
        files["items.csv"] = _csv_bytes(selected, items)
        number_by_id = {row["id"]: row.get("item_number") for row in items}

        hist_cols = {c.name for c in db.get_columns(conn, "item_histories")}
        hist_select = ["item_id", "consumption_date", "qty"]
        if "stock_level" in hist_cols:
            hist_select.append("stock_level")
        where = db.append_sql_filter(
            f"WHERE `item_id` IN ({in_ids})",
            db._sql_filter_for_table(database, "item_histories"),
        )
        history = db._get_rows(
            conn,
            f"SELECT {', '.join(db.quote_ident(c) for c in hist_select)} FROM `item_histories` "
            f"{where} ORDER BY `item_id`, `consumption_date`",
            params,
        )
        for row in history:
            row["item_number"] = number_by_id.get(row["item_id"])
        hist_out = ["item_id", "item_number", "consumption_date", "qty"] + hist_select[3:]
        files["sales_history.csv"] = _csv_bytes(hist_out, history)

        optional_tables = [
            ("stock_history.csv", "stock_history", ["item_id", "stock_date", "stock_qty"], "stock_date"),
            ("on_order.csv", "on_order", ["item_id", "warehouse_name", "est_deliv_qty", "est_deliv_date"], "est_deliv_date"),
            (
                "forecasts.csv",
                db.FORECAST_RESULT_TABLE,
                ["item_id", "forecast_date", "forecast", "upper_70", "upper_90", "upper_95", "model_used", "freq", "run_at"],
                "forecast_date",
            ),
        ]
        for filename, table, wanted, order_col in optional_tables:
            if not db._table_exists(conn, table):
                continue
            cols = {c.name for c in db.get_columns(conn, table)}
            present = [c for c in wanted if c in cols]
            if "item_id" not in present:
                continue
            rows = db._get_rows(
                conn,
                f"SELECT {', '.join(db.quote_ident(c) for c in present)} FROM {db.quote_ident(table)} "
                f"WHERE `item_id` IN ({in_ids}) ORDER BY `item_id`, {db.quote_ident(order_col)}",
                params,
            )
            for row in rows:
                row["item_number"] = number_by_id.get(row["item_id"])
            files[filename] = _csv_bytes(["item_id", "item_number"] + present[1:], rows)

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("README.txt", README)
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()
