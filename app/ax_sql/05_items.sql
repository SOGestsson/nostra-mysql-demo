/* M7 app - 5. Item list, same columns as Itemlist_goa.txt
   Purchase settings from INVENTITEMPURCHSETUP default row (INVENTDIMID 'AllBlank').
   MOQ / Max / Multiple are in PURCHASE unit. Empty = not set. */
SET NOCOUNT ON;
DECLARE @DataArea nvarchar(4) = N'goa';

IF OBJECT_ID('tempdb..#I') IS NOT NULL DROP TABLE #I;
SELECT it.ITEMID,
       REPLACE(REPLACE(REPLACE(COALESCE(tr.NAME, it.NAMEALIAS, N''), CHAR(9), N' '), CHAR(13), N''), CHAR(10), N'') AS ItemName,
       it.PRIMARYVENDORID AS VendorId,
       dp.NAME            AS VendorName,
       ig.ITEMGROUPID     AS ItemGroup,
       it.ITEMBUYERGROUPID AS BuyerGroup,
       mi.PRICE           AS CostPrice,
       mi.UNITID          AS InventoryUnit,
       ps.LOWESTQTY       AS MOQ,
       ps.HIGHESTQTY      AS MaximumOrderQty,
       ps.MULTIPLEQTY     AS OrderMultiple,
       ps.LEADTIME        AS PurchaseLeadTimeDays,
       mp.UNITID          AS PurchaseUnit,
       mp.PRICE           AS PurchasePrice,
       ps.STOPPED         AS PurchaseStopped,
       it.ABCREVENUE      AS ABCREVENUE
INTO   #I
FROM   INVENTTABLE it
OUTER APPLY (SELECT TOP 1 x.NAME FROM ECORESPRODUCTTRANSLATION x
             WHERE x.PRODUCT = it.PRODUCT
             ORDER BY CASE WHEN x.LANGUAGEID LIKE 'is%' THEN 0 ELSE 1 END) tr
LEFT JOIN VENDTABLE v        ON v.ACCOUNTNUM = it.PRIMARYVENDORID AND v.DATAAREAID = it.DATAAREAID
LEFT JOIN DIRPARTYTABLE dp   ON dp.RECID = v.PARTY
LEFT JOIN INVENTITEMGROUPITEM ig ON ig.ITEMID = it.ITEMID AND ig.ITEMDATAAREAID = it.DATAAREAID
LEFT JOIN INVENTTABLEMODULE mi ON mi.ITEMID = it.ITEMID AND mi.DATAAREAID = it.DATAAREAID AND mi.MODULETYPE = 0  -- inventory
LEFT JOIN INVENTTABLEMODULE mp ON mp.ITEMID = it.ITEMID AND mp.DATAAREAID = it.DATAAREAID AND mp.MODULETYPE = 1  -- purchase
OUTER APPLY (SELECT TOP 1 s.LOWESTQTY, s.HIGHESTQTY, s.MULTIPLEQTY, s.LEADTIME, s.STOPPED
             FROM INVENTITEMPURCHSETUP s
             WHERE s.ITEMID = it.ITEMID AND s.DATAAREAID = it.DATAAREAID
             ORDER BY CASE WHEN s.INVENTDIMID = 'AllBlank' THEN 0 ELSE 1 END, s.RECID) ps
WHERE  it.DATAAREAID = @DataArea;

SELECT ITEMID AS ItemId,
       ItemName,
       VendorId,
       VendorName,
       ItemGroup,
       BuyerGroup,
       CAST(CostPrice AS decimal(18, 4)) AS CostPrice,
       InventoryUnit,
       CAST(NULLIF(MOQ, 0) AS decimal(18, 4)) AS MOQ,
       CAST(NULLIF(MaximumOrderQty, 0) AS decimal(18, 4)) AS MaximumOrderQty,
       CAST(NULLIF(OrderMultiple, 0) AS decimal(18, 4)) AS OrderMultiple,
       NULLIF(PurchaseLeadTimeDays, 0) AS PurchaseLeadTimeDays,
       PurchaseUnit,
       CAST(PurchasePrice AS decimal(18, 4)) AS PurchasePrice,
       PurchaseStopped,
       ABCREVENUE
FROM   #I
ORDER BY ITEMID;
