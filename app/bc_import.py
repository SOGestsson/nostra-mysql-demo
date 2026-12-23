"""Import items, sales history, open orders and stock history into the BC app.

Files arrive as text (JSON or CSV). The same call previews (dry run) or writes.
Nothing is written unless every file validates, and all writes are one transaction.

An item is identified by organisation + item_number. The ``id`` in an item file
and ``item_id`` in the other files only link the uploaded files together; they
are never matched against ``items.id`` in the database.
"""

from __future__ import annotations

import calendar
import csv
import io
import json
import math
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from mysql.connector.connection import MySQLConnection

from app import db

KIND_ITEMS = "items"
KIND_SALES = "sales_history"
KIND_ON_ORDER = "on_order"
KIND_STOCK = "stock_history"

MAX_REPORTED_ISSUES = 50
MAX_PREVIEW_ITEMS = 500
INSERT_CHUNK = 2000

FORECASTING_METHODS = ("seasonal", "trend", "flat_line")

_ITEM_REF_FIELDS = [
    {
        "name": "item_id",
        "type": "text",
        "required": "ref",
        "description": "Vísar í id (eða item_number) vörunnar í vöruskránni. Annaðhvort item_id eða item_number þarf.",
    },
    {
        "name": "item_number",
        "type": "text",
        "required": "ref",
        "description": "Vörunúmer. Má nota í stað item_id.",
    },
    {
        "name": "organisation",
        "type": "text",
        "required": False,
        "description": "Þarf aðeins ef sama vörunúmer er til undir fleiri en einu fyrirtæki.",
    },
]

