"""BC import against a real MySQL: what gets written, replaced and rolled back.

Skipped unless BC_IMPORT_TEST_MYSQL points at a scratch server, e.g.

    docker run -d --name bcimp-mysql -e MYSQL_ROOT_PASSWORD=bcimp-test -p 127.0.0.1:33907:3306 mysql:8.0
    BC_IMPORT_TEST_MYSQL=127.0.0.1:33907:root:bcimp-test pytest tests/test_bc_import_mysql.py

The test creates its own database and drops it afterwards.
"""

import json
import os
import uuid
from datetime import date
from decimal import Decimal
from pathlib import Path

import mysql.connector
import pytest

from app import bc_import

DSN = os.getenv("BC_IMPORT_TEST_MYSQL", "")
pytestmark = pytest.mark.skipif(not DSN, reason="BC_IMPORT_TEST_MYSQL is not set")

SCHEMA = Path(__file__).parent / "sql" / "bc_import_schema.sql"

ITEM = {
    "id": "RK-11442",
    "item_number": "11442",
    "description": "Rjómakúlur",
    "location_name": "Reykjavík",
    "stock_level": 0,
    "del_time": 30,
    "buy_freq": 30.0,
    "service_level": 0.95,
}
HISTORY = {
    "sim_input_his": [
        {"item_id": "RK-11442", "actual_sale": float(month * 10), "day": f"2022-{month:02d}-01"}
        for month in range(1, 13)
    ],
    "forecast_periods": 36,
}


def _file(name, payload):
    return {"name": name, "content": payload if isinstance(payload, str) else json.dumps(payload)}


@pytest.fixture
def conn():
    host, port, user, password = DSN.split(":", 3)
    database = f"bc_import_test_{uuid.uuid4().hex[:8]}"
    server = mysql.connector.connect(host=host, port=int(port), user=user, password=password)
    with server.cursor() as cursor:
        cursor.execute(f"CREATE DATABASE `{database}`")
    connection = mysql.connector.connect(
        host=host, port=int(port), user=user, password=password, database=database, autocommit=False
    )
    with connection.cursor() as cursor:
        for statement in SCHEMA.read_text().split(";\n"):
            if "CREATE TABLE" in statement:
                cursor.execute(statement)
        # An item that was there before the import, the way the 100 demo items are.
        cursor.execute(
            "INSERT INTO items (id, organisation, item_number, description, del_time, buy_freq, stock_level, "
            "price, service_level, forecasting_method) "
            "VALUES (900, 'Home Depot', '5', 'Bolt', 30, 365, 544, 833, 0.96, 'flat_line')"
        )
        cursor.executemany(
            "INSERT INTO item_histories (item_id, consumption_date, qty) VALUES (900, %s, %s)",
            [(date(2026, 2, day), day) for day in range(1, 6)],
        )
        cursor.execute("INSERT INTO on_order (item_id, item_number, est_deliv_qty, est_deliv_date) "
                       "VALUES (900, '5', 7, '2026-03-01')")
        cursor.execute("INSERT INTO stock_history (item_id, stock_date, stock_qty) VALUES (900, '2026-02-01', 500)")
        cursor.execute(
            "INSERT INTO bc_app_dev_items (item_id, organisation, pick_rank, ref_year, pick_rule, org_latest_date) "
            "VALUES (900, 'ferro', 3, 2025, 'ferro_random_y2023_2025', '2026-02-05')"
        )
    connection.commit()
    try:
        yield connection
    finally:
        connection.close()
        with server.cursor() as cursor:
            cursor.execute(f"DROP DATABASE `{database}`")
        server.close()


def _rows(conn, sql, params=()):
    # Commit first: anything the import left pending on the connection becomes visible here.
    conn.commit()
    with conn.cursor(dictionary=True) as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def _counts(conn):
    return {
        table: _rows(conn, f"SELECT COUNT(*) AS n FROM {table}")[0]["n"]
        for table in ("items", "item_histories", "on_order", "stock_history", "bc_app_dev_items")
    }


