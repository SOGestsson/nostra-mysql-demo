"""Read-only answers for the M7 connection.

The numbers follow the item page. The final forecast is the manual override
when one is saved; otherwise the model for an item that is forecast, and the
market quantity for an item that is not. Stock is run down day by day from
today. An order lands on its date, and a late order is taken to land today.
"""

from __future__ import annotations

from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from urllib.parse import quote

COMMITTED_LEVELS = {"PlannedApproved", "Firmed", "Scheduled", "Confirmed", "Started"}
ONE_DAY = timedelta(days=1)
# Stock is loaded weekly. Older than this and the answer rests on stale stock.
STOCK_OLD_AFTER_DAYS = 7
# Months of history used when an item has no forecast.
HISTORY_MONTHS = 12
# A minimum or a multiple above this many months of demand is a bad setting.
MOQ_MONTHS = 6
# A planned line above this many months of demand is too large to treat as normal.
LINE_MONTHS = 24


def num(value) -> float:
    if value is None or value == "":
        return 0.0
    if isinstance(value, Decimal):
        return float(value)
    return float(value)


def day_text(value) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)[:10]


def as_day(value) -> date | None:
    text = day_text(value)
    return date.fromisoformat(text) if text else None


def period_of(day: date) -> str:
    return f"{day.year:04d}-{day.month:02d}"


def round_qty(value: float) -> float:
    return round(value, 1)


def item_page(site: str, item_number, database: str = "") -> str | None:
    """Address of the item's forecast page, naming the company.

    A user who can open more than one company keeps the last one selected in
    the browser. The company in the address makes the page open this one.
    None when the site address is not set.
    """
    base = (site or "").strip().rstrip("/")
    number = str(item_number or "").strip()
    if not base or not number:
        return None
    address = f"{base}/m7/forecast/{quote(number, safe='')}"
    name = str(database or "").strip()
    if not name:
        return address
    return f"{address}?db={quote(name, safe='')}"


def add_month(year: int, month: int, step: int = 1) -> tuple[int, int]:
    index = year * 12 + (month - 1) + step
    return index // 12, index % 12 + 1


def horizon(settings: dict, today: date) -> list[str]:
    start = str(settings.get("forecast_start") or "")[:7]
    if len(start) == 7 and start[4] == "-":
        year, month = int(start[:4]), int(start[5:7])
    else:
        year, month = today.year, today.month
    count = int(num(settings.get("horizon_months")) or 12)
    count = min(max(count, 1), 24)
    periods = []
    for _ in range(count):
        periods.append(f"{year:04d}-{month:02d}")
        year, month = add_month(year, month)
    return periods


def effective_handling(handling_override, class_handling) -> str:
    """The item's own choice wins over its class. An item with no class rule is forecast."""
    override = str(handling_override or "").strip().lower()
    if override in ("forecast", "exclude"):
        return override
    return str(class_handling or "forecast")


def final_qty(model_qty, market_qty, override_qty, takes_forecast: bool) -> float | None:
    """Hand-typed wins, including 0. Otherwise markaðsinngrip.

    The model forecast is the final quantity only when the item is forecast.
    An item that is not forecast does not use the model here.
    """
    if override_qty is not None:
        return override_qty
    if market_qty is not None:
        return market_qty
    if takes_forecast:
        return model_qty
    return None


@dataclass
class Company:
    """Everything the reports read, loaded once from the company database."""

    today: date
    periods: list[str]
    site: str = ""
    database: str = ""
    items: dict[str, dict] = field(default_factory=dict)
    takes_forecast: set[str] = field(default_factory=set)
    # Month quantities by item number, then by "YYYY-MM".
    model: dict[str, dict[str, float]] = field(default_factory=dict)
    market: dict[str, dict[str, float]] = field(default_factory=dict)
    override: dict[str, dict[str, float]] = field(default_factory=dict)
    # baseline is the final forecast before any manual override; demand is the final forecast.
    baseline: dict[str, dict[str, float]] = field(default_factory=dict)
    demand: dict[str, dict[str, float]] = field(default_factory=dict)
    # Positive history is the demand signal when the horizon has no forecast.
    sold: dict[str, dict[str, float]] = field(default_factory=dict)
    used: dict[str, dict[str, float]] = field(default_factory=dict)
    supply: dict[str, list[dict]] = field(default_factory=dict)
    on_order: dict[str, list[tuple[date, float]]] = field(default_factory=dict)
    stock_dates: dict[str, str] = field(default_factory=dict)


