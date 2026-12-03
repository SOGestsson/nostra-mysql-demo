/* M7 app - 1. Own sales per item and month  ->  ItemIdYearMonthSalesQty_goa.txt
   v2 (27 Oct 2026): unit-change safe.
   Problem: INVENTQTY is stored in the inventory unit valid at posting time. When Góa
   changed 118xxx Easter eggs from stk to Kassi(N) in Jan-Feb 2026, history up to 2025
   stayed in stk while 2026 is in boxes -> 2026 looked ~N times lower.
   Fix: rebuild quantity from QTY + SALESUNIT on each line and convert to the item's
   CURRENT inventory unit via item-specific conversions to stk:
       qty_inv = QTY * f(SALESUNIT->stk) / f(InvUnit->stk),  f(stk)=1
   Fallback to INVENTQTY when a needed conversion is missing.
   Own sales only, no samspil, no class/type filter. Only complete months. */
SET NOCOUNT ON;
DECLARE @DataArea nvarchar(4) = N'goa';
DECLARE @FromDate date = '2021-01-01';
DECLARE @ToDate   date = DATEFROMPARTS(YEAR(GETDATE()), MONTH(GETDATE()), 1);  -- exclusive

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
       CAST(SUM(q.Qty) AS decimal(18, 4)) AS SalesQty
FROM (
        SELECT t.ITEMID, YEAR(t.INVOICEDATE) AS Y, MONTH(t.INVOICEDATE) AS M,
               CASE
                 WHEN t.SALESUNIT = iu.UNITID THEN t.QTY
                 WHEN (t.SALESUNIT = N'stk' OR fs.FACTOR IS NOT NULL)
                  AND (iu.UNITID   = N'stk' OR fi.FACTOR IS NOT NULL)
                   THEN t.QTY * CASE WHEN t.SALESUNIT = N'stk' THEN 1 ELSE fs.FACTOR END
                              / CASE WHEN iu.UNITID   = N'stk' THEN 1 ELSE fi.FACTOR END
                 ELSE t.INVENTQTY
               END AS Qty
        FROM   CUSTINVOICETRANS t
        LEFT JOIN #InvUnit iu ON iu.ITEMID = t.ITEMID
        LEFT JOIN #ToStk  fs ON fs.ITEMID = t.ITEMID AND fs.UNITID = t.SALESUNIT
        LEFT JOIN #ToStk  fi ON fi.ITEMID = t.ITEMID AND fi.UNITID = iu.UNITID
        WHERE  t.DATAAREAID  = @DataArea
          AND  t.INVOICEDATE >= @FromDate
          AND  t.INVOICEDATE <  @ToDate
          AND  t.ITEMID <> ''
) q
GROUP BY q.ITEMID, q.Y, q.M
ORDER BY q.ITEMID, q.Y, q.M;
