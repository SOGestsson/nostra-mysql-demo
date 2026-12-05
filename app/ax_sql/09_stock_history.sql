/* M7 app - 9. Stock history per WEEK, one year back  ->  StockHistory_goa.txt   (5 Nov 2026)
   One row per item and week (week starts Monday, WeekEnd = Sunday or today for the current week):
     StockEndOfWeek, MinStock (lowest end-of-day stock in the week), DaysZeroOrBelow (stockout days),
     InQty / OutQty (physical receipts / issues in the week, OutQty positive).
   Daily stock is calculated internally and only aggregated to weeks in the output.
   AX 2012 stores no stock history, so it is rebuilt BACKWARDS from today's physical stock:
       Stock(end of day d) = PhysicalInventory now - SUM(physical movements dated after d)
   Physical movements = INVENTTRANS that make up INVENTSUM.PHYSICALINVENT:
       receipts purchased/received/registered (STATUSRECEIPT 1,2,3), issues sold/deducted/picked (STATUSISSUE 1,2,3)
       dated by DATEPHYSICAL, or DATESTATUS when no physical date (registered / picked).
   All warehouses together, item level. Quantity in the item's CURRENT inventory unit.
   Unit change safe: items whose inventory unit changed (detected from sales lines, as in 06_stock LOG)
   get transactions up to the last old-unit sale converted with StkOld / StkNow.
   Only items with stock or movement in the period. Negative stock in the past = sign of
   stale transactions or an unhandled unit change -> check that item. */
SET NOCOUNT ON;
DECLARE @DataArea nvarchar(4) = N'goa';
DECLARE @Today    date = CAST(GETDATE() AS date);
DECLARE @From     date = DATEADD(year, -1, @Today);

/* ---------- unit-change detection (same as 06_stock LOG) ---------- */
IF OBJECT_ID('tempdb..#ToStk') IS NOT NULL DROP TABLE #ToStk;
SELECT ITEMID, UNITID, FACTOR INTO #ToStk
FROM (
    SELECT x.*, ROW_NUMBER() OVER (PARTITION BY x.ITEMID, x.UNITID ORDER BY x.Pri) rn
    FROM (
        SELECT it.ITEMID, uf.SYMBOL UNITID, c.FACTOR, 1 Pri
        FROM UNITOFMEASURECONVERSION c
        JOIN INVENTTABLE it ON it.PRODUCT = c.PRODUCT AND it.DATAAREAID = @DataArea
        JOIN UNITOFMEASURE uf ON uf.RECID = c.FROMUNITOFMEASURE
        JOIN UNITOFMEASURE ut ON ut.RECID = c.TOUNITOFMEASURE
        WHERE ut.SYMBOL = N'stk' AND c.FACTOR > 0
        UNION ALL
        SELECT it.ITEMID, ut.SYMBOL, 1.0 / c.FACTOR, 2
        FROM UNITOFMEASURECONVERSION c
        JOIN INVENTTABLE it ON it.PRODUCT = c.PRODUCT AND it.DATAAREAID = @DataArea
        JOIN UNITOFMEASURE uf ON uf.RECID = c.FROMUNITOFMEASURE
        JOIN UNITOFMEASURE ut ON ut.RECID = c.TOUNITOFMEASURE
        WHERE uf.SYMBOL = N'stk' AND c.FACTOR > 0
    ) x
) y WHERE rn = 1;

IF OBJECT_ID('tempdb..#Now') IS NOT NULL DROP TABLE #Now;
SELECT m.ITEMID, CASE WHEN m.UNITID = N'stk' THEN 1.0 ELSE f.FACTOR END AS StkNow
INTO   #Now
FROM   INVENTTABLEMODULE m
LEFT JOIN #ToStk f ON f.ITEMID = m.ITEMID AND f.UNITID = m.UNITID
WHERE  m.DATAAREAID = @DataArea AND m.MODULETYPE = 0;

IF OBJECT_ID('tempdb..#Chg') IS NOT NULL DROP TABLE #Chg;
SELECT g.ITEMID,
       MAX(CASE WHEN ABS(g.StkThen / g.StkNow - 1) > 0.05 THEN g.D END)               AS LastOldUnitSale,
       AVG(CASE WHEN ABS(g.StkThen / g.StkNow - 1) > 0.05 THEN g.StkThen END) / MAX(g.StkNow) AS OldToNow
INTO   #Chg
FROM (
    SELECT t.ITEMID, CAST(t.INVOICEDATE AS date) AS D, n.StkNow,
           t.QTY * CASE WHEN t.SALESUNIT = N'stk' THEN 1.0 ELSE fs.FACTOR END / t.INVENTQTY AS StkThen
    FROM   CUSTINVOICETRANS t
    JOIN   #Now n ON n.ITEMID = t.ITEMID AND n.StkNow IS NOT NULL
    LEFT JOIN #ToStk fs ON fs.ITEMID = t.ITEMID AND fs.UNITID = t.SALESUNIT
    WHERE  t.DATAAREAID = @DataArea AND t.INVOICEDATE >= DATEADD(year, -2, @Today)
      AND  t.INVENTQTY <> 0 AND t.QTY <> 0
      AND  (t.SALESUNIT = N'stk' OR fs.FACTOR IS NOT NULL)
) g
GROUP BY g.ITEMID
HAVING MAX(CASE WHEN ABS(g.StkThen / g.StkNow - 1) > 0.05 THEN 1 ELSE 0 END) = 1;

