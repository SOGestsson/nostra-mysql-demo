"""Parsing and planning of BC import files. No database: the lookups are stubbed."""

import json
from datetime import date

import pytest

from app import bc_import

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


def _history(item_id="RK-11442", months=3, qty=10.0):
    return {
        "sim_input_his": [
            {"item_id": item_id, "actual_sale": qty, "day": f"2022-{month:02d}-01"}
            for month in range(1, months + 1)
        ],
        "forecast_periods": 36,
        "mode": "local",
    }


def _file(name, payload):
    content = payload if isinstance(payload, str) else json.dumps(payload)
    return {"name": name, "content": content}


@pytest.fixture
def existing(monkeypatch):
    """Database with one Home Depot item, number 5, id 900."""
    rows = [{"id": 900, "organisation": "Home Depot", "item_number": "5", "description": "Bolt"}]

    def load(_conn):
        index = {}
        for row in rows:
            key = bc_import._match_key(row["organisation"] or "", row["item_number"])
            index.setdefault(key, []).append(row)
        return index

    monkeypatch.setattr(bc_import, "_load_db_items", load)
    monkeypatch.setattr(bc_import.db, "_table_exists", lambda _conn, _table: True)
    monkeypatch.setattr(bc_import, "_counts_by_item", lambda _conn, table, ids: {900: 176} if ids else {})
    return rows


def _preview(files, organisation=""):
    return bc_import.run_import(None, files, organisation=organisation, dry_run=True)


def _messages(result, key="errors"):
    return [issue["message"] for issue in result[key]]


