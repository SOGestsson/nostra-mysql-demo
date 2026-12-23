from app.db import buy_freq_changed


def test_same_frequency_is_not_a_change():
    assert buy_freq_changed(730, 730) is False
    assert buy_freq_changed(730, "730.0") is False
    assert buy_freq_changed(30, 30.0000001) is False


def test_a_different_frequency_is_a_change():
    assert buy_freq_changed(30, 730) is True
    assert buy_freq_changed(730, 30) is True
    assert buy_freq_changed(None, 30) is True
    assert buy_freq_changed(30, None) is True


def test_missing_on_both_sides_is_not_a_change():
    assert buy_freq_changed(None, None) is False
    assert buy_freq_changed("", None) is False
