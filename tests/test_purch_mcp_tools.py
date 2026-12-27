from app.purch_mcp_tools import TOOL_NAMES, call_tool, is_flat_forecast


def test_flat_forecast_detects_constant_series():
    assert is_flat_forecast([4, 4, 4]) is True
    assert is_flat_forecast([4, 4.0000001]) is True
    assert is_flat_forecast([4, 5]) is False
    assert is_flat_forecast([]) is False


def test_call_tool_keeps_the_login_database(monkeypatch):
    seen = {}

    def fake(database, query, limit=15):
        seen["database"] = database
        seen["query"] = query
        seen["limit"] = limit
        return {"ok": True}

    monkeypatch.setattr("app.purch_mcp_tools.find_items", fake)
    result = call_tool(
        "consumables",
        "find_items",
        {"query": "seal", "db": "bc", "database": "drilling", "limit": 5},
    )
    assert result == {"ok": True}
    assert seen == {"database": "consumables", "query": "seal", "limit": 5}


def test_tool_names_are_the_chat_tools():
    assert "check_forecast_shape" in TOOL_NAMES
    assert "run_monte_carlo" in TOOL_NAMES
    assert "run_classical" in TOOL_NAMES
    assert "list_zero_stock" in TOOL_NAMES


def test_call_tool_lists_zero_stock_on_the_login_database(monkeypatch):
    seen = {}

    def fake(database, limit=20):
        seen["database"] = database
        seen["limit"] = limit
        return {"ok": True}

    monkeypatch.setattr("app.purch_mcp_tools.list_zero_stock", fake)
    result = call_tool(
        "consumables",
        "list_zero_stock",
        {"limit": 8, "db": "bc", "database": "drilling"},
    )
    assert result == {"ok": True}
    assert seen == {"database": "consumables", "limit": 8}
