/* M7 app - 5. Item list, same columns as Itemlist_goa.txt + coverage (þekja)
   Purchase settings from INVENTITEMPURCHSETUP default row (INVENTDIMID 'AllBlank').
   MOQ / Max / Multiple are in PURCHASE unit. Empty = not set.

   7 Dec 2026 - coverage and item coverage overrides added (they were missing, so M7 had no
   order frequency and the safety stock covered lead time only, not lead time + coverage period).

   Override order, the same as AX master planning:
     Coverage group : item coverage REQITEMTABLE.REQGROUPID (hnekking)  >  product INVENTTABLE.REQGROUPID
     Coverage code  : REQITEMTABLE.COVRULE   when COVFIELDSACTIVE = 1 ("Use specific settings")  >  effective group REQGROUP.COVRULE
     Coverage period: REQITEMTABLE.COVPERIOD when COVFIELDSACTIVE = 1                            >  effective group REQGROUP.COVPERIOD
     Purchase lead time: REQITEMTABLE.LEADTIMEPURCHASE when LEADTIMEPURCHASEACTIVE = 1  >  INVENTITEMPURCHSETUP.LEADTIME
   Columns confirmed on Góa AX 7 Dec 2026 (05a_check_coverage.sql). When COVFIELDSACTIVE = 0 the item's own
   COVRULE/COVPERIOD are leftovers and must NOT be used.
   Item coverage row: the AllBlank dimension first, otherwise the first row (lowest RECID).
     ItemCoverageRows > 1 means site/warehouse-specific coverage - check those items.

   Coverage codes (REQCOVTYPE): 0 Period = Tímabil, 1 Requirement = Þörf, 2 MinMax = Lágm./Hám., 3 Manual = Handvirkt.
   CoveragePeriodDays only means "order every N days" when CoverageCode = 0 (Period).
   AxMinOnHand / AxMaxOnHand: item coverage minimum / maximum in the INVENTORY unit (empty = 0 / not set).

   The API loader reads separate columns. The final SELECT stays that way. */
SET NOCOUNT ON;
DECLARE @DataArea nvarchar(4) = N'goa';

/* ---- 1. item coverage (REQITEMTABLE), one row per item ----------------------------
   One grouped pass, then a seek back to the chosen row (AllBlank, else lowest RECID).
   A window over the whole table made SQL Server scan every company: the company is
   held in a variable, so the plan cannot see that only 'goa' is wanted. RECOMPILE
   puts the company into the plan. */
IF OBJECT_ID('tempdb..#RI') IS NOT NULL DROP TABLE #RI;
SELECT chosen.ITEMID,
       NULLIF(chosen.REQGROUPID, N'') AS REQGROUPID,
       CASE WHEN chosen.COVFIELDSACTIVE = 1 THEN chosen.COVRULE END AS CovRule,
       CASE WHEN chosen.COVFIELDSACTIVE = 1 THEN chosen.COVPERIOD END AS CovPeriod,
       CASE WHEN chosen.LEADTIMEPURCHASEACTIVE = 1 THEN chosen.LEADTIMEPURCHASE END AS LeadTimePurch,
       chosen.MININVENTONHAND AS MinOnHand,
       chosen.MAXINVENTONHAND AS MaxOnHand,
       counts.DimRows
INTO   #RI
FROM (
    SELECT ITEMID,
           COUNT(*) AS DimRows,
           MIN(RECID) AS AnyRecId,
           MIN(CASE WHEN COVINVENTDIMID = N'AllBlank' THEN RECID END) AS BlankRecId
    FROM   REQITEMTABLE
    WHERE  DATAAREAID = @DataArea
    GROUP BY ITEMID
) counts
JOIN   REQITEMTABLE chosen
       ON chosen.RECID = COALESCE(counts.BlankRecId, counts.AnyRecId)
      AND chosen.DATAAREAID = @DataArea
OPTION (RECOMPILE);

/* ---- 2. items (as before) + coverage ---------------------------------------------- */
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
       ps.LEADTIME        AS SetupLeadTimeDays,
       ri.LeadTimePurch   AS ItemCovLeadTimeDays,
       mp.UNITID          AS PurchaseUnit,
       mp.PRICE           AS PurchasePrice,
       ps.STOPPED         AS PurchaseStopped,
       it.ABCREVENUE      AS ABCREVENUE,
       NULLIF(it.REQGROUPID, N'') AS ProductReqGroup,
       ri.REQGROUPID      AS ItemCovReqGroup,
       ri.CovRule         AS ItemCovRule,
       ri.CovPeriod       AS ItemCovPeriod,
       ri.MinOnHand,
       ri.MaxOnHand,
       ri.DimRows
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
LEFT JOIN #RI ri ON ri.ITEMID = it.ITEMID
WHERE  it.DATAAREAID = @DataArea;

/* ---- 3. effective coverage. Separate columns for the API loader. ------------------- */
SELECT i.ITEMID AS ItemId,
       i.ItemName, i.VendorId, i.VendorName, i.ItemGroup, i.BuyerGroup,
       CAST(i.CostPrice AS decimal(18, 4)) AS CostPrice,
       i.InventoryUnit,
       CAST(NULLIF(i.MOQ, 0) AS decimal(18, 4)) AS MOQ,
       CAST(NULLIF(i.MaximumOrderQty, 0) AS decimal(18, 4)) AS MaximumOrderQty,
       CAST(NULLIF(i.OrderMultiple, 0) AS decimal(18, 4)) AS OrderMultiple,
       COALESCE(i.ItemCovLeadTimeDays, NULLIF(i.SetupLeadTimeDays, 0)) AS PurchaseLeadTimeDays,
       CASE WHEN i.ItemCovLeadTimeDays IS NOT NULL THEN 'ItemCoverage'
            WHEN NULLIF(i.SetupLeadTimeDays, 0) IS NOT NULL THEN 'PurchaseSetup' END AS PurchaseLeadTimeSource,
       i.PurchaseUnit,
       CAST(i.PurchasePrice AS decimal(18, 4)) AS PurchasePrice,
       i.PurchaseStopped,
       i.ABCREVENUE,
       COALESCE(i.ItemCovReqGroup, i.ProductReqGroup) AS CoverageGroup,
       COALESCE(i.ItemCovRule, g.COVRULE) AS CoverageCode,
       COALESCE(i.ItemCovPeriod, g.COVPERIOD) AS CoveragePeriodDays,
       CASE WHEN i.ItemCovRule IS NOT NULL OR i.ItemCovPeriod IS NOT NULL THEN 'ItemOverride'
            WHEN i.ItemCovReqGroup IS NOT NULL
             AND i.ItemCovReqGroup <> COALESCE(i.ProductReqGroup, N'') THEN 'ItemCoverageGroup'
            WHEN COALESCE(i.ItemCovReqGroup, i.ProductReqGroup) IS NOT NULL THEN 'ProductGroup'
            ELSE 'None' END AS CoverageSource,
       COALESCE(i.DimRows, 0) AS ItemCoverageRows,
       CAST(NULLIF(i.MinOnHand, 0) AS decimal(18, 4)) AS AxMinOnHand,
       CAST(NULLIF(i.MaxOnHand, 0) AS decimal(18, 4)) AS AxMaxOnHand
FROM   #I i
LEFT JOIN REQGROUP g ON g.REQGROUPID = COALESCE(i.ItemCovReqGroup, i.ProductReqGroup) AND g.DATAAREAID = @DataArea
ORDER BY i.ITEMID;
