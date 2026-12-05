#!/usr/bin/env python3
"""Give empty Goa forecast tables a single id key.

The table API can update and delete a row only when the table has one primary
key. These two tables are empty until a forecast is stored. Refuses every
database except goa, and refuses the rebuild if a table already has rows.
"""

from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS = pathlib.Path(__file__).resolve().parent
for path in (str(ROOT), str(SCRIPTS)):
    if path not in sys.path:
        sys.path.insert(0, path)

from reload_goa_extracts import DATABASE, connect
from app.m7_schema import CREATE_TABLES

TABLES = ("m7_forecast", "m7_forecast_override")


def main() -> int:
    if DATABASE != "goa":
        raise SystemExit("Refusing forecast key rebuild outside goa")
    conn = connect()
    try:
        with conn.cursor() as cursor:
            for name in TABLES:
                cursor.execute(f"SHOW COLUMNS FROM {name}")
                columns = {row[0] for row in cursor.fetchall()}
                if "id" in columns:
                    print(f"{name} already has id")
                    continue
                cursor.execute(f"SELECT COUNT(*) FROM {name}")
                count = cursor.fetchone()[0]
                if count:
                    raise SystemExit(f"{name} has {count} rows; not rebuilding")
                cursor.execute(f"DROP TABLE {name}")
                cursor.execute(CREATE_TABLES[name])
                print(f"{name} rebuilt with id")
            conn.commit()
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
