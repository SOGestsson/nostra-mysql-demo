from datetime import date

from app.m7_mcp_data import (
    Company,
    attention,
    data_problems,
    final_qty,
    horizon,
    idle_stock,
    item_page,
    large_planned_line,
    late_orders,
    order_settings_risks,
    orders_to_place,
    override_changes,
    overstock,
    project_stock,
    short_items,
    typical_month,
)

TODAY = date(2026, 11, 1)


def company(**parts) -> Company:
    fields = {"today": TODAY, "periods": ["2026-11", "2026-12"], "site": "http://volva", "database": "acme"}
    fields.update(parts)
    return Company(**fields)


def line(level, qty, delivery, order_type="Production", order_date=None):
    return {
        "level": level,
        "order_type": order_type,
        "order_id": "X-1",
        "order_date": order_date,
        "delivery_date": delivery,
        "confirmed_date": None,
        "qty": qty,
    }


def test_item_page_is_the_forecast_page_on_the_site():
    assert item_page("http://volva/", "A-10001", "acme") == "http://volva/m7/forecast/A-10001?db=acme"
    assert item_page("http://volva", "2/270 B", "goa") == "http://volva/m7/forecast/2%2F270%20B?db=goa"
    assert item_page("http://volva", "A-10001") == "http://volva/m7/forecast/A-10001"
    assert item_page("", "A-10001", "acme") is None


def test_horizon_starts_at_the_saved_month():
    periods = horizon({"forecast_start": "2026-11-01", "horizon_months": "3"}, date(2026, 12, 1))
    assert periods == ["2026-11", "2026-12", "2027-01"]


def test_final_forecast_follows_the_item_page():
    for takes in (True, False):
        assert final_qty(10, 99, 7, takes) == 7
        assert final_qty(10, 99, 0, takes) == 0
        assert final_qty(10, 99, None, takes) == 99
        assert final_qty(None, None, None, takes) is None
    assert final_qty(10, None, None, True) == 10
    assert final_qty(10, None, None, False) is None


def test_stock_runs_out_the_day_after_the_last_unit_and_recovers_on_arrival():
    # 30 in a 30-day month is one a day. Ten units last through 10 November.
    result = project_stock(10, [(date(2026, 11, 21), 100)], {"2026-11": 30}, "2026-11", TODAY)
    assert result["stockouts"] == [{"from": "2026-11-11", "to": "2026-11-20"}]
    assert result["month_end"]["2026-11"] == 90


def test_a_late_order_is_taken_to_land_today():
    result = project_stock(10, [(date(2026, 10, 20), 100)], {"2026-11": 30}, "2026-11", TODAY)
    assert result["stockouts"] == []


def test_short_item_has_an_order_by_day_and_says_when_the_plan_covers_it():
    book = company(
        items={"A-1": {"description": "Cocoa", "stock_level": 10, "del_time": 4, "vendor_name": "Supplier 01"}},
        demand={"A-1": {"2026-11": 30, "2026-12": 31}},
        supply={"A-1": [line("Planned", 500, date(2026, 11, 8))]},
    )
    row = short_items(book)[0]
    assert row["run_out"] == "2026-11-11"
    assert row["order_by"] == "2026-11-07"
    assert row["plan_status"] == "covers"
    assert row["page"] == "http://volva/m7/forecast/A-1?db=acme"


def test_planned_lines_due_soon_are_orders_to_place():
    book = company(
        items={"R-1": {"description": "Sugar", "vendor_name": "Supplier 02"}},
        supply={"R-1": [
            line("Planned", 100, date(2026, 12, 1), "Purchase", date(2026, 10, 25)),
            line("Planned", 100, date(2027, 3, 1), "Purchase", date(2027, 1, 20)),
            line("Firmed", 100, date(2026, 10, 20), "Purchase", date(2026, 9, 1)),
        ]},
    )
    place = orders_to_place(book, 14)
    assert [(row["order_date"], row["days_late"]) for row in place] == [("2026-10-25", 7)]
    late = late_orders(book)
    assert [(row["due"], row["days_late"]) for row in late] == [("2026-10-20", 12)]


def test_a_planned_line_fifty_times_the_month_is_odd():
    assert large_planned_line(5000, 40) is True
    assert large_planned_line(80, 40) is False


