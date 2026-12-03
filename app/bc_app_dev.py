"""~100 demo items (goa / noi / ferr) for bc_app_dev catalog page."""

from __future__ import annotations

from typing import Any

from mysql.connector.connection import MySQLConnection

# Same rules as hand-tuned SQL: anchor per org, ref_year = full calendar year before anchor if month < 12.
REFRESH_SELECT_SQL = """
INSERT INTO bc_app_dev_items (item_id, organisation, pick_rank, ref_year, pick_rule, org_latest_date)
WITH org_map AS (
  SELECT
    i.id AS item_id,
    CASE LOWER(TRIM(i.organisation))
      WHEN 'goa'   THEN 'goa'
      WHEN 'noi'   THEN 'noi'
      WHEN 'ferr'  THEN 'ferro'
      WHEN 'ferro' THEN 'ferro'
      ELSE NULL
    END AS organisation
  FROM items i
  WHERE LOWER(TRIM(i.organisation)) IN ('goa', 'noi', 'ferr', 'ferro')
),
org_anchor AS (
  SELECT
    om.organisation,
    MAX(h.consumption_date) AS latest_date
  FROM item_histories h
  INNER JOIN org_map om ON om.item_id = h.item_id
  WHERE h.consumption_date IS NOT NULL
  GROUP BY om.organisation
),
org_ref AS (
  SELECT
    organisation,
    latest_date,
    YEAR(latest_date)
      - CASE WHEN MONTH(latest_date) < 12 THEN 1 ELSE 0 END AS ref_year
  FROM org_anchor
),
hist_month AS (
  SELECT
    h.item_id,
    om.organisation,
    YEAR(h.consumption_date)  AS yr,
    MONTH(h.consumption_date) AS mo,
    SUM(ABS(h.qty))           AS qty
  FROM item_histories h
  INNER JOIN org_map om ON om.item_id = h.item_id
  WHERE h.consumption_date IS NOT NULL
  GROUP BY h.item_id, om.organisation, YEAR(h.consumption_date), MONTH(h.consumption_date)
  HAVING SUM(ABS(h.qty)) > 0
),
goa_twelve AS (
  SELECT hm.item_id
  FROM hist_month hm
  INNER JOIN org_ref r ON r.organisation = 'goa'
  WHERE hm.organisation = 'goa' AND hm.yr = r.ref_year
  GROUP BY hm.item_id
  HAVING COUNT(DISTINCT hm.mo) = 12
),
noi_twelve AS (
  SELECT hm.item_id
  FROM hist_month hm
  INNER JOIN org_ref r ON r.organisation = 'noi'
  WHERE hm.organisation = 'noi' AND hm.yr = r.ref_year
  GROUP BY hm.item_id
  HAVING COUNT(DISTINCT hm.mo) = 12
),
goa_noi_sales AS (
  SELECT
    hm.item_id,
    hm.organisation,
    r.ref_year,
    SUM(hm.qty)      AS annual_qty,
    SUM(hm.qty) / 12 AS avg_monthly_qty
  FROM hist_month hm
  INNER JOIN org_ref r ON r.organisation = hm.organisation
  WHERE hm.organisation IN ('goa', 'noi')
    AND hm.yr = r.ref_year
    AND (
      (hm.organisation = 'goa' AND hm.item_id IN (SELECT item_id FROM goa_twelve))
      OR (hm.organisation = 'noi' AND hm.item_id IN (SELECT item_id FROM noi_twelve))
    )
  GROUP BY hm.item_id, hm.organisation, r.ref_year
),
goa_noi_picks AS (
  SELECT
    s.item_id,
    s.organisation,
    s.ref_year,
    ROW_NUMBER() OVER (
      PARTITION BY s.organisation
      ORDER BY s.avg_monthly_qty DESC, s.annual_qty DESC, s.item_id
    ) AS pick_rank,
    CONCAT(s.organisation, '_12mo_y', s.ref_year) AS pick_rule
  FROM goa_noi_sales s
),
goa_noi_final AS (
  SELECT item_id, organisation, ref_year, pick_rank, pick_rule
  FROM goa_noi_picks
  WHERE pick_rank <= 34
),
ferro_yearly AS (
  SELECT
    hm.item_id,
    hm.yr,
    COUNT(DISTINCT hm.mo) AS months_with_move
  FROM hist_month hm
  INNER JOIN org_ref r ON r.organisation = 'ferro'
  WHERE hm.organisation = 'ferro'
    AND hm.yr BETWEEN r.ref_year - 2 AND r.ref_year
  GROUP BY hm.item_id, hm.yr
  HAVING COUNT(DISTINCT hm.mo) >= 10
),
ferro_eligible AS (
  SELECT item_id
  FROM ferro_yearly
  GROUP BY item_id
  HAVING COUNT(DISTINCT yr) = 3
     AND MIN(months_with_move) >= 10
),
ferro_ranked AS (
  SELECT
    e.item_id,
    'ferro' AS organisation,
    r.ref_year,
    ROW_NUMBER() OVER (ORDER BY RAND()) AS pick_rank,
    CONCAT('ferro_random_y', r.ref_year - 2, '_', r.ref_year) AS pick_rule
  FROM ferro_eligible e
  CROSS JOIN org_ref r
  WHERE r.organisation = 'ferro'
),
ferro_final AS (
  SELECT item_id, organisation, ref_year, pick_rank, pick_rule
  FROM ferro_ranked
  WHERE pick_rank <= 32
),
all_picks AS (
  SELECT * FROM goa_noi_final
  UNION ALL
  SELECT * FROM ferro_final
),
item_last AS (
  SELECT h.item_id, MAX(h.consumption_date) AS last_date
  FROM item_histories h
  INNER JOIN all_picks p ON p.item_id = h.item_id
  WHERE h.consumption_date IS NOT NULL
  GROUP BY h.item_id
)
SELECT
  p.item_id,
  p.organisation,
  p.pick_rank,
  p.ref_year,
  p.pick_rule,
  -- Sim/forecast start where this item's own sales end (never after the org anchor).
  LEAST(r.latest_date, COALESCE(il.last_date, r.latest_date)) AS org_latest_date
FROM all_picks p
INNER JOIN org_ref r ON r.organisation = p.organisation
LEFT JOIN item_last il ON il.item_id = p.item_id
"""