def named(company: Company, number: str) -> dict:
    item = company.items.get(number, {})
    return {
        "item_number": number,
        "description": item.get("description") or number,
        "page": item_page(company.site, number, company.database),
    }


def history_periods(today: date, count: int = HISTORY_MONTHS) -> list[str]:
    """The last complete months before today."""
    year, month = add_month(today.year, today.month, -count)
    periods = []
    for _ in range(count):
        periods.append(f"{year:04d}-{month:02d}")
        year, month = add_month(year, month)
    return periods


def average_positive(values) -> float:
    picked = [value for value in values if value > 0]
    if not picked:
        return 0.0
    return sum(picked) / len(picked)


def typical_month(company: Company, number: str) -> tuple[float, str]:
    """One month of demand: the final forecast, otherwise the larger of sales and production use."""
    forecast = average_positive(company.demand.get(number, {}).values())
    if forecast > 0:
        return forecast, "forecast"
    window = set(history_periods(company.today))
    sold = average_positive(qty for period, qty in company.sold.get(number, {}).items() if period in window)
    used = average_positive(qty for period, qty in company.used.get(number, {}).items() if period in window)
    if used > sold:
        return used, "production"
    if sold > 0:
        return sold, "sales"
    return 0.0, "none"


def realistic_order_qty(typical: float, moq: float, multiple: float) -> float:
    """A quantity a buyer would place. A minimum within a year of demand, otherwise one month.

    The planned line is not used. A line of millions would price the order in the billions.
    """
    if typical > 0:
        year = typical * 12
        if 0 < moq <= year:
            return moq
        if 0 < multiple <= year:
            return multiple
        return typical
    if 0 < moq < 100_000:
        return moq
    if 0 < multiple < 100_000:
        return multiple
    return 0.0


def supplier(company: Company, number: str) -> str | None:
    return company.items.get(number, {}).get("vendor_name") or None


def arrival_day(line: dict) -> date | None:
    return as_day(line.get("confirmed_date")) or as_day(line.get("delivery_date"))


def project_stock(opening, arrivals, demand: dict[str, float], horizon_end: str, today: date) -> dict | None:
    """Run stock down day by day, the way the item chart does.

    arrivals are (day, qty). Stock stops at zero, and each stretch with demand
    and no stock is returned as a stockout.
    """
    if opening is None:
        return None
    year, month = add_month(int(horizon_end[:4]), int(horizon_end[5:7]))
    end = date(year, month, 1)
    if end <= today:
        return None
    landing: dict[date, float] = defaultdict(float)
    for day, qty in arrivals:
        if day is not None and qty > 0:
            landing[max(day, today)] += qty
    stock = max(0.0, opening) + landing.get(today, 0.0)
    stockouts = []
    month_end = {}
    out_from = None
    day = today
    while day < end:
        if day != today and day in landing:
            stock += landing[day]
            if out_from is not None:
                stockouts.append({"from": out_from.isoformat(), "to": (day - ONE_DAY).isoformat()})
                out_from = None
        needed = demand.get(period_of(day)) or 0.0
        per_day = needed / monthrange(day.year, day.month)[1] if needed > 0 else 0.0
        left = stock - per_day
        if left <= 0 and per_day > 0:
            if stock > 0:
                out_from = day + ONE_DAY
            elif out_from is None:
                out_from = day
            stock = 0.0
        else:
            stock = max(0.0, left)
        month_end[period_of(day)] = stock
        day += ONE_DAY
    if out_from is not None:
        stockouts.append({"from": out_from.isoformat(), "to": None})
    return {"stockouts": stockouts, "month_end": month_end, "closing": stock}


