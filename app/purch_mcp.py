"""Read-only purchasing MCP. The login chooses the database.

From the nostra-mysql-demo directory this listens at http://127.0.0.1:8766/mcp :

    python -m app.purch_mcp
"""

from __future__ import annotations

import os

from app import auth as auth_module
from app.m7_access import user_may_open_database
from app.purch_mcp_tools import call_tool

_session: dict | None = None
_token = ""


def login_user(email: str, password: str) -> dict:
    global _session, _token
    result = auth_module.login_user(email=email.strip(), password=password)
    _session = result["user"]
    _token = result["token"]
    return {
        "email": _session["email"],
        "database": _session["database_name"],
    }


def database_for_session() -> str:
    if _session is None:
        raise RuntimeError("Log in first. This connection has no user yet.")
    name = str(_session.get("database_name") or "").strip()
    if not name:
        raise RuntimeError("This login has no database.")
    product = ""
    if _session.get("is_admin") or _session.get("is_m7_admin"):
        product = auth_module.database_product(name)
    if not user_may_open_database(_session, name, product):
        raise RuntimeError("This login cannot open that database.")
    return name


def _run(name: str, arguments: dict) -> dict:
    return call_tool(database_for_session(), name, arguments, authorization=f"Bearer {_token}")


def build_server():
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP(
        "purchasing",
        instructions=(
            "Read-only purchasing tools for one database. "
            "The login chooses the database. Do not ask for another database name. "
            "For a part number, start with get_item. "
            "Use check_forecast_shape before choosing a simulation: "
            "flat line means run_monte_carlo, otherwise run_classical. "
            "These runs do not save purchase suggestions."
        ),
        host="127.0.0.1",
        port=int(os.getenv("PURCH_MCP_PORT", "8766")),
    )

    @mcp.tool()
    def login(email: str, password: str) -> dict:
        """Sign in. Later tools read only that user's database."""
        return login_user(email, password)

    @mcp.tool()
    def whoami() -> dict:
        """Which database this connection is allowed to read."""
        return {"database": database_for_session()}

    @mcp.tool()
    def find_items(query: str, limit: int = 15) -> dict:
        """Find items by part number, description, or vendor in the login database."""
        return _run("find_items", {"query": query, "limit": limit})

    @mcp.tool()
    def get_item(item_number: str) -> dict:
        """Read stock, suggestion, buy frequency, lead time, and forecast method for one part number."""
        return _run("get_item", {"item_number": item_number})

    @mcp.tool()
    def get_sales_history(item_number: str, months: int = 24) -> dict:
        """Monthly sales for one part number."""
        return _run("get_sales_history", {"item_number": item_number, "months": months})

    @mcp.tool()
    def get_suggestion_history(item_number: str) -> dict:
        """Earlier purchase suggestions for one part number, from order lines."""
        return _run("get_suggestion_history", {"item_number": item_number})

    @mcp.tool()
    def check_forecast_shape(item_number: str) -> dict:
        """Run the monthly forecast and say whether it is a flat line."""
        return _run("check_forecast_shape", {"item_number": item_number})

    @mcp.tool()
    def run_monte_carlo(item_number: str) -> dict:
        """Run a Monte Carlo simulation for one part number. Does not save."""
        return _run("run_monte_carlo", {"item_number": item_number})

    @mcp.tool()
    def run_classical(item_number: str) -> dict:
        """Run Classical inv sim for one part number. Does not save."""
        return _run("run_classical", {"item_number": item_number})

    @mcp.tool()
    def list_purchase_suggestions(limit: int = 20) -> dict:
        """List items with an open purchase suggestion in the login database."""
        return _run("list_purchase_suggestions", {"limit": limit})

    @mcp.tool()
    def list_zero_stock(limit: int = 20) -> dict:
        """List items with stock level 0 in the login database."""
        return _run("list_zero_stock", {"limit": limit})

    return mcp


def main() -> None:
    email = os.getenv("PURCH_MCP_EMAIL", "").strip()
    password = os.getenv("PURCH_MCP_PASSWORD", "")
    if email and password:
        login_user(email, password)
    server = build_server()
    if os.getenv("PURCH_MCP_TRANSPORT", "http").strip().lower() == "stdio":
        server.run(transport="stdio")
    else:
        server.run(transport="streamable-http")


if __name__ == "__main__":
    main()
