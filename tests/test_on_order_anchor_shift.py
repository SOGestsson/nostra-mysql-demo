from datetime import date

from app.db import _shift_on_order_for_sim_anchor


def test_shift_on_order_noop_when_anchor_is_today():
    rows = [{"est_deliv_date": "2026-03-22", "est_deliv_qty": 5}]
    out = _shift_on_order_for_sim_anchor(rows, date.today())
    assert out[0]["est_deliv_date"] == "2026-03-22"


def test_shift_on_order_moves_with_end_day_anchor():
    anchor = date(2022, 12, 1)
    calendar_today = date.today()
    est = date(2026, 3, 22)
    expected = (anchor + (est - calendar_today)).isoformat()
    rows = [{"est_deliv_date": est.isoformat(), "est_deliv_qty": 2}]
    out = _shift_on_order_for_sim_anchor(rows, anchor)
    assert out[0]["est_deliv_date"] == expected