def _migrate_bc_app_dev_org_latest_date(conn: MySQLConnection) -> None:
    with conn.cursor() as cursor:
        cursor.execute("SHOW COLUMNS FROM bc_app_dev_items LIKE 'org_latest_date'")
        if not cursor.fetchone():
            cursor.execute(
                "ALTER TABLE bc_app_dev_items "
                "ADD COLUMN org_latest_date DATE NULL DEFAULT NULL AFTER pick_rule"
            )
    conn.commit()


def ensure_bc_app_dev_items_table(conn: MySQLConnection) -> None:
    with conn.cursor() as cursor:
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS bc_app_dev_items (
                item_id INT NOT NULL PRIMARY KEY,
                organisation VARCHAR(32) NULL,
                pick_rank INT NULL,
                ref_year INT NULL,
                pick_rule VARCHAR(64) NULL,
                org_latest_date DATE NULL DEFAULT NULL,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                    ON UPDATE CURRENT_TIMESTAMP,
                KEY idx_bc_app_dev_org (organisation)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
            """
        )
    conn.commit()
    _migrate_bc_app_dev_org_latest_date(conn)


def refresh_bc_app_dev_items(conn: MySQLConnection) -> dict[str, Any]:
    ensure_bc_app_dev_items_table(conn)
    with conn.cursor() as cursor:
        cursor.execute("DELETE FROM bc_app_dev_items")
        cursor.execute(REFRESH_SELECT_SQL)
        inserted = int(cursor.rowcount or 0)
        cursor.execute(
            """
            SELECT organisation, COUNT(*) AS n
            FROM bc_app_dev_items
            GROUP BY organisation
            """
        )
        by_org = {str(row[0]): int(row[1]) for row in cursor.fetchall()}
    conn.commit()
    return {"inserted": inserted, "by_organisation": by_org}


BC_APP_DEV_ITEMS_FILTER = "items.id IN (SELECT item_id FROM bc_app_dev_items)"