def item_outlook(company: Company, number: str) -> dict | None:
    """Stock with firm orders only, and again with the MRP plan when the item has planned lines.

    An item with no supply lines falls back to its dated on-order rows, then to
    the on-order total placed one lead time ahead, as the chart does.
    """
    item = company.items.get(number)
    if item is None or item.get("stock_level") is None:
        return None
    opening = num(item["stock_level"])
    demand = company.demand.get(number, {})
    end = company.periods[-1]
    lines = company.supply.get(number, [])
    planned = None
    if lines:
        source = "supply"
        firm_arrivals = [(arrival_day(line), num(line["qty"])) for line in lines if line["level"] in COMMITTED_LEVELS]
        if any(line["level"] == "Planned" for line in lines):
            everything = [(arrival_day(line), num(line["qty"])) for line in lines]
            planned = project_stock(opening, everything, demand, end, company.today)
    else:
        firm_arrivals = list(company.on_order.get(number, []))
        source = "on_order" if firm_arrivals else "none"
        total = num(item.get("qty_on_order"))
        if not firm_arrivals and total > 0:
            lead = num(item.get("del_time"))
            firm_arrivals = [(company.today + timedelta(days=round(lead) if lead > 0 else 30), total)]
            source = "estimate"
    firm = project_stock(opening, firm_arrivals, demand, end, company.today)
    if firm is None:
        return None
    return {"firm": firm, "planned": planned, "source": source, "firm_arrivals": firm_arrivals}


def plan_status(outlook: dict) -> tuple[str, str | None]:
    """Whether the MRP plan keeps the item in stock, and the first day it runs out when the plan is followed.

    An item with no planned lines runs out on the same day with or without the plan.
    """
    plan = outlook["planned"]
    if plan is None:
        gaps = outlook["firm"]["stockouts"]
        return "none", gaps[0]["from"] if gaps else None
    if plan["stockouts"]:
        return "short", plan["stockouts"][0]["from"]
    return "covers", None


def not_covered(rows: list[dict]) -> list[dict]:
    """Short items the MRP plan does not save, by the day they run out with the plan followed."""
    left = [row for row in rows if row["run_out_with_plan"]]
    left.sort(key=lambda row: (row["run_out_with_plan"], row["item_number"]))
    return left


def within_days(rows: list[dict], key: str, today: date, days: int) -> list[dict]:
    return [row for row in rows if (date.fromisoformat(row[key]) - today).days <= days]


def short_items(company: Company) -> list[dict]:
    """Items that run out inside the horizon on firm orders, soonest first."""
    rows = []
    for number, item in company.items.items():
        if not company.demand.get(number):
            continue
        outlook = item_outlook(company, number)
        if not outlook or not outlook["firm"]["stockouts"]:
            continue
        run_out = date.fromisoformat(outlook["firm"]["stockouts"][0]["from"])
        lead = round(num(item.get("del_time")))
        order_by = run_out - timedelta(days=lead) if lead > 0 else None
        status, plan_out = plan_status(outlook)
        rows.append({
            **named(company, number),
            "vendor_name": supplier(company, number),
            "stock": round_qty(num(item["stock_level"])),
            "run_out": run_out.isoformat(),
            "days_left": (run_out - company.today).days,
            "lead_days": lead or None,
            "order_by": order_by.isoformat() if order_by else None,
            "order_by_passed": order_by < company.today if order_by else None,
            "plan_status": status,
            "run_out_with_plan": plan_out,
        })
    rows.sort(key=lambda row: (row["run_out"], row["item_number"]))
    return rows