def test_overstock_and_idle_stock():
    book = company(
        items={
            "A-1": {"description": "Cocoa", "stock_level": 700, "price": 2},
            "A-2": {"description": "Tray", "stock_level": 5, "price": 10},
            "A-3": {"description": "Sold last month", "stock_level": 5, "price": 10},
        },
        demand={"A-1": {"2026-11": 100, "2026-12": 100}},
    )
    assert [(row["item_number"], row["months_of_cover"], row["value"]) for row in overstock(book, 6)] == [("A-1", 7.0, 1400)]
    assert [row["item_number"] for row in idle_stock(book, {"A-3"})] == ["A-2"]


def test_override_is_compared_with_the_number_it_replaced():
    book = company(
        items={"A-1": {"description": "Cocoa"}},
        baseline={"A-1": {"2026-11": 100, "2026-12": 100}},
        override={"A-1": {"2026-11": 250}},
    )
    assert override_changes(book, 30)[0]["change_pct"] == 150
    assert override_changes(book, 200) == []


def test_a_forecast_item_without_a_forecast_is_a_data_problem():
    book = company(
        items={"A-1": {"description": "Cocoa", "stock_level": 2, "class_code": "B", "del_time": 7}},
        takes_forecast={"A-1"},
        stock_dates={"A-1": "2026-10-20"},
    )
    found = data_problems(book)
    assert [row["item_number"] for row in found["no_forecast"]] == ["A-1"]
    assert found["no_lead_time"] == []
    report = attention(book)
    assert report["stock_age_days"] == 12
    assert report["stock_is_old"] is True
    assert report["data_problems"]["no_forecast"] == 1


def test_typical_month_uses_the_larger_of_sales_and_production():
    book = company(
        items={"A-1": {}},
        sold={"A-1": {"2025-11": 10, "2025-12": 30}},
        used={"A-1": {"2025-11": 1000}},
    )
    assert typical_month(book, "A-1") == (1000.0, "production")
    book.used = {"A-1": {"2025-11": 5}}
    assert typical_month(book, "A-1") == (20.0, "sales")
    book.demand = {"A-1": {"2026-11": 5, "2026-12": 15}}
    assert typical_month(book, "A-1") == (10.0, "forecast")


def test_a_minimum_covering_a_year_is_an_order_setting_risk():
    book = company(
        items={"A-1": {"description": "Cocoa", "moq": 70, "order_multiple": 2, "price": 2}},
        demand={"A-1": {"2026-11": 10, "2026-12": 10}},
        supply={"A-1": [line("Planned", 140, date(2026, 12, 1), "Purchase")]},
    )
    row = order_settings_risks(book)[0]
    assert row["moq_months"] == 7.0
    assert row["planned_lines"][0]["months"] == 14.0
    assert row["likely_cause"] == "moq_times_multiple"
    assert row["demand_source"] == "forecast"
    assert row["order_qty"] == 70.0
    assert row["value"] == 140
    assert order_settings_risks(company(
        items={"A-2": {"description": "Fine", "moq": 10}},
        demand={"A-2": {"2026-11": 10}},
    )) == []


def test_a_huge_planned_line_with_no_settings_says_so():
    book = company(
        items={"A-1": {"description": "Sugar", "price": 1}},
        sold={"A-1": {"2026-10": 4}},
        supply={"A-1": [line("Planned", 200, date(2026, 12, 1))]},
    )
    row = order_settings_risks(book, line_months=24)[0]
    assert row["demand_source"] == "sales"
    assert row["likely_cause"] == "no_settings"
    assert row["planned_lines"][0]["months"] == 50.0
    assert row["order_qty"] == 4.0
    assert row["value"] == 4


def test_an_exported_item_with_no_market_quantity_is_a_data_problem():
    book = company(
        items={
            "A-1": {"description": "Campaign", "in_export": True, "class_code": "A"},
            "D-1": {"description": "Raw", "in_export": False, "class_code": "D"},
        },
        market={"A-2": {"2026-11": 8}},
    )
    found = data_problems(book)
    assert [row["item_number"] for row in found["no_market_forecast"]] == ["A-1"]