SPEC: list[dict[str, Any]] = [
    {
        "kind": KIND_ITEMS,
        "title": "Vörur",
        "need": "Nauðsynlegt fyrir nýjar vörur",
        "table": "items",
        "summary": (
            "Ein lína á vöru. Vara er auðkennd með organisation + item_number: ef hún er þegar til "
            "er hún uppfærð (aðeins reitirnir sem eru í skránni), annars er hún stofnuð."
        ),
        "json_shapes": 'Einn hlutur { … }, listi [ { … }, … ] eða { "items": [ … ] }',
        "fields": [
            {"name": "item_number", "type": "text", "required": True,
             "description": "Vörunúmer. Ef það vantar er id notað."},
            {"name": "id", "type": "text", "required": False,
             "description": "Auðkenni innan skránna sem item_id í hinum skránum vísar í. Ekki vistað."},
            {"name": "description", "type": "text", "required": False, "description": "Heiti vöru."},
            {"name": "organisation", "type": "text", "required": False, "max_length": 20,
             "description": "Fyrirtæki (mest 20 stafir). Ef það vantar er notað það sem slegið er inn á síðunni."},
            {"name": "del_time", "type": "integer", "required": "new", "min": 0,
             "description": "Afhendingartími í dögum."},
            {"name": "buy_freq", "type": "number", "required": "new", "min_exclusive": 0,
             "description": "Dagar á milli innkaupa."},
            {"name": "stock_level", "type": "number", "required": False,
             "aliases": ["live_avail_qty", "stock", "current_inventory"],
             "description": "Birgðastaða núna. Ný vara án gildis fær 0."},
            {"name": "service_level", "type": "number", "required": False, "min_exclusive": 0, "max": 1,
             "description": "Þjónustustig á bilinu 0–1, t.d. 0.95. Ný vara án gildis fær 0.95."},
            {"name": "price", "type": "number", "required": False, "min": 0, "description": "Einingaverð."},
            {"name": "location", "type": "text", "required": False, "description": "Kóði lagers."},
            {"name": "location_name", "type": "text", "required": False, "description": "Heiti lagers."},
            {"name": "vendor_name", "type": "text", "required": False, "description": "Birgir."},
            {"name": "qty_on_order", "type": "number", "required": False, "min": 0,
             "description": "Magn í pöntun án afhendingardags."},
            {"name": "purchasing_method", "type": "text", "required": False,
             "description": "Innkaupaaðferð, t.d. low_sale eða min-max."},
            {"name": "min", "type": "number", "required": False, "min": 0, "description": "Lágmarksbirgðir."},
            {"name": "max", "type": "number", "required": False, "min": 0, "description": "Hámarksbirgðir."},
            {"name": "moq", "type": "number", "required": False, "min": 0, "description": "Lágmarks pöntunarmagn."},
            {"name": "order_multiple", "type": "number", "required": False, "min": 0,
             "description": "Pantað í margfeldi af þessu magni."},
            {"name": "safety_stock", "type": "number", "required": False, "min": 0, "description": "Öryggisbirgðir."},
            {"name": "forecasting_method", "type": "choice", "required": False, "choices": list(FORECASTING_METHODS),
             "description": "Spáaðferð: seasonal, trend eða flat_line."},
            {"name": "last_year_usage", "type": "number", "required": False, "min": 0,
             "description": "Notkun síðustu 365 daga. Reiknuð úr sölusögu ef hún er lesin inn með vörunni."},
            {"name": "num_move_last_year", "type": "integer", "required": False, "min": 0,
             "description": "Fjöldi daga með sölu síðustu 365 daga."},
            {"name": "num_move_last_two_years", "type": "integer", "required": False, "min": 0,
             "description": "Fjöldi daga með sölu síðustu 730 daga."},
            {"name": "num_move_last_three_years", "type": "integer", "required": False, "min": 0,
             "description": "Fjöldi daga með sölu síðustu 1095 daga."},
            {"name": "item_type", "type": "text", "required": False, "max_length": 16,
             "description": "Tegund, t.d. raw eða end_item."},
            {"name": "history_end_date", "type": "date", "required": False,
             "description": (
                 "Síðasti dagur sölusögunnar; spá og hermun byrja daginn eftir. Sjálfgefið síðasti dagur "
                 "í sölusögunni (lok mánaðar ef sagan er mánaðarleg)."
             )},
        ],
        "example": [
            {"id": "RK-11442", "item_number": "11442", "description": "Rjómakúlur", "organisation": "",
             "location_name": "Reykjavík", "stock_level": 0, "del_time": 30, "buy_freq": 30,
             "service_level": 0.95},
        ],
        "json_example_key": None,
    },
    {
        "kind": KIND_SALES,
        "title": "Sölusaga",
        "need": "Nauðsynlegt fyrir spá og hermun",
        "table": "item_histories",
        "summary": (
            "Ein lína á vöru og dag. Mánaðarleg saga (ein lína á mánuð, dagsett 1. dag mánaðar) dugar "
            "fyrir spá, en hermun fær þá alla sölu mánaðarins á 1. degi hans; dagleg saga gefur raunhæfari "
            "hermun. Hafðu tímabil án sölu með sem 0. Sölusaga vöru sem er í skránni kemur í stað þeirrar "
            "sem fyrir er."
        ),
        "json_shapes": 'Listi [ { … }, … ], { "sim_input_his": [ … ] } eða { "sales_history": [ … ] }',
        "fields": _ITEM_REF_FIELDS + [
            {"name": "day", "type": "date", "required": True, "aliases": ["consumption_date", "date"],
             "description": "Dagsetning sölu, YYYY-MM-DD (eða DD.MM.YYYY)."},
            {"name": "actual_sale", "type": "number", "required": True, "aliases": ["qty"],
             "description": "Selt magn þann dag. Vistað sem heil tala."},
            {"name": "stock_level", "type": "number", "required": False,
             "description": "Birgðir í lok dags."},
        ],
        "example": [
            {"item_id": "RK-11442", "day": "2024-01-01", "actual_sale": 120},
            {"item_id": "RK-11442", "day": "2024-02-01", "actual_sale": 0},
            {"item_id": "RK-11442", "day": "2024-03-01", "actual_sale": 95},
        ],
        "json_example_key": "sim_input_his",
    },
    {
        "kind": KIND_ON_ORDER,
        "title": "Pantanir á leiðinni",
        "need": "Valfrjálst",
        "table": "on_order",
        "summary": (
            "Opnar innkaupapantanir með áætluðum afhendingardegi. Pantanir vöru sem er í skránni koma "
            "í stað þeirra sem fyrir eru."
        ),
        "json_shapes": 'Listi [ { … }, … ] eða { "on_order": [ … ] }',
        "fields": _ITEM_REF_FIELDS + [
            {"name": "est_deliv_date", "type": "date", "required": True,
             "description": "Áætlaður afhendingardagur."},
            {"name": "est_deliv_qty", "type": "number", "required": True, "min_exclusive": 0,
             "description": "Magn sem von er á."},
            {"name": "warehouse_name", "type": "text", "required": False, "description": "Lager."},
        ],
        "example": [
            {"item_id": "RK-11442", "est_deliv_date": "2024-04-15", "est_deliv_qty": 200,
             "warehouse_name": "Reykjavík"},
        ],
        "json_example_key": "on_order",
    },
    {
        "kind": KIND_STOCK,
        "title": "Birgðasaga",
        "need": "Valfrjálst",
        "table": "stock_history",
        "summary": (
            "Birgðastaða á vöru og dag, notuð í ROI og samanburð. Birgðasaga vöru sem er í skránni "
            "kemur í stað þeirrar sem fyrir er."
        ),
        "json_shapes": 'Listi [ { … }, … ] eða { "stock_history": [ … ] }',
        "fields": _ITEM_REF_FIELDS + [
            {"name": "stock_date", "type": "date", "required": True, "description": "Dagsetning."},
            {"name": "stock_qty", "type": "number", "required": True, "description": "Birgðir þann dag."},
        ],
        "example": [
            {"item_id": "RK-11442", "stock_date": "2024-01-31", "stock_qty": 340},
            {"item_id": "RK-11442", "stock_date": "2024-02-29", "stock_qty": 340},
        ],
        "json_example_key": "stock_history",
    },
]

_SPEC_BY_KIND = {entry["kind"]: entry for entry in SPEC}

# Top-level JSON keys that hold rows of a kind.
_JSON_SECTION_KEYS = {
    "items": KIND_ITEMS,
    "sim_input_his": KIND_SALES,
    "sales_history": KIND_SALES,
    "item_histories": KIND_SALES,
    "on_order": KIND_ON_ORDER,
    "sim_rio_on_order": KIND_ON_ORDER,
    "stock_history": KIND_STOCK,
}

# Item fields that are not columns of the items table.
_ITEM_NON_COLUMNS = {"id", "history_end_date"}


class ImportRefused(Exception):
    """The upload as a whole cannot be processed (wrong database, missing tables)."""