def test_dry_run_writes_nothing(conn):
    before = _counts(conn)
    result = bc_import.run_import(conn, [_file("item.json", ITEM), _file("h.json", HISTORY)], dry_run=True)
    assert result["ok"] and not result["written"]
    assert _counts(conn) == before


def test_new_item_is_created_with_history_and_listed_in_bc_app(conn):
    result = bc_import.run_import(conn, [_file("item.json", ITEM), _file("h.json", HISTORY)], dry_run=False)
    assert result["ok"] and result["written"], result["errors"]
    new_id = result["items"][0]["item_id"]
    assert new_id and new_id != 900

    [item] = _rows(conn, "SELECT * FROM items WHERE id = %s", (new_id,))
    assert item["item_number"] == "11442"
    assert item["description"] == "Rjómakúlur"
    assert item["organisation"] is None
    assert item["location_name"] == "Reykjavík"
    assert (item["del_time"], item["buy_freq"], item["service_level"]) == (30, 30.0, 0.95)
    assert item["stock_level"] == Decimal("0.00")

    history = _rows(conn, "SELECT consumption_date, qty FROM item_histories WHERE item_id = %s "
                          "ORDER BY consumption_date", (new_id,))
    assert len(history) == 12
    assert (history[0]["consumption_date"], history[0]["qty"]) == (date(2022, 1, 1), 10)
    assert (history[-1]["consumption_date"], history[-1]["qty"]) == (date(2022, 12, 1), 120)

    [listed] = _rows(conn, "SELECT * FROM bc_app_dev_items WHERE item_id = %s", (new_id,))
    assert listed["org_latest_date"] == date(2022, 12, 31)
    assert listed["pick_rule"] == "import"

    # The item that was there is untouched.
    assert _rows(conn, "SELECT COUNT(*) AS n FROM item_histories WHERE item_id = 900")[0]["n"] == 5
    assert _rows(conn, "SELECT org_latest_date FROM bc_app_dev_items WHERE item_id = 900")[0][
        "org_latest_date"] == date(2026, 2, 5)


def test_importing_the_same_files_again_updates_instead_of_duplicating(conn):
    files = [_file("item.json", ITEM), _file("h.json", HISTORY)]
    first = bc_import.run_import(conn, files, dry_run=False)
    second = bc_import.run_import(conn, files, dry_run=False)
    assert second["ok"], second["errors"]
    assert second["items"][0]["action"] == "update"
    assert second["items"][0]["item_id"] == first["items"][0]["item_id"]
    assert second["items"][0]["history_replaces"] == 12
    counts = _counts(conn)
    assert counts["items"] == 2
    assert counts["item_histories"] == 5 + 12
    assert counts["bc_app_dev_items"] == 2