def orders_to_place(company: Company, days: int) -> list[dict]:
    """MRP planned lines whose order date is within the given days, or already passed."""
    until = company.today + timedelta(days=days)
    rows = []
    for number, lines in company.supply.items():
        for line in lines:
            if line["level"] != "Planned":
                continue
            order_day = as_day(line.get("order_date")) or as_day(line.get("delivery_date"))
            if order_day is None or order_day > until:
                continue
            rows.append({
                **named(company, number),
                "vendor_name": supplier(company, number),
                "order_type": line["order_type"],
                "qty": round_qty(num(line["qty"])),
                "order_date": order_day.isoformat(),
                "delivery_date": day_text(line.get("delivery_date")),
                "days_late": max(0, (company.today - order_day).days),
            })
    rows.sort(key=lambda row: (row["order_date"], row["item_number"]))
    return rows


def late_orders(company: Company) -> list[dict]:
    """Firm orders that should have arrived. The stock outlook counts them as arriving today."""
    rows = []
    for number, lines in company.supply.items():
        for line in lines:
            due = arrival_day(line)
            if line["level"] not in COMMITTED_LEVELS or due is None or due >= company.today:
                continue
            rows.append({
                **named(company, number),
                "vendor_name": supplier(company, number),
                "order_type": line["order_type"],
                "level": line["level"],
                "order_id": line.get("order_id") or None,
                "qty": round_qty(num(line["qty"])),
                "due": due.isoformat(),
                "days_late": (company.today - due).days,
            })
    rows.sort(key=lambda row: (row["due"], row["item_number"]))
    return rows


def large_planned_line(qty: float, monthly_demand: float) -> bool:
    if qty <= 0:
        return False
    if monthly_demand > 0 and qty > 50 * monthly_demand:
        return True
    return qty >= 100_000


def odd_planned_lines(company: Company) -> list[dict]:
    """Planned quantities above fifty typical months, or 100,000 and up.

    The typical month is the forecast when the item has one, otherwise the larger
    of its sales and what production used.
    """
    rows = []
    for number, lines in company.supply.items():
        typical, source = typical_month(company, number)
        for line in lines:
            qty = num(line["qty"])
            if line["level"] == "Planned" and large_planned_line(qty, typical):
                rows.append({
                    **named(company, number),
                    "order_type": line["order_type"],
                    "qty": round_qty(qty),
                    "delivery_date": day_text(line.get("delivery_date")),
                    "typical_month": round_qty(typical),
                    "demand_source": source,
                    "months": None if typical <= 0 else round(qty / typical, 1),
                })
    rows.sort(key=lambda row: (-(row["months"] or 0), -row["qty"], row["item_number"]))
    return rows


def _near(qty: float, target: float) -> bool:
    return target > 0 and qty > 0 and abs(qty - target) <= 0.05 * target


def order_cause(moq: float, multiple: float, typical: float, quantities: list[float]) -> str:
    """Why a minimum, a multiple, or a planned line is out of proportion."""
    if any(_near(qty, moq) for qty in quantities):
        return "moq"
    if multiple > 1 and any(_near(qty, moq * multiple) for qty in quantities):
        return "moq_times_multiple"
    if multiple > 1 and any(_near(qty, multiple) for qty in quantities):
        return "order_multiple"
    if moq <= 0 and multiple <= 0:
        return "no_settings"
    if typical <= 0:
        return "no_demand"
    if moq > 0:
        return "moq"
    if multiple > 0:
        return "order_multiple"
    return "planned_line"