/* ---------- current physical stock ---------- */
IF OBJECT_ID('tempdb..#OnHand') IS NOT NULL DROP TABLE #OnHand;
SELECT s.ITEMID, SUM(s.PHYSICALINVENT) AS Qty
INTO   #OnHand
FROM   INVENTSUM s
WHERE  s.DATAAREAID = @DataArea
GROUP BY s.ITEMID;

/* ---------- physical movements per item and day (after @From) ---------- */
IF OBJECT_ID('tempdb..#Mov') IS NOT NULL DROP TABLE #Mov;
SELECT x.ITEMID, x.D,
       SUM(CASE WHEN x.Q > 0 THEN x.Q ELSE 0 END)  AS InQty,
       SUM(CASE WHEN x.Q < 0 THEN -x.Q ELSE 0 END) AS OutQty,
       SUM(x.Q) AS Net
INTO   #Mov
FROM (
    SELECT t.ITEMID, d.D,
           t.QTY * CASE WHEN c.ITEMID IS NOT NULL AND d.D <= c.LastOldUnitSale THEN c.OldToNow ELSE 1 END AS Q
    FROM   INVENTTRANS t
    CROSS APPLY (SELECT CAST(CASE WHEN t.DATEPHYSICAL > '1901-01-01' THEN t.DATEPHYSICAL ELSE t.DATESTATUS END AS date) AS D) d
    LEFT JOIN #Chg c ON c.ITEMID = t.ITEMID
    WHERE  t.DATAAREAID = @DataArea
      AND  (t.STATUSRECEIPT IN (1, 2, 3) OR t.STATUSISSUE IN (1, 2, 3))
      AND  t.QTY <> 0
) x
WHERE  x.D > @From
GROUP BY x.ITEMID, x.D;

/* ---------- items and day grid ---------- */
IF OBJECT_ID('tempdb..#Items') IS NOT NULL DROP TABLE #Items;
SELECT ITEMID INTO #Items FROM #OnHand WHERE Qty <> 0
UNION SELECT ITEMID FROM #Mov;

IF OBJECT_ID('tempdb..#Days') IS NOT NULL DROP TABLE #Days;
SELECT TOP (DATEDIFF(day, @From, @Today) + 1)
       DATEADD(day, ROW_NUMBER() OVER (ORDER BY (SELECT NULL)) - 1, @From) AS D
INTO   #Days FROM sys.all_objects a CROSS JOIN sys.all_objects b;

/* Stock(d) = OnHand now - SUM(Net over days > d) ; movements dated in the future are counted as after today */
IF OBJECT_ID('tempdb..#H') IS NOT NULL DROP TABLE #H;
SELECT i.ITEMID, dd.D,
       ISNULL(m.InQty, 0) AS InQty, ISNULL(m.OutQty, 0) AS OutQty,
       ISNULL(o.Qty, 0)
       - ISNULL(fut.Net, 0)
       - (SUM(ISNULL(m.Net, 0)) OVER (PARTITION BY i.ITEMID ORDER BY dd.D DESC ROWS UNBOUNDED PRECEDING) - ISNULL(m.Net, 0)) AS Stock
INTO   #H
FROM   #Items i
CROSS JOIN #Days dd
LEFT JOIN #Mov m    ON m.ITEMID = i.ITEMID AND m.D = dd.D
LEFT JOIN #OnHand o ON o.ITEMID = i.ITEMID
OUTER APPLY (SELECT SUM(f.Net) AS Net FROM #Mov f WHERE f.ITEMID = i.ITEMID AND f.D > @Today) fut;

/* ---------- aggregate to weeks (Monday-Sunday, independent of DATEFIRST) ---------- */
IF OBJECT_ID('tempdb..#W') IS NOT NULL DROP TABLE #W;
SELECT h.ITEMID, w.WeekStart,
       MAX(h.D) AS WeekEnd,
       MIN(h.Stock) AS MinStock,
       SUM(CASE WHEN h.Stock <= 0 THEN 1 ELSE 0 END) AS DaysZeroOrBelow,
       SUM(h.InQty) AS InQty, SUM(h.OutQty) AS OutQty
INTO   #W
FROM   #H h
CROSS APPLY (SELECT DATEADD(day, -((DATEDIFF(day, '19000101', h.D)) % 7), h.D) AS WeekStart) w   -- 1900-01-01 was a Monday
GROUP BY h.ITEMID, w.WeekStart;

SELECT w.ITEMID AS ItemId,
       w.WeekStart,
       w.WeekEnd,
       CAST(e.Stock AS decimal(18, 4)) AS StockEndOfWeek,
       CAST(w.MinStock AS decimal(18, 4)) AS MinStock,
       w.DaysZeroOrBelow,
       CAST(w.InQty AS decimal(18, 4)) AS InQty,
       CAST(w.OutQty AS decimal(18, 4)) AS OutQty
FROM   #W w
JOIN   #H e ON e.ITEMID = w.ITEMID AND e.D = w.WeekEnd
ORDER BY w.ITEMID, w.WeekStart;