def test_existing_item_update_changes_only_given_fields_and_replaces_its_data(conn):
    item = {"item_number": "5", "organisation": "home depot", "stock_level": 12, "del_time": 14}
    history = [
        {"item_number": "5", "day": "2026-03-01", "actual_sale": 4},
        {"item_number": "5", "day": "2026-03-02", "actual_sale": 2.5},
        {"item_number": "5", "day": "2026-03-02", "actual_sale": 1},
    ]
    on_order = [{"item_number": "5", "est_deliv_date": "2026-04-01", "est_deliv_qty": 20, "warehouse_name": "RVK"}]
    stock = [
        {"item_number": "5", "stock_date": "2026-03-01", "stock_qty": 100},
        {"item_number": "5", "stock_date": "2026-03-02", "stock_qty": 96.5},
    ]
    result = bc_import.run_import(
        conn,
        [_file("items.json", [item]), _file("h.json", history), _file("o.json", on_order), _file("s.json", stock)],
        dry_run=False,
    )
    assert result["ok"] and result["written"], result["errors"]
    [summary] = result["items"]
    assert (summary["action"], summary["item_id"]) == ("update", 900)
    assert (summary["history_replaces"], summary["on_order_replaces"], summary["stock_history_replaces"]) == (5, 1, 1)

    [row] = _rows(conn, "SELECT * FROM items WHERE id = 900")
    assert (row["stock_level"], row["del_time"]) == (Decimal("12.00"), 14)
    # Not in the file, so left alone; the stored spelling of the organisation stays.
    assert (row["organisation"], row["description"], row["buy_freq"], row["price"]) == ("Home Depot", "Bolt", 365, 833)
    assert row["forecasting_method"] == "flat_line"

    history_rows = _rows(conn, "SELECT consumption_date, qty FROM item_histories WHERE item_id = 900 "
                               "ORDER BY consumption_date")
    assert [(r["consumption_date"], r["qty"]) for r in history_rows] == [
        (date(2026, 3, 1), 4), (date(2026, 3, 2), 4),  # 2.5 + 1 = 3.5, stored as 4
    ]
    orders = _rows(conn, "SELECT item_number, warehouse_name, est_deliv_qty, est_deliv_date FROM on_order "
                         "WHERE item_id = 900")
    assert orders == [{"item_number": "5", "warehouse_name": "RVK", "est_deliv_qty": 20.0,
                       "est_deliv_date": date(2026, 4, 1)}]
    stock_rows = _rows(conn, "SELECT stock_date, stock_qty FROM stock_history WHERE item_id = 900 ORDER BY stock_date")
    assert [(r["stock_date"], r["stock_qty"]) for r in stock_rows] == [
        (date(2026, 3, 1), Decimal("100.0000")), (date(2026, 3, 2), Decimal("96.5000")),
    ]
    [listed] = _rows(conn, "SELECT * FROM bc_app_dev_items WHERE item_id = 900")
    assert listed["org_latest_date"] == date(2026, 3, 2)
    assert (listed["organisation"], listed["pick_rank"], listed["pick_rule"]) == (
        "ferro", 3, "ferro_random_y2023_2025")


def test_item_fields_only_keeps_history_and_anchor(conn):
    result = bc_import.run_import(
        conn, [_file("items.csv", "item_number,organisation,price\n5,Home Depot,900\n")], dry_run=False
    )
    assert result["ok"] and result["written"], result["errors"]
    assert _rows(conn, "SELECT price FROM items WHERE id = 900")[0]["price"] == 900
    assert _rows(conn, "SELECT COUNT(*) AS n FROM item_histories WHERE item_id = 900")[0]["n"] == 5
    assert _rows(conn, "SELECT org_latest_date FROM bc_app_dev_items WHERE item_id = 900")[0][
        "org_latest_date"] == date(2026, 2, 5)


def test_nothing_is_written_when_any_row_is_invalid(conn):
    before = _counts(conn)
    bad_history = {"sim_input_his": HISTORY["sim_input_his"] + [{"item_id": "RK-11442", "day": "x", "actual_sale": 1}]}
    result = bc_import.run_import(conn, [_file("item.json", ITEM), _file("h.json", bad_history)], dry_run=False)
    assert not result["ok"] and not result["written"]
    assert _counts(conn) == before


def test_failure_halfway_rolls_everything_back(conn, monkeypatch):
    before = _counts(conn)
    second_item = {**ITEM, "id": "B", "item_number": "B-1"}
    history_b = [{"item_id": "B", "day": "2024-01-01", "actual_sale": 1}]
    calls = {"n": 0}
    real = bc_import._insert_many

    def failing(cursor, sql, rows):
        calls["n"] += 1
        if calls["n"] == 2:
            raise mysql.connector.Error(msg="boom")
        return real(cursor, sql, rows)

    monkeypatch.setattr(bc_import, "_insert_many", failing)
    with pytest.raises(mysql.connector.Error):
        bc_import.run_import(
            conn,
            [_file("items.json", [ITEM, second_item]), _file("h.json", HISTORY), _file("hb.json", history_b)],
            dry_run=False,
        )
    assert _counts(conn) == before
    assert _rows(conn, "SELECT COUNT(*) AS n FROM items WHERE item_number IN ('11442', 'B-1')")[0]["n"] == 0


def test_spec_lists_organisations(conn):
    spec = bc_import.import_spec(conn)
    assert spec["organisations"] == ["Home Depot"]
    assert [kind["kind"] for kind in spec["kinds"]] == ["items", "sales_history", "on_order", "stock_history"]