def order_settings_risks(company: Company, moq_months: float = MOQ_MONTHS, line_months: float = LINE_MONTHS) -> list[dict]:
    """Items whose minimum, multiple, or a planned line covers too many months of demand.

    Sorted by how many months the worst figure covers, then by its value.
    """
    rows = []
    for number, item in company.items.items():
        typical, source = typical_month(company, number)
        moq = num(item.get("moq"))
        multiple = num(item.get("order_multiple"))
        moq_cover = moq / typical if typical > 0 and moq > 0 else None
        multiple_cover = multiple / typical if typical > 0 and multiple > 0 else None
        planned = []
        for line in company.supply.get(number, []):
            if line["level"] != "Planned":
                continue
            qty = num(line["qty"])
            if qty <= 0:
                continue
            cover = qty / typical if typical > 0 else None
            planned.append({
                "order_type": line["order_type"],
                "qty": round_qty(qty),
                "delivery_date": day_text(line.get("delivery_date")),
                "months": None if cover is None else round(cover, 1),
            })
        big_lines = [
            line for line in planned
            if (line["months"] or 0) > line_months or (typical <= 0 and line["qty"] >= 100_000)
        ]
        absolute = typical <= 0 and (moq >= 100_000 or bool(big_lines))
        if not ((moq_cover or 0) > moq_months or (multiple_cover or 0) > moq_months or big_lines or absolute):
            continue
        shown = sorted(big_lines or planned, key=lambda line: (-(line["months"] or 0), -line["qty"]))[:8]
        quantities = [line["qty"] for line in planned]
        worst = max([moq_cover or 0, multiple_cover or 0, *(line["months"] or 0 for line in planned)], default=0.0)
        order_qty = realistic_order_qty(typical, moq, multiple)
        rows.append({
            **named(company, number),
            "vendor_name": supplier(company, number),
            "demand_source": source,
            "typical_month": round_qty(typical),
            "moq": round_qty(moq) if moq else None,
            "moq_months": None if moq_cover is None else round(moq_cover, 1),
            "order_multiple": round_qty(multiple) if multiple else None,
            "multiple_months": None if multiple_cover is None else round(multiple_cover, 1),
            "planned_line_count": len(planned),
            "planned_lines": shown,
            "likely_cause": order_cause(moq, multiple, typical, quantities),
            "months": round(worst, 1),
            "order_qty": round_qty(order_qty) if order_qty else None,
            "value": round(num(item.get("price")) * order_qty),
        })
    rows.sort(key=lambda row: (-row["months"], -row["value"], row["item_number"]))
    return rows


def stock_value(item: dict) -> float:
    return round(num(item.get("stock_level")) * num(item.get("price")))


def overstock(company: Company, months: float) -> list[dict]:
    """Items whose stock covers more than the given months of final forecast, largest value first."""
    rows = []
    for number, item in company.items.items():
        stock = num(item.get("stock_level"))
        total = sum(value for value in company.demand.get(number, {}).values() if value > 0)
        if stock <= 0 or total <= 0:
            continue
        monthly = total / len(company.periods)
        cover = stock / monthly
        if cover > months:
            rows.append({
                **named(company, number),
                "stock": round_qty(stock),
                "monthly_forecast": round_qty(monthly),
                "months_of_cover": round(cover, 1),
                "value": stock_value(item),
            })
    rows.sort(key=lambda row: (-row["value"], row["item_number"]))
    return rows


def idle_stock(company: Company, moved: set[str]) -> list[dict]:
    """Stock with no forecast, no open order, and no sales or production use in the last year."""
    rows = []
    for number, item in company.items.items():
        stock = num(item.get("stock_level"))
        if stock <= 0 or number in moved or company.supply.get(number):
            continue
        if any(value > 0 for value in company.demand.get(number, {}).values()):
            continue
        rows.append({**named(company, number), "stock": round_qty(stock), "value": stock_value(item)})
    rows.sort(key=lambda row: (-row["value"], row["item_number"]))
    return rows


def override_changes(company: Company, min_change_pct: float) -> list[dict]:
    """Manual forecasts next to the number they replaced, biggest change first."""
    rows = []
    for number, months in company.override.items():
        chosen = [period for period in company.periods if period in months]
        if not chosen:
            continue
        before = sum(company.baseline.get(number, {}).get(period) or 0.0 for period in chosen)
        after = sum(months[period] for period in chosen)
        change = (after - before) / before * 100 if before > 0 else None
        if change is not None and abs(change) < min_change_pct:
            continue
        rows.append({
            **named(company, number),
            "months_overridden": len(chosen),
            "qty_before": round_qty(before),
            "qty_manual": round_qty(after),
            "change_pct": None if change is None else round(change),
        })
    rows.sort(key=lambda row: (-abs(row["change_pct"]) if row["change_pct"] is not None else float("-inf"), row["item_number"]))
    return rows