def test_example_item_and_history_create_a_new_item(existing):
    result = _preview([_file("item.json", ITEM), _file("forecast_input.json", _history(months=36 // 12 * 4))])
    assert result["ok"], result["errors"]
    assert result["written"] is False
    assert result["totals"]["create"] == 1
    [item] = result["items"]
    assert item["action"] == "create"
    assert item["item_number"] == "11442"
    assert item["history_rows"] == 12
    assert item["history_from"] == "2022-01-01"
    assert item["history_to"] == "2022-12-01"


def test_monthly_history_ends_on_last_day_of_last_month(existing):
    result = _preview([_file("item.json", ITEM), _file("h.json", _history(months=2))])
    [item] = result["items"]
    assert item["monthly_history"] is True
    assert item["history_end_date"] == "2022-02-28"


def test_daily_history_ends_on_last_sales_day(existing):
    rows = [
        {"item_id": "RK-11442", "day": "2024-03-04", "actual_sale": 3},
        {"item_id": "RK-11442", "day": "2024-03-07", "actual_sale": 1},
    ]
    result = _preview([_file("item.json", ITEM), _file("h.json", rows)])
    [item] = result["items"]
    assert item["monthly_history"] is False
    assert item["history_end_date"] == "2024-03-07"


def test_numeric_item_id_links_history_to_item(existing):
    item = {**ITEM, "id": 127892}
    result = _preview([_file("item.json", item), _file("h.json", _history(item_id=127892))])
    assert result["ok"], result["errors"]
    assert result["items"][0]["history_rows"] == 3


def test_file_ids_are_not_matched_against_database_ids(existing):
    # 900 is the database id of an unrelated item; a history file that says item_id 900
    # must not land on it.
    result = _preview([_file("h.json", _history(item_id=900))])
    assert not result["ok"]
    assert "Vara 900 er hvorki" in _messages(result)[0]


def test_unknown_item_is_reported_once_not_per_row(existing):
    result = _preview([_file("h.json", _history(item_id=127892, months=12))])
    assert result["error_count"] == 1
    [issue] = result["errors"]
    assert (issue["file"], issue["row"]) == ("h.json", 1)
    assert "(12 línur.)" in issue["message"]


def test_new_item_needs_lead_time_and_buy_frequency(existing):
    item = {key: value for key, value in ITEM.items() if key not in ("del_time", "buy_freq")}
    result = _preview([_file("item.json", item)])
    messages = " ".join(_messages(result))
    assert "del_time vantar" in messages
    assert "buy_freq vantar" in messages


def test_calculated_usage_fields_are_accepted(existing):
    item = {
        "item_number": "5",
        "organisation": "Home Depot",
        "forecasting_method": "trend",
        "last_year_usage": 26679,
        "num_move_last_year": 92,
        "num_move_last_two_years": 181,
        "num_move_last_three_years": 237,
    }
    result = _preview([_file("item.json", item)])
    assert result["ok"], result["errors"]
    assert "last_year_usage" in result["items"][0]["updated_fields"]
    assert "num_move_last_two_years" in result["items"][0]["updated_fields"]


def test_existing_item_is_updated_and_history_replaced(existing):
    item = {"item_number": "5", "organisation": "Home Depot", "stock_level": 12}
    history = [{"item_number": "5", "day": "2026-01-01", "actual_sale": 4}]
    result = _preview([_file("items.json", [item]), _file("h.json", history)])
    assert result["ok"], result["errors"]
    [summary] = result["items"]
    assert summary["action"] == "update"
    assert summary["item_id"] == 900
    assert summary["updated_fields"] == ["stock_level"]
    assert summary["history_replaces"] == 176


def test_page_organisation_applies_to_rows_without_one(existing):
    history = [{"item_number": "5", "day": "2026-01-01", "actual_sale": 4}]
    result = _preview([_file("h.json", history)], organisation="Home Depot")
    assert result["ok"], result["errors"]
    assert result["items"][0]["action"] == "data_only"


def test_same_number_under_another_organisation_is_not_overwritten(existing):
    item = {**ITEM, "item_number": "5", "id": "5"}
    result = _preview([_file("item.json", item)])
    assert result["ok"], result["errors"]
    assert result["items"][0]["action"] == "create"
    assert any("þegar til undir Home Depot" in message for message in _messages(result, "warnings"))


def test_history_for_item_under_another_organisation_is_refused_with_hint(existing):
    history = [{"item_number": "5", "day": "2026-01-01", "actual_sale": 4}]
    result = _preview([_file("h.json", history)])
    assert not result["ok"]
    assert "til undir Home Depot" in _messages(result)[0]


def test_duplicate_item_in_upload_is_an_error(existing):
    result = _preview([_file("a.json", ITEM), _file("b.json", {**ITEM, "id": 127892})])
    assert any("oftar en einu sinni" in message for message in _messages(result))


def test_duplicate_days_are_summed_and_reported(existing):
    rows = [
        {"item_id": "RK-11442", "day": "2024-03-04", "actual_sale": 3},
        {"item_id": "RK-11442", "day": "2024-03-04", "actual_sale": 2},
    ]
    result = _preview([_file("item.json", ITEM), _file("h.json", rows)])
    assert result["ok"]
    assert result["items"][0]["history_rows"] == 1
    assert any("lagt saman" in message for message in _messages(result, "warnings"))


def test_fractional_sales_are_reported(existing):
    rows = [{"item_id": "RK-11442", "day": "2024-03-04", "actual_sale": 2.5}]
    result = _preview([_file("item.json", ITEM), _file("h.json", rows)])
    assert any("aukastöfum" in message for message in _messages(result, "warnings"))


def test_bad_values_are_reported_with_file_and_row(existing):
    rows = [
        {"item_id": "RK-11442", "day": "2024-03-04", "actual_sale": 3},
        {"item_id": "RK-11442", "day": "04/03/2024", "actual_sale": 3},
        {"item_id": "RK-11442", "day": "2024-03-06", "actual_sale": "abc"},
        {"item_id": "RK-11442", "actual_sale": 1, "day": None},
    ]
    result = _preview([_file("item.json", ITEM), _file("h.json", rows)])
    assert not result["ok"]
    assert [(issue["file"], issue["row"]) for issue in result["errors"]] == [
        ("h.json", 2), ("h.json", 3), ("h.json", 4),
    ]
    assert "day vantar" in result["errors"][2]["message"]


def test_service_level_must_be_a_fraction(existing):
    result = _preview([_file("item.json", {**ITEM, "service_level": 95})])
    assert any("service_level" in message for message in _messages(result))


def test_csv_with_semicolons_and_decimal_commas(existing):
    items = "item_number;description;del_time;buy_freq;price;stock_level\n11442;Rjómakúlur;30;30;1.234,5;12,5\n"
    sales = "item_number;consumption_date;qty\n11442;01.02.2024;7\n11442;2.2.2024;3\n"
    result = _preview([_file("items.csv", items), _file("sales_history.csv", sales)])
    assert result["ok"], result["errors"]
    [item] = result["items"]
    assert item["history_from"] == "2024-02-01"
    assert item["history_to"] == "2024-02-02"
    assert [section["kind"] for file in result["files"] for section in file["sections"]] == [
        "items", "sales_history",
    ]


def test_csv_row_numbers_count_the_header(existing):
    sales = "item_number,day,actual_sale\n11442,2024-02-01,7\n11442,bad,3\n"
    result = _preview([_file("items.json", ITEM), _file("sales.csv", sales)])
    assert [(issue["file"], issue["row"]) for issue in result["errors"]] == [("sales.csv", 3)]


def test_on_order_and_stock_history_files(existing):
    on_order = "item_id,est_deliv_date,est_deliv_qty,warehouse_name\nRK-11442,2024-04-15,200,Reykjavík\n"
    stock = {"stock_history": [{"item_id": "RK-11442", "stock_date": "2024-01-31", "stock_qty": 340}]}
    result = _preview([
        _file("item.json", ITEM),
        _file("h.json", _history()),
        _file("on_order.csv", on_order),
        _file("stock.json", stock),
    ])
    assert result["ok"], result["errors"]
    [item] = result["items"]
    assert item["on_order_rows"] == 1
    assert item["stock_history_rows"] == 1


def test_unrecognised_and_broken_files(existing):
    result = _preview([
        _file("notes.csv", "a,b\n1,2\n"),
        _file("broken.json", "{ not json"),
        _file("empty.csv", ""),
    ])
    assert not result["ok"]
    assert {issue["file"] for issue in result["errors"]} == {"notes.csv", "broken.json", "empty.csv"}


def test_explicit_history_end_before_last_sale_is_an_error(existing):
    item = {**ITEM, "history_end_date": "2022-01-15"}
    result = _preview([_file("item.json", item), _file("h.json", _history())])
    assert any("history_end_date" in message for message in _messages(result))


def test_unknown_columns_are_reported_not_dropped_silently(existing):
    result = _preview([_file("item.json", {**ITEM, "colour": "red"})])
    assert any("colour" in message for message in _messages(result, "warnings"))


@pytest.mark.parametrize(
    "text, expected",
    [("2024-02-01", date(2024, 2, 1)), ("2024-02-01T00:00:00", date(2024, 2, 1)), ("1.2.2024", date(2024, 2, 1))],
)
def test_parse_date(text, expected):
    assert bc_import._parse_date(text) == expected


@pytest.mark.parametrize("text", ["2024-13-01", "01/02/2024", "20240201", "31.02.2024", ""])
def test_parse_date_rejects(text):
    with pytest.raises(ValueError):
        bc_import._parse_date(text)


@pytest.mark.parametrize(
    "value, expected",
    [("12,5", 12.5), ("1.234,5", 1234.5), ("1,234.5", 1234.5), (" 7 ", 7.0), (3, 3.0)],
)
def test_parse_number(value, expected):
    assert bc_import._parse_number(value) == expected


@pytest.mark.parametrize("value", ["", "abc", True, float("nan")])
def test_parse_number_rejects(value):
    with pytest.raises(ValueError):
        bc_import._parse_number(value)


def test_round_half_away_from_zero():
    assert [bc_import._round_half_away(v) for v in (2.5, -2.5, 2.4, 0.0)] == [3, -3, 2, 0]
