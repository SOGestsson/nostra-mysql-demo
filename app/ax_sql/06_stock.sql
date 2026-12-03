/* M7 app - 6. Stock, same columns as currentstock_goa.txt (inventory unit, all warehouses)
   NB AX meaning:  ORDERED = "Pantað alls"  = INCOMING open supply (purchase + production orders)
                   ONORDER = "Í pöntun"     = OUTGOING open demand (open sales orders, BOM lines)
   So "quantity on order" for purchasing is ORDERED, not ONORDER.

   Unit: INVENTSUM is in the item's CURRENT inventory unit as far as AX knows, and it is the
   same figure AX master planning uses, so the FILE output is kept as AX's own number.
   BUT if the inventory unit was changed while there was stock or open orders (e.g. 118xxx
   stk -> Kassi(N) in 2026), INVENTSUM is a sum of old-unit and new-unit transactions.
   @Mode = 'LOG' (3 Nov 2026) lists items whose inventory unit changed (detected from sales
   lines: stk per inventory unit = QTY * f(SALESUNIT->stk) / INVENTQTY) and shows physical
   stock split before/after the change, with a converted figure.
   If a stock count was posted after the change, AX is already right -> ignore the converted
   figure. If not, correct the stock in AX (counting journal), not in this export. */
SET NOCOUNT ON;
DECLARE @Mode     varchar(10) = 'FILE';         -- 'FILE' or 'LOG'
DECLARE @DataArea nvarchar(4) = N'goa';

IF @Mode = 'LOG'
BEGIN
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

    /* stk per CURRENT inventory unit */
    IF OBJECT_ID('tempdb..#Now') IS NOT NULL DROP TABLE #Now;
    SELECT m.ITEMID, m.UNITID,
           CASE WHEN m.UNITID = N'stk' THEN 1.0 ELSE f.FACTOR END AS StkNow
    INTO   #Now
    FROM   INVENTTABLEMODULE m
    LEFT JOIN #ToStk f ON f.ITEMID = m.ITEMID AND f.UNITID = m.UNITID
    WHERE  m.DATAAREAID = @DataArea AND m.MODULETYPE = 0;

    /* stk per inventory unit AT POSTING TIME, per sales line */
    IF OBJECT_ID('tempdb..#G') IS NOT NULL DROP TABLE #G;
    SELECT t.ITEMID, CAST(t.INVOICEDATE AS date) AS D, n.StkNow,
           t.QTY * CASE WHEN t.SALESUNIT = N'stk' THEN 1.0 ELSE fs.FACTOR END / t.INVENTQTY AS StkThen
    INTO   #G
    FROM   CUSTINVOICETRANS t
    JOIN   #Now n ON n.ITEMID = t.ITEMID AND n.StkNow IS NOT NULL
    LEFT JOIN #ToStk fs ON fs.ITEMID = t.ITEMID AND fs.UNITID = t.SALESUNIT
    WHERE  t.DATAAREAID = @DataArea AND t.INVOICEDATE >= '2021-01-01'
      AND  t.INVENTQTY <> 0 AND t.QTY <> 0
      AND  (t.SALESUNIT = N'stk' OR fs.FACTOR IS NOT NULL);

    IF OBJECT_ID('tempdb..#Chg') IS NOT NULL DROP TABLE #Chg;
    SELECT ITEMID, MAX(StkNow) AS StkNow,
           MAX(CASE WHEN ABS(StkThen / StkNow - 1) > 0.05 THEN D END)       AS LastOldUnitSale,
           AVG(CASE WHEN ABS(StkThen / StkNow - 1) > 0.05 THEN StkThen END) AS StkOld
    INTO   #Chg
    FROM   #G
    GROUP BY ITEMID
    HAVING MAX(CASE WHEN ABS(StkThen / StkNow - 1) > 0.05 THEN 1 ELSE 0 END) = 1;

    SELECT c.ITEMID, n.UNITID AS InvUnitNow, c.StkNow, CAST(c.StkOld AS decimal(12, 4)) AS StkOld,
           c.LastOldUnitSale,
           (SELECT MIN(g.D) FROM #G g WHERE g.ITEMID = c.ITEMID AND g.D > c.LastOldUnitSale) AS FirstNewUnitSale,
           (SELECT SUM(s.PHYSICALINVENT) FROM INVENTSUM s
             WHERE s.DATAAREAID = @DataArea AND s.CLOSED = 0 AND s.ITEMID = c.ITEMID)       AS PhysicalInventory_AX,
           p.PhysBefore AS PhysTrans_upToLastOldSale_raw,
           p.PhysAfter  AS PhysTrans_after_raw,
           CAST(p.PhysBefore * c.StkOld / c.StkNow + p.PhysAfter AS decimal(18, 4))   AS PhysicalInventory_converted,
           (SELECT SUM(s.ORDERED) FROM INVENTSUM s
             WHERE s.DATAAREAID = @DataArea AND s.CLOSED = 0 AND s.ITEMID = c.ITEMID)       AS Ordered_AX,
           (SELECT SUM(s.ONORDER) FROM INVENTSUM s
             WHERE s.DATAAREAID = @DataArea AND s.CLOSED = 0 AND s.ITEMID = c.ITEMID)       AS OnOrder_AX
    FROM   #Chg c
    JOIN   #Now n ON n.ITEMID = c.ITEMID
    OUTER APPLY (SELECT SUM(CASE WHEN x.D <= c.LastOldUnitSale THEN x.QTY ELSE 0 END) AS PhysBefore,
                        SUM(CASE WHEN x.D >  c.LastOldUnitSale THEN x.QTY ELSE 0 END) AS PhysAfter
                 FROM  (SELECT t.QTY,
                               CAST(CASE WHEN t.DATEPHYSICAL > '1901-01-01' THEN t.DATEPHYSICAL
                                         ELSE t.DATESTATUS END AS date) AS D     -- registered/picked have no physical date
                        FROM   INVENTTRANS t
                        WHERE  t.DATAAREAID = @DataArea AND t.ITEMID = c.ITEMID
                          -- = INVENTSUM.PHYSICALINVENT: purchased/received/registered - sold/deducted/picked
                          AND  (t.STATUSRECEIPT IN (1, 2, 3) OR t.STATUSISSUE IN (1, 2, 3))) x) p
    ORDER BY c.ITEMID;
    RETURN;
END;

SELECT s.ITEMID AS ItemId,
       CAST(SUM(s.PHYSICALINVENT) AS decimal(18, 4)) AS PhysicalInventory,
       CAST(SUM(s.RESERVPHYSICAL) AS decimal(18, 4)) AS ReservedPhysical,
       CAST(SUM(s.AVAILPHYSICAL) AS decimal(18, 4)) AS AvailablePhysical,
       CAST(SUM(s.ORDERED) AS decimal(18, 4)) AS Ordered,
       CAST(SUM(s.ONORDER) AS decimal(18, 4)) AS OnOrder
FROM   INVENTSUM s
WHERE  s.DATAAREAID = @DataArea
  AND  s.CLOSED = 0
GROUP BY s.ITEMID
ORDER BY s.ITEMID;
