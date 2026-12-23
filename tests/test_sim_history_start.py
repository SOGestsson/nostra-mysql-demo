from datetime import date

from app.db import sim_history_start


def test_short_history_starts_on_the_first_movement():
    # History from 2024-01-04 to 2026-12-20 is 1082 days.
    # A 2190-day window is longer than that, so it starts on the first movement.
    # A 900-day window is shorter, so it keeps the last 900 days.
    series_end = date(2026, 12, 20)
    first_history = date(2024, 1, 4)
    assert sim_history_start(series_end, 2190, first_history) == first_history
    assert sim_history_start(series_end, 900, first_history) == date(2024, 7, 4)

    # History shorter than both windows starts on the first movement in both.
    recent_first = date(2026, 6, 1)
    assert sim_history_start(series_end, 900, recent_first) == recent_first
    assert sim_history_start(series_end, 2190, recent_first) == recent_first


def test_long_history_keeps_the_requested_window():
    series_end = date(2026, 12, 20)
    first_history = date(2020, 1, 1)
    assert sim_history_start(series_end, 900, first_history) == date(2024, 7, 4)
    assert sim_history_start(series_end, 2190, first_history) == date(2020, 12, 22)


def test_history_that_starts_on_the_window_start_is_unchanged():
    series_end = date(2026, 12, 20)
    window_start = date(2024, 7, 4)
    assert sim_history_start(series_end, 900, window_start) == window_start


def test_explicit_start_day_is_kept():
    series_end = date(2026, 12, 20)
    explicit = date(2025, 1, 1)
    assert sim_history_start(series_end, 2190, date(2024, 1, 4), explicit) == explicit


def test_missing_history_keeps_the_requested_window():
    series_end = date(2026, 12, 20)
    assert sim_history_start(series_end, 900, None) == date(2024, 7, 4)