@dataclass
class _Report:
    errors: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    error_count: int = 0
    warning_count: int = 0

    def error(self, message: str, file: str | None = None, row: int | None = None) -> None:
        self.error_count += 1
        if len(self.errors) < MAX_REPORTED_ISSUES:
            self.errors.append({"file": file, "row": row, "message": message})

    def warn(self, message: str, file: str | None = None, row: int | None = None) -> None:
        self.warning_count += 1
        if len(self.warnings) < MAX_REPORTED_ISSUES:
            self.warnings.append({"file": file, "row": row, "message": message})


@dataclass
class _Row:
    file: str
    row: int
    values: dict[str, Any]


@dataclass
class _ItemPlan:
    organisation: str
    item_number: str
    file_id: str | None = None
    fields: dict[str, Any] = field(default_factory=dict)
    history_end_date: date | None = None
    history_end_explicit: bool = False
    monthly_history: bool = False
    source: _Row | None = None
    existing_id: int | None = None
    existing_description: str | None = None
    # day -> [qty, stock_level]
    sales: dict[date, list[Any]] | None = None
    on_order: list[dict[str, Any]] | None = None
    stock: dict[date, float] | None = None
    new_id: int | None = None

    @property
    def action(self) -> str:
        if self.existing_id is None:
            return "create"
        return "update" if self.source is not None else "data_only"


def _count(count: int, singular: str, plural: str) -> str:
    """Icelandic uses the singular after 1, 21, 31 … but not after 11."""
    return f"{count} {singular if count % 10 == 1 and count % 100 != 11 else plural}"


def _norm_key(value: Any) -> str:
    return str(value).replace("\ufeff", "").strip().lower().replace(" ", "_")


