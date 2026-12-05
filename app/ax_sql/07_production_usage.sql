/* M7 app - 7. Production usage (raw materials / packaging consumed) per item and month
   -> ItemIdYearMonthProductionUsageQty_goa.txt   (separate series, NOT sales)
   INVENTTRANS of production BOM lines (REFERENCECATEGORY 8 = ProdLine), issued
   (STATUSISSUE 1 = Sold/ended, 2 = Deducted), dated by DATEPHYSICAL. Positive = consumed.

   v2 (3 Nov 2026): unit-change safe, same idea as 01_sales.sql.
   INVENTTRANS.QTY is in the inventory unit valid AT POSTING TIME and has no unit column.
   The production BOM line (PRODBOM) has its own unit (UNITID) plus QTYBOMCALC (BOM unit)
   and QTYINVENTCALC (inventory unit at the time), so per line:
       qty_bom = -QTY * QTYBOMCALC / QTYINVENTCALC              (in the BOM line's unit)
       qty     = qty_bom * f(BOM unit -> stk) / f(current inv unit -> stk),  f(stk) = 1
   When the BOM unit IS the current inventory unit, qty = qty_bom.
   Fallback to -QTY when no PRODBOM line or a needed item-specific stk conversion is missing
   (e.g. g/kg items use standard conversions -> fallback, correct as long as unit unchanged).
   Check a few items against the old file (07_production_usage_old_unitbug.sql) before trusting it. */
SET NOCOUNT ON;
DECLARE @DataArea nvarchar(4) = N'goa';
DECLARE @FromDate date = '2021-01-01';
DECLARE @ToDate   date = DATEFROMPARTS(YEAR(GETDATE()), MONTH(GETDATE()), 1);

/* item-specific factor unit -> stk (both directions in the table are used) */
IF OBJECT_ID('tempdb..#ToStk') IS NOT NULL DROP TABLE #ToStk;
SELECT ITEMID, UNITID, FACTOR
INTO   #ToStk
FROM (
    SELECT x.ITEMID, x.UNITID, x.FACTOR,
           ROW_NUMBER() OVER (PARTITION BY x.ITEMID, x.UNITID ORDER BY x.Pri) AS rn
    FROM (
        SELECT it.ITEMID, uf.SYMBOL AS UNITID, c.FACTOR AS FACTOR, 1 AS Pri
        FROM   UNITOFMEASURECONVERSION c
        JOIN   INVENTTABLE it  ON it.PRODUCT = c.PRODUCT AND it.DATAAREAID = @DataArea
        JOIN   UNITOFMEASURE uf ON uf.RECID = c.FROMUNITOFMEASURE
        JOIN   UNITOFMEASURE ut ON ut.RECID = c.TOUNITOFMEASURE
        WHERE  ut.SYMBOL = N'stk' AND c.FACTOR > 0
        UNION ALL
        SELECT it.ITEMID, ut.SYMBOL, 1.0 / c.FACTOR, 2
        FROM   UNITOFMEASURECONVERSION c
        JOIN   INVENTTABLE it  ON it.PRODUCT = c.PRODUCT AND it.DATAAREAID = @DataArea
        JOIN   UNITOFMEASURE uf ON uf.RECID = c.FROMUNITOFMEASURE
        JOIN   UNITOFMEASURE ut ON ut.RECID = c.TOUNITOFMEASURE
        WHERE  uf.SYMBOL = N'stk' AND c.FACTOR > 0
    ) x
) y
WHERE rn = 1;

/* current inventory unit */
IF OBJECT_ID('tempdb..#InvUnit') IS NOT NULL DROP TABLE #InvUnit;
SELECT m.ITEMID, m.UNITID
INTO   #InvUnit
FROM   INVENTTABLEMODULE m
WHERE  m.DATAAREAID = @DataArea AND m.MODULETYPE = 0;     -- 0 = Inventory

SELECT q.ITEMID AS ItemId,
       q.Y AS [Year],
       q.M AS [Month],
       CAST(SUM(q.Qty) AS decimal(18, 4)) AS ProductionUsageQty
FROM (
        SELECT t.ITEMID, YEAR(t.DATEPHYSICAL) AS Y, MONTH(t.DATEPHYSICAL) AS M,
               CASE
                 WHEN b.RECID IS NULL OR b.QTYINVENTCALC = 0 OR b.QTYBOMCALC = 0
                   THEN -t.QTY
                 WHEN b.UNITID = iu.UNITID
                   THEN -t.QTY * b.QTYBOMCALC / b.QTYINVENTCALC
                 WHEN (b.UNITID  = N'stk' OR fb.FACTOR IS NOT NULL)
                  AND (iu.UNITID = N'stk' OR fi.FACTOR IS NOT NULL)
                   THEN -t.QTY * b.QTYBOMCALC / b.QTYINVENTCALC
                        * CASE WHEN b.UNITID  = N'stk' THEN 1 ELSE fb.FACTOR END
                        / CASE WHEN iu.UNITID = N'stk' THEN 1 ELSE fi.FACTOR END
                 ELSE -t.QTY
               END AS Qty
        FROM   INVENTTRANS t
        JOIN   INVENTTRANSORIGIN o ON o.RECID = t.INVENTTRANSORIGIN
        LEFT JOIN PRODBOM b  ON b.INVENTTRANSID = o.INVENTTRANSID AND b.DATAAREAID = t.DATAAREAID
        LEFT JOIN #InvUnit iu ON iu.ITEMID = t.ITEMID
        LEFT JOIN #ToStk  fb ON fb.ITEMID = t.ITEMID AND fb.UNITID = b.UNITID
        LEFT JOIN #ToStk  fi ON fi.ITEMID = t.ITEMID AND fi.UNITID = iu.UNITID
        WHERE  t.DATAAREAID = @DataArea
          AND  o.REFERENCECATEGORY = 8
          AND  t.STATUSISSUE IN (1, 2)
          AND  t.DATEPHYSICAL >= @FromDate
          AND  t.DATEPHYSICAL <  @ToDate
) q
GROUP BY q.ITEMID, q.Y, q.M
ORDER BY q.ITEMID, q.Y, q.M;
