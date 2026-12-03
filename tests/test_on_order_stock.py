from datetime import date

from app.db import _apply_due_on_order_to_stock


def test_recent_past_due_on_order_adds_to_starting_stock():
    rows = [{"est_deliv_date": "2026-06-24", "est_deliv_qty": 8}]
    stock, future = _apply_due_on_order_to_stock(rows, 0, as_of_day=date(2026, 6, 24), max_past_due_days=7)
    assert stock == 8
    assert future == []


def test_stale_past_due_on_order_does_not_add_to_starting_stock():
    rows = [
        {"est_deliv_date": "2026-05-27", "est_deliv_qty": 1},
        {"est_deliv_date": "2026-05-28", "est_deliv_qty": 2},
        {"est_deliv_date": "2026-06-15", "est_deliv_qty": 2},
    ]
    stock, future = _apply_due_on_order_to_stock(rows, 0, as_of_day=date(2026, 11, 3), max_past_due_days=7)
    assert stock == 0
    assert future == []


def test_future_on_order_stays_on_order():
    rows = [{"est_deliv_date": "2026-12-01", "est_deliv_qty": 3}]
    stock, future = _apply_due_on_order_to_stock(rows, 2, as_of_day=date(2026, 11, 3), max_past_due_days=7)
    assert stock == 2
    assert len(future) == 1