def data_problems(company: Company) -> dict[str, list[dict]]:
    """Missing master data that keeps an item out of the other lists, and planned quantities far too large."""
    found: dict[str, list[dict]] = {
        "no_forecast": [],
        "no_forecast_class": [],
        "no_lead_time": [],
        "no_stock_level": [],
        "no_stock_history": [],
        "no_supplier": [],
        "no_market_forecast": [],
    }
    for number, item in company.items.items():
        forecast = number in company.takes_forecast
        purchased = any(line["order_type"] == "Purchase" for line in company.supply.get(number, []))
        entry = named(company, number)
        if forecast and not company.demand.get(number):
            found["no_forecast"].append(entry)
        if not item.get("class_code"):
            found["no_forecast_class"].append(entry)
        if (forecast or purchased) and num(item.get("del_time")) <= 0:
            found["no_lead_time"].append(entry)
        if forecast and item.get("stock_level") is None:
            found["no_stock_level"].append(entry)
        if item.get("stock_level") is not None and number not in company.stock_dates:
            found["no_stock_history"].append(entry)
        if purchased and not supplier(company, number):
            found["no_supplier"].append(entry)
        # Exported items that are not forecast need a market quantity. Raw materials are not exported.
        uses_market = (
            number not in company.takes_forecast
            and item.get("in_export")
            and str(item.get("handling_override") or "").strip().lower() != "exclude"
        )
        has_market = any((company.market.get(number, {}).get(period) or 0) > 0 for period in company.periods)
        has_manual = any((company.override.get(number, {}).get(period) or 0) > 0 for period in company.periods)
        if uses_market and not has_market and not has_manual:
            found["no_market_forecast"].append(entry)
    found["odd_planned_lines"] = odd_planned_lines(company)
    return found


def stock_freshness(company: Company) -> dict:
    dates = [value for value in company.stock_dates.values() if value]
    latest = max(dates) if dates else None
    age = (company.today - date.fromisoformat(latest)).days if latest else None
    return {
        "stock_date": latest,
        "stock_age_days": age,
        "stock_is_old": age is None or age > STOCK_OLD_AFTER_DAYS,
    }


def attention(company: Company, top: int = 10) -> dict:
    """The short answer to "is there anything I need to do?". Each part has its own full list."""
    short = short_items(company)
    uncovered = not_covered(short)
    place = orders_to_place(company, 14)
    late = late_orders(company)
    problems = data_problems(company)
    risks = order_settings_risks(company)
    return {
        "as_of": company.today.isoformat(),
        **stock_freshness(company),
        "horizon": [company.periods[0], company.periods[-1]],
        "short_items": {
            "count": len(short),
            "not_covered_by_plan": len(uncovered),
            "not_covered_and_out_within_30_days": len(within_days(uncovered, "run_out_with_plan", company.today, 30)),
            "order_by_passed": sum(1 for row in short if row["order_by_passed"]),
            "first_not_covered": uncovered[:top],
        },
        "orders_to_place_in_14_days": {
            "count": len(place),
            "already_late": sum(1 for row in place if row["days_late"] > 0),
            "purchase": sum(1 for row in place if row["order_type"] == "Purchase"),
            "production": sum(1 for row in place if row["order_type"] == "Production"),
            "first": place[:top],
        },
        "late_orders": {"count": len(late), "first": late[:top]},
        "order_settings": {"count": len(risks), "first": risks[:top]},
        "data_problems": {name: len(rows) for name, rows in problems.items()},
    }
