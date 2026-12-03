"""Shared (per database) "count reserved qty in stock" checkboxes for catalog rows.

Keys are the same strings the frontend uses: item id ("123"), "line:<order_line_id>"
or "num:<item_number>". Unchecking keeps the row with checked = 0 so nothing is lost.
"""

from __future__ import annotations

from typing import Any, Iterable

from mysql.connector.connection import MySQLConnection

MAX_KEY_LENGTH = 191


def ensure_reserved_in_stock_table(conn: MySQLConnection) -> None:
    with conn.cursor() as cursor:
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS reserved_in_stock_keys (
                row_key VARCHAR(191) NOT NULL PRIMARY KEY,
                checked TINYINT(1) NOT NULL DEFAULT 1,
                source VARCHAR(32) NOT NULL DEFAULT 'toggle',
                updated_by INT NULL,
                updated_by_name VARCHAR(255) NULL,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                    ON UPDATE CURRENT_TIMESTAMP
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
            """
        )
    conn.commit()


def _clean_keys(keys: Iterable[Any]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in keys or []:
        key = str(raw).strip()
        if not key or len(key) > MAX_KEY_LENGTH or key in seen:
            continue
        seen.add(key)
        out.append(key)
    return out


def list_checked_keys(conn: MySQLConnection) -> list[str]:
    ensure_reserved_in_stock_table(conn)
    with conn.cursor() as cursor:
        cursor.execute("SELECT row_key FROM reserved_in_stock_keys WHERE checked = 1 ORDER BY row_key")
        return [str(row[0]) for row in cursor.fetchall()]


def set_keys_checked(
    conn: MySQLConnection,
    keys: Iterable[Any],
    checked: bool,
    *,
    user_id: int | None = None,
    user_name: str | None = None,
) -> int:
    clean = _clean_keys(keys)
    if not clean:
        return 0
    ensure_reserved_in_stock_table(conn)
    with conn.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO reserved_in_stock_keys (row_key, checked, source, updated_by, updated_by_name)
            VALUES (%s, %s, 'toggle', %s, %s)
            ON DUPLICATE KEY UPDATE
                checked = VALUES(checked),
                source = 'toggle',
                updated_by = VALUES(updated_by),
                updated_by_name = VALUES(updated_by_name)
            """,
            [(key, 1 if checked else 0, user_id, user_name) for key in clean],
        )
    conn.commit()
    return len(clean)


def merge_local_keys(
    conn: MySQLConnection,
    keys: Iterable[Any],
    *,
    user_id: int | None = None,
    user_name: str | None = None,
) -> int:
    """Add keys from a browser's old localStorage. Never unchecks and never overrides an existing row."""
    clean = _clean_keys(keys)
    if not clean:
        return 0
    ensure_reserved_in_stock_table(conn)
    with conn.cursor() as cursor:
        cursor.executemany(
            """
            INSERT IGNORE INTO reserved_in_stock_keys (row_key, checked, source, updated_by, updated_by_name)
            VALUES (%s, 1, 'local_migration', %s, %s)
            """,
            [(key, user_id, user_name) for key in clean],
        )
        inserted = int(cursor.rowcount or 0)
    conn.commit()
    return inserted