def _norm_text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _match_key(organisation: str, item_number: str) -> tuple[str, str]:
    return (organisation.strip().casefold(), item_number.strip().casefold())


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _id_text(value: Any) -> str:
    """Ids as text, so the JSON numbers 127892 and 127892.0 match the string "127892"."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _parse_number(value: Any) -> float:
    if isinstance(value, bool):
        raise ValueError("ekki tala")
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        text = str(value).strip().replace("\u00a0", "").replace(" ", "")
        if not text:
            raise ValueError("ekki tala")
        if "," in text and "." in text:
            # The last separator is the decimal one: 1.234,5 or 1,234.5
            if text.rfind(",") > text.rfind("."):
                text = text.replace(".", "").replace(",", ".")
            else:
                text = text.replace(",", "")
        elif "," in text:
            text = text.replace(",", ".")
        try:
            number = float(text)
        except ValueError as exc:
            raise ValueError("ekki tala") from exc
    if math.isnan(number) or math.isinf(number):
        raise ValueError("ekki tala")
    return number


def _parse_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if len(text) >= 10 and text[4] == "-" and text[7] == "-" and (len(text) == 10 or text[10] in "T "):
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            pass
    parts = text.split(".")
    if len(parts) == 3 and all(part.isdigit() for part in parts) and len(parts[2]) == 4:
        try:
            return date(int(parts[2]), int(parts[1]), int(parts[0]))
        except ValueError:
            pass
    raise ValueError("ekki gild dagsetning (YYYY-MM-DD eða DD.MM.YYYY)")


def _round_half_away(number: float) -> int:
    return int(math.floor(abs(number) + 0.5)) * (1 if number >= 0 else -1)


def _coerce_field(spec_field: dict[str, Any], value: Any) -> Any:
    kind = spec_field["type"]
    if kind == "text":
        text = _id_text(value) if spec_field["name"] in ("id", "item_id", "item_number") else _norm_text(value)
        max_length = spec_field.get("max_length")
        if max_length and len(text) > max_length:
            raise ValueError(f"má mest vera {max_length} stafir")
        return text
    if kind == "choice":
        text = _norm_text(value).lower()
        if text not in spec_field["choices"]:
            raise ValueError("leyfð gildi: " + ", ".join(spec_field["choices"]))
        return text
    if kind == "date":
        return _parse_date(value)
    number = _parse_number(value)
    if "min" in spec_field and number < spec_field["min"]:
        raise ValueError(f"má ekki vera minna en {spec_field['min']}")
    if "min_exclusive" in spec_field and number <= spec_field["min_exclusive"]:
        raise ValueError(f"verður að vera stærra en {spec_field['min_exclusive']}")
    if "max" in spec_field and number > spec_field["max"]:
        raise ValueError(f"má ekki vera stærra en {spec_field['max']}")
    if kind == "integer":
        if not number.is_integer():
            raise ValueError("verður að vera heil tala")
        return int(number)
    return number


def _detect_kind(keys: set[str]) -> str | None:
    if "est_deliv_date" in keys:
        return KIND_ON_ORDER
    if "stock_date" in keys:
        return KIND_STOCK
    if keys & {"day", "consumption_date", "date"}:
        return KIND_SALES
    if keys & {"item_number", "id"}:
        return KIND_ITEMS
    return None


def _sniff_delimiter(header_line: str) -> str:
    counts = {delim: header_line.count(delim) for delim in (",", ";", "\t")}
    best = max(counts, key=counts.get)
    return best if counts[best] else ","


def _parse_csv(name: str, text: str, report: _Report) -> list[tuple[str, list[_Row]]]:
    lines = text.splitlines()
    first = next((line for line in lines if line.strip()), "")
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=_sniff_delimiter(first))
    header: list[str] | None = None
    rows: list[_Row] = []
    for cells in reader:
        if not any(cell.strip() for cell in cells):
            continue
        if header is None:
            header = [_norm_key(cell) for cell in cells]
            continue
        values = {
            key: cell.strip()
            for key, cell in zip(header, cells)
            if key and cell.strip()
        }
        rows.append(_Row(name, reader.line_num, values))
    if header is None:
        report.error("Skráin er tóm.", name)
        return []
    kind = _detect_kind(set(header))
    if kind is None:
        report.error(
            "Þekki ekki skrána. Hausinn þarf að innihalda item_number (vörur), day (sölusaga), "
            "est_deliv_date (pantanir) eða stock_date (birgðasaga).",
            name,
        )
        return []
    return [(kind, rows)]


def _json_rows(name: str, kind: str, payload: Any, report: _Report, label: str) -> list[_Row]:
    if isinstance(payload, dict) and kind == KIND_ITEMS:
        payload = [payload]
    if not isinstance(payload, list):
        report.error(f"{label} á að vera listi af línum.", name)
        return []
    rows: list[_Row] = []
    for index, entry in enumerate(payload, start=1):
        if not isinstance(entry, dict):
            report.error("Línan á að vera hlutur { … }.", name, index)
            continue
        values = {
            _norm_key(key): value
            for key, value in entry.items()
            if not _is_blank(value)
        }
        rows.append(_Row(name, index, values))
    return rows


def _parse_json(name: str, text: str, report: _Report) -> list[tuple[str, list[_Row]]]:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        report.error(f"Ekki gilt JSON (lína {exc.lineno}, dálkur {exc.colno}): {exc.msg}.", name)
        return []

    if isinstance(payload, dict):
        sections = [
            (key, kind) for key, kind in _JSON_SECTION_KEYS.items()
            if key in payload and isinstance(payload[key], (list, dict))
        ]
        if sections:
            return [
                (kind, _json_rows(name, kind, payload[key], report, f'"{key}"'))
                for key, kind in sections
            ]
        kind = _detect_kind({_norm_key(key) for key in payload})
        if kind is not None:
            return [(kind, _json_rows(name, kind, [payload], report, "Skráin"))]
        report.error(
            'Þekki ekki skrána. Búist var við vöru (item_number), "sim_input_his", "items", '
            '"on_order" eða "stock_history".',
            name,
        )
        return []

    if isinstance(payload, list):
        keys: set[str] = set()
        for entry in payload:
            if isinstance(entry, dict):
                keys.update(_norm_key(key) for key in entry)
        kind = _detect_kind(keys)
        if kind is None:
            report.error(
                "Þekki ekki skrána. Línurnar þurfa item_number (vörur), day (sölusaga), "
                "est_deliv_date (pantanir) eða stock_date (birgðasaga).",
                name,
            )
            return []
        return [(kind, _json_rows(name, kind, payload, report, "Skráin"))]

    report.error("Skráin á að vera JSON hlutur eða listi.", name)
    return []


def _parse_file(name: str, text: str, report: _Report) -> list[tuple[str, list[_Row]]]:
    stripped = text.lstrip("\ufeff \t\r\n")
    if not stripped:
        report.error("Skráin er tóm.", name)
        return []
    if name.lower().endswith(".json") or stripped[0] in "{[":
        return _parse_json(name, stripped, report)
    return _parse_csv(name, text.lstrip("\ufeff"), report)


def _clean_row(kind: str, row: _Row, report: _Report) -> dict[str, Any] | None:
    """Map aliases, coerce types. Returns None when the row has an error."""
    cleaned: dict[str, Any] = {}
    ok = True
    for spec_field in _SPEC_BY_KIND[kind]["fields"]:
        name = spec_field["name"]
        raw = None
        for key in [name, *spec_field.get("aliases", [])]:
            if key in row.values:
                raw = row.values[key]
                break
        if raw is None:
            # Items say what is missing once it is known whether the item is new.
            if spec_field["required"] is True and kind != KIND_ITEMS:
                report.error(f"{name} vantar.", row.file, row.row)
                ok = False
            continue
        try:
            cleaned[name] = _coerce_field(spec_field, raw)
        except ValueError as exc:
            report.error(f"{name}: „{raw}“ — {exc}.", row.file, row.row)
            ok = False
    if kind != KIND_ITEMS:
        if "item_id" not in cleaned and "item_number" not in cleaned:
            report.error("item_id eða item_number vantar.", row.file, row.row)
            ok = False
    return cleaned if ok else None


def _known_keys(kind: str) -> set[str]:
    keys: set[str] = set()
    for spec_field in _SPEC_BY_KIND[kind]["fields"]:
        keys.add(spec_field["name"])
        keys.update(spec_field.get("aliases", []))
    return keys


def _load_db_items(conn: MySQLConnection) -> dict[tuple[str, str], list[dict[str, Any]]]:
    rows = db._get_rows(conn, "SELECT `id`, `organisation`, `item_number`, `description` FROM `items`", ())
    index: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in rows:
        key = _match_key(_norm_text(row.get("organisation")), _norm_text(row.get("item_number")))
        index.setdefault(key, []).append(row)
    return index


def _counts_by_item(conn: MySQLConnection, table: str, item_ids: list[int]) -> dict[int, int]:
    if not item_ids:
        return {}
    placeholders = ",".join(["%s"] * len(item_ids))
    rows = db._get_rows(
        conn,
        f"SELECT `item_id`, COUNT(*) AS `n` FROM {db.quote_ident(table)} "
        f"WHERE `item_id` IN ({placeholders}) GROUP BY `item_id`",
        tuple(item_ids),
    )
    return {int(row["item_id"]): int(row["n"]) for row in rows}


def _month_end(day: date) -> date:
    return date(day.year, day.month, calendar.monthrange(day.year, day.month)[1])


class _Planner:
    def __init__(self, conn: MySQLConnection, default_organisation: str, report: _Report) -> None:
        self.conn = conn
        self.default_org = default_organisation.strip()
        self.report = report
        self.db_items = _load_db_items(conn)
        self.db_orgs_by_number: dict[str, list[str]] = {}
        for (_, number_key), rows in self.db_items.items():
            for row in rows:
                self.db_orgs_by_number.setdefault(number_key, []).append(_norm_text(row.get("organisation")))
        self.plans: dict[tuple[str, str], _ItemPlan] = {}
        self.by_file_id: dict[str, _ItemPlan] = {}
        self.uploaded_by_number: dict[str, list[_ItemPlan]] = {}
        # Ids and numbers of item rows that had errors, so the rows pointing at them
        # do not each report "item not found" on top of the real error.
        self.rejected: set[str] = set()
        # (file, item number, organisation) -> [first row, row count, message] for rows
        # whose item is nowhere to be found; reported once per item, not once per row.
        self.missing: dict[tuple[str, str, str], list[Any]] = {}

    def reject_item(self, row: _Row) -> None:
        for key in ("id", "item_number"):
            if not _is_blank(row.values.get(key)):
                self.rejected.add(_id_text(row.values[key]).casefold())

    # -- items -----------------------------------------------------------

    def add_item(self, row: _Row, cleaned: dict[str, Any]) -> None:
        report = self.report
        item_number = cleaned.get("item_number") or cleaned.get("id") or ""
        if not item_number:
            report.error("item_number vantar.", row.file, row.row)
            self.reject_item(row)
            return
        organisation = cleaned.get("organisation")
        if organisation is None:
            organisation = self.default_org
        if len(organisation) > 20:
            report.error("organisation má mest vera 20 stafir.", row.file, row.row)
            self.reject_item(row)
            return
        key = _match_key(organisation, item_number)
        if key in self.plans:
            report.error(
                f"Vara {item_number} kemur oftar en einu sinni fyrir í innlestrinum.", row.file, row.row
            )
            self.reject_item(row)
            return

        plan = _ItemPlan(organisation=organisation, item_number=item_number, source=row)
        plan.fields = {
            name: value for name, value in cleaned.items() if name not in _ITEM_NON_COLUMNS
        }
        plan.fields["item_number"] = item_number
        plan.fields["organisation"] = organisation or None
        if "history_end_date" in cleaned:
            plan.history_end_date = cleaned["history_end_date"]
            plan.history_end_explicit = True

        existing = self.db_items.get(key, [])
        if len(existing) > 1:
            report.error(
                f"Fleiri en ein vara með númerið {item_number} er til undir þessu fyrirtæki í grunninum.",
                row.file, row.row,
            )
            self.reject_item(row)
            return
        if existing:
            plan.existing_id = int(existing[0]["id"])
            plan.existing_description = existing[0].get("description")
        else:
            for name in ("del_time", "buy_freq"):
                if name not in cleaned:
                    report.error(f"{name} vantar (nauðsynlegt fyrir nýja vöru {item_number}).", row.file, row.row)
            other_orgs = sorted({org for org in self.db_orgs_by_number.get(key[1], []) if org})
            if other_orgs:
                report.warn(
                    f"Vörunúmer {item_number} er þegar til undir {', '.join(other_orgs)}. Hér verður til ný vara "
                    f"{'undir ' + organisation if organisation else 'án fyrirtækis'}; settu rétt fyrirtæki ef "
                    "ætlunin var að uppfæra.",
                    row.file, row.row,
                )
            if "stock_level" not in cleaned:
                plan.fields["stock_level"] = 0
                report.warn(f"Vara {item_number}: stock_level vantar, sett 0.", row.file, row.row)

        file_id = cleaned.get("id")
        if file_id:
            if file_id in self.by_file_id:
                report.error(f"id {file_id} er notað á fleiri en eina vöru.", row.file, row.row)
                self.reject_item(row)
                return
            plan.file_id = file_id
            self.by_file_id[file_id] = plan
        self.plans[key] = plan
        self.uploaded_by_number.setdefault(key[1], []).append(plan)

    # -- rows that point at an item --------------------------------------

    def resolve(self, row: _Row, cleaned: dict[str, Any]) -> _ItemPlan | None:
        item_id = cleaned.get("item_id")
        if item_id and item_id in self.by_file_id:
            return self.by_file_id[item_id]
        number = cleaned.get("item_number") or item_id
        number_key = number.casefold()
        if number_key in self.rejected or (item_id and item_id.casefold() in self.rejected):
            return None
        row_org = cleaned.get("organisation")

        uploaded = self.uploaded_by_number.get(number_key, [])
        if row_org is not None:
            uploaded = [plan for plan in uploaded if plan.organisation.casefold() == row_org.casefold()]
        if len(uploaded) == 1:
            return uploaded[0]
        if len(uploaded) > 1:
            self.report.error(
                f"Vörunúmer {number} er til undir fleiri en einu fyrirtæki í innlestrinum; bættu organisation "
                "við línuna.",
                row.file, row.row,
            )
            return None

        organisation = row_org if row_org is not None else self.default_org
        key = _match_key(organisation, number)
        if key in self.plans:
            return self.plans[key]
        existing = self.db_items.get(key, [])
        if len(existing) == 1:
            plan = _ItemPlan(
                organisation=_norm_text(existing[0].get("organisation")),
                item_number=_norm_text(existing[0].get("item_number")),
                existing_id=int(existing[0]["id"]),
                existing_description=existing[0].get("description"),
            )
            self.plans[key] = plan
            return plan
        if len(existing) > 1:
            self.report.error(
                f"Fleiri en ein vara með númerið {number} er til undir þessu fyrirtæki í grunninum.",
                row.file, row.row,
            )
            return None
        miss = self.missing.get((row.file, number_key, organisation.casefold()))
        if miss is not None:
            miss[1] += 1
            return None
        other_orgs = sorted({org for org in self.db_orgs_by_number.get(number_key, []) if org})
        where = f" undir {organisation}" if organisation else ""
        hint = (
            f" Hún er til undir {', '.join(other_orgs)}; settu það í reitinn Fyrirtæki."
            if other_orgs
            else " Bættu vöruskrá með þessari vöru við innlesturinn."
        )
        self.missing[(row.file, number_key, organisation.casefold())] = [
            row.row, 1, f"Vara {number} er hvorki í vöruskrá í innlestrinum né í grunninum{where}.{hint}",
        ]
        return None

    def add_sales(self, rows: list[tuple[_Row, dict[str, Any]]]) -> None:
        duplicates: dict[str, int] = {}
        fractional: dict[str, int] = {}
        for row, cleaned in rows:
            plan = self.resolve(row, cleaned)
            if plan is None:
                continue
            if plan.sales is None:
                plan.sales = {}
            qty = cleaned["actual_sale"]
            if not float(qty).is_integer():
                fractional[row.file] = fractional.get(row.file, 0) + 1
            entry = plan.sales.get(cleaned["day"])
            if entry is None:
                plan.sales[cleaned["day"]] = [qty, cleaned.get("stock_level")]
            else:
                duplicates[row.file] = duplicates.get(row.file, 0) + 1
                entry[0] += qty
                if cleaned.get("stock_level") is not None:
                    entry[1] = cleaned["stock_level"]
        for file, count in duplicates.items():
            self.report.warn(
                _count(count, "lína er", "línur eru")
                + " á degi sem kom áður fyrir hjá sömu vöru; magnið var lagt saman.",
                file,
            )
        for file, count in fractional.items():
            self.report.warn(
                _count(count, "sölulína er", "sölulínur eru")
                + " með aukastöfum; magn er vistað sem heil tala og verður námundað.",
                file,
            )

    def add_on_order(self, rows: list[tuple[_Row, dict[str, Any]]]) -> None:
        for row, cleaned in rows:
            plan = self.resolve(row, cleaned)
            if plan is None:
                continue
            if plan.on_order is None:
                plan.on_order = []
            plan.on_order.append(cleaned)

    def add_stock(self, rows: list[tuple[_Row, dict[str, Any]]]) -> None:
        duplicates: dict[str, int] = {}
        for row, cleaned in rows:
            plan = self.resolve(row, cleaned)
            if plan is None:
                continue
            if plan.stock is None:
                plan.stock = {}
            if cleaned["stock_date"] in plan.stock:
                duplicates[row.file] = duplicates.get(row.file, 0) + 1
            plan.stock[cleaned["stock_date"]] = cleaned["stock_qty"]
        for file, count in duplicates.items():
            self.report.warn(
                _count(count, "birgðalína er", "birgðalínur eru")
                + " á degi sem kom áður fyrir hjá sömu vöru; síðasta gildið gildir.",
                file,
            )

    # -- history end ------------------------------------------------------

    def finish(self) -> None:
        for (file, _, _), (first_row, count, message) in self.missing.items():
            if count > 1:
                message += f" ({_count(count, 'lína', 'línur')}.)"
            self.report.error(message, file, first_row)
        monthly = 0
        for plan in self.plans.values():
            label = f"Vara {plan.item_number}"
            source = plan.source
            file, row = (source.file, source.row) if source else (None, None)
            if plan.sales:
                days = sorted(plan.sales)
                last_day = days[-1]
                plan.monthly_history = len(days) >= 2 and all(day.day == 1 for day in days)
                monthly += plan.monthly_history
                if plan.history_end_explicit:
                    if plan.history_end_date < last_day:
                        self.report.error(
                            f"{label}: history_end_date ({plan.history_end_date}) er á undan síðasta degi "
                            f"sölusögunnar ({last_day}).",
                            file, row,
                        )
                else:
                    plan.history_end_date = _month_end(last_day) if plan.monthly_history else last_day
            elif plan.existing_id is None:
                self.report.warn(
                    f"{label} er ný en engin sölusaga fylgir; spá og hermun virka ekki fyrr en saga er lesin inn.",
                    file, row,
                )
        if monthly:
            self.report.warn(
                _count(monthly, "vara er", "vörur eru")
                + " með mánaðarlega sölusögu. Spá notar hana beint, en hermun fær alla sölu mánaðarins á 1. degi "
                "hans; dagleg saga gefur raunhæfari hermun."
            )


def _plan_upload(
    conn: MySQLConnection,
    files: list[dict[str, str]],
    default_organisation: str,
    report: _Report,
) -> tuple[_Planner, list[dict[str, Any]]]:
    sections: list[tuple[str, str, list[_Row]]] = []
    file_summaries: list[dict[str, Any]] = []
    for entry in files:
        name = str(entry.get("name") or "skrá")
        parsed = _parse_file(name, str(entry.get("content") or ""), report)
        for kind, rows in parsed:
            sections.append((name, kind, rows))
            unknown = sorted({key for row in rows for key in row.values} - _known_keys(kind))
            if unknown:
                report.warn("Óþekktir dálkar sem eru ekki lesnir: " + ", ".join(unknown) + ".", name)
        file_summaries.append({
            "name": name,
            "sections": [
                {"kind": kind, "title": _SPEC_BY_KIND[kind]["title"], "rows": len(rows)}
                for kind, rows in parsed
            ],
        })

    planner = _Planner(conn, default_organisation, report)
    cleaned_by_kind: dict[str, list[tuple[_Row, dict[str, Any]]]] = {
        KIND_ITEMS: [], KIND_SALES: [], KIND_ON_ORDER: [], KIND_STOCK: [],
    }
    for _, kind, rows in sections:
        for row in rows:
            cleaned = _clean_row(kind, row, report)
            if cleaned is not None:
                cleaned_by_kind[kind].append((row, cleaned))
            elif kind == KIND_ITEMS:
                planner.reject_item(row)

    for row, cleaned in cleaned_by_kind[KIND_ITEMS]:
        planner.add_item(row, cleaned)
    planner.add_sales(cleaned_by_kind[KIND_SALES])
    planner.add_on_order(cleaned_by_kind[KIND_ON_ORDER])
    planner.add_stock(cleaned_by_kind[KIND_STOCK])
    planner.finish()
    if not planner.plans and not report.error_count:
        report.error("Engar línur fundust í skránum.")
    return planner, file_summaries


def _insert_many(cursor: Any, sql: str, rows: list[tuple[Any, ...]]) -> None:
    for start in range(0, len(rows), INSERT_CHUNK):
        cursor.executemany(sql, rows[start:start + INSERT_CHUNK])


def _apply(conn: MySQLConnection, plans: list[_ItemPlan]) -> None:
    item_columns = {column.name for column in db.get_columns(conn, "items")}
    history_columns = {column.name for column in db.get_columns(conn, "item_histories")}
    with_history_stock = "stock_level" in history_columns
    try:
        with conn.cursor() as cursor:
            for plan in plans:
                fields = {name: value for name, value in plan.fields.items() if name in item_columns}
                if plan.existing_id is None:
                    columns = list(fields)
                    cursor.execute(
                        f"INSERT INTO `items` ({', '.join(db.quote_ident(c) for c in columns)}) "
                        f"VALUES ({', '.join(['%s'] * len(columns))})",
                        tuple(fields[c] for c in columns),
                    )
                    plan.new_id = int(cursor.lastrowid)
                elif plan.source is not None:
                    # The identifying columns matched already; leave them as stored.
                    columns = [name for name in fields if name not in ("item_number", "organisation")]
                    assignments = []
                    params: list[Any] = []
                    # Compare against the stored frequency before this update overwrites it.
                    if (
                        "buy_freq" in columns
                        and "purch_sugg_creation_date" in item_columns
                        and "purch_sugg_creation_date" not in columns
                    ):
                        assignments.append(
                            "`purch_sugg_creation_date` = IF(`buy_freq` <=> %s, `purch_sugg_creation_date`, NULL)"
                        )
                        params.append(fields["buy_freq"])
                    for name in columns:
                        assignments.append(f"{db.quote_ident(name)} = %s")
                        params.append(fields[name])
                    if assignments:
                        cursor.execute(
                            f"UPDATE `items` SET {', '.join(assignments)} WHERE `id` = %s",
                            tuple(params) + (plan.existing_id,),
                        )
                item_id = plan.existing_id if plan.existing_id is not None else plan.new_id

                if plan.sales is not None:
                    cursor.execute("DELETE FROM `item_histories` WHERE `item_id` = %s", (item_id,))
                    if with_history_stock:
                        _insert_many(
                            cursor,
                            "INSERT INTO `item_histories` (`item_id`, `consumption_date`, `qty`, `stock_level`) "
                            "VALUES (%s, %s, %s, %s)",
                            [
                                (item_id, day, _round_half_away(qty), stock)
                                for day, (qty, stock) in sorted(plan.sales.items())
                            ],
                        )
                    else:
                        _insert_many(
                            cursor,
                            "INSERT INTO `item_histories` (`item_id`, `consumption_date`, `qty`) VALUES (%s, %s, %s)",
                            [
                                (item_id, day, _round_half_away(qty))
                                for day, (qty, _) in sorted(plan.sales.items())
                            ],
                        )

                if plan.on_order is not None:
                    cursor.execute("DELETE FROM `on_order` WHERE `item_id` = %s", (item_id,))
                    _insert_many(
                        cursor,
                        "INSERT INTO `on_order` (`item_id`, `item_number`, `warehouse_name`, `est_deliv_qty`, "
                        "`est_deliv_date`) VALUES (%s, %s, %s, %s, %s)",
                        [
                            (item_id, plan.item_number, order.get("warehouse_name"),
                             order["est_deliv_qty"], order["est_deliv_date"])
                            for order in plan.on_order
                        ],
                    )

                if plan.stock is not None:
                    cursor.execute("DELETE FROM `stock_history` WHERE `item_id` = %s", (item_id,))
                    _insert_many(
                        cursor,
                        "INSERT INTO `stock_history` (`item_id`, `stock_date`, `stock_qty`) VALUES (%s, %s, %s)",
                        [(item_id, day, qty) for day, qty in sorted(plan.stock.items())],
                    )

                # The BC grid only lists items that have a row here; org_latest_date is where
                # forecast and simulation start.
                cursor.execute("SELECT 1 FROM `bc_app_dev_items` WHERE `item_id` = %s", (item_id,))
                listed = bool(cursor.fetchall())
                if listed:
                    if plan.history_end_date is not None:
                        cursor.execute(
                            "UPDATE `bc_app_dev_items` SET `org_latest_date` = %s WHERE `item_id` = %s",
                            (plan.history_end_date, item_id),
                        )
                else:
                    end_date = plan.history_end_date
                    if end_date is None:
                        cursor.execute(
                            "SELECT MAX(`consumption_date`) FROM `item_histories` WHERE `item_id` = %s", (item_id,)
                        )
                        found = cursor.fetchall()
                        end_date = found[0][0] if found else None
                    cursor.execute(
                        "INSERT INTO `bc_app_dev_items` (`item_id`, `organisation`, `pick_rule`, `org_latest_date`) "
                        "VALUES (%s, %s, %s, %s)",
                        (item_id, plan.organisation or None, "import", end_date),
                    )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _item_summary(plan: _ItemPlan, existing_counts: dict[str, dict[int, int]]) -> dict[str, Any]:
    days = sorted(plan.sales) if plan.sales else []

    def replaced(table: str, supplied: Any) -> int | None:
        if supplied is None or plan.existing_id is None:
            return None
        return existing_counts[table].get(plan.existing_id, 0)

    return {
        "item_number": plan.item_number,
        "organisation": plan.organisation,
        "description": plan.fields.get("description") or plan.existing_description,
        "action": plan.action,
        "item_id": plan.existing_id if plan.existing_id is not None else plan.new_id,
        "updated_fields": (
            sorted(name for name in plan.fields if name not in ("item_number", "organisation"))
            if plan.action == "update" else []
        ),
        "history_rows": len(days) if plan.sales is not None else None,
        "history_from": days[0].isoformat() if days else None,
        "history_to": days[-1].isoformat() if days else None,
        "history_replaces": replaced("item_histories", plan.sales),
        "history_end_date": plan.history_end_date.isoformat() if plan.history_end_date else None,
        "monthly_history": plan.monthly_history,
        "on_order_rows": len(plan.on_order) if plan.on_order is not None else None,
        "on_order_replaces": replaced("on_order", plan.on_order),
        "stock_history_rows": len(plan.stock) if plan.stock is not None else None,
        "stock_history_replaces": replaced("stock_history", plan.stock),
    }


def run_import(
    conn: MySQLConnection,
    files: list[dict[str, str]],
    *,
    organisation: str = "",
    dry_run: bool = True,
) -> dict[str, Any]:
    """Validate the files and, unless ``dry_run``, write them. Returns the report either way."""
    for table in ("items", "item_histories", "on_order", "stock_history", "bc_app_dev_items"):
        if not db._table_exists(conn, table):
            raise ImportRefused(f"Table {table} is missing in this database")

    report = _Report()
    planner, file_summaries = _plan_upload(conn, files, organisation, report)
    plans = list(planner.plans.values())
    ok = report.error_count == 0

    existing_ids = [plan.existing_id for plan in plans if plan.existing_id is not None]
    existing_counts = {
        table: _counts_by_item(conn, table, existing_ids)
        for table in ("item_histories", "on_order", "stock_history")
    }

    written = False
    if ok and not dry_run:
        _apply(conn, plans)
        written = True

    totals = {
        "create": sum(1 for plan in plans if plan.action == "create"),
        "update": sum(1 for plan in plans if plan.action == "update"),
        "data_only": sum(1 for plan in plans if plan.action == "data_only"),
        "history_rows": sum(len(plan.sales) for plan in plans if plan.sales is not None),
        "on_order_rows": sum(len(plan.on_order) for plan in plans if plan.on_order is not None),
        "stock_history_rows": sum(len(plan.stock) for plan in plans if plan.stock is not None),
    }
    return {
        "ok": ok,
        "dry_run": dry_run,
        "written": written,
        "files": file_summaries,
        "errors": report.errors,
        "error_count": report.error_count,
        "warnings": report.warnings,
        "warning_count": report.warning_count,
        "items": [_item_summary(plan, existing_counts) for plan in plans[:MAX_PREVIEW_ITEMS]],
        "item_count": len(plans),
        "totals": totals,
    }


def import_spec(conn: MySQLConnection) -> dict[str, Any]:
    rows = db._get_rows(
        conn,
        "SELECT DISTINCT `organisation` FROM `items` "
        "WHERE `organisation` IS NOT NULL AND `organisation` <> '' ORDER BY `organisation`",
        (),
    )
    return {
        "kinds": SPEC,
        "organisations": [str(row["organisation"]) for row in rows],
    }
