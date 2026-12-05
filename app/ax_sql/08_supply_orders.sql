/* M7 app - 8. Supply orders: planned (MRP) and firmed, production and purchase
   -> SupplyOrders_goa.txt   (5 Nov 2026)
   One row per order line, quantity in the item's INVENTORY unit (same as stock).
   Level  = how committed the order is:
     Planned            REQPO, REQPOSTATUS 0 (calculated by MRP, recreated every run)
     PlannedApproved    REQPO, REQPOSTATUS 2 (approved by planner, kept by MRP)
     Firmed             production Created/Estimated, purchase Draft..Approved (DOCUMENTSTATE < 40)
     Scheduled          production Scheduled/Released
     Confirmed          purchase Confirmed (DOCUMENTSTATE >= 40); ConfirmedDate if supplier date entered
     Started            production Started
   Overdue = 1 when DeliveryDate is before today (stale or late orders).
   REQPO.REFTYPE at Góa: 31 = planned production, 33 = planned purchase (verified 5.11.2026). */
SET NOCOUNT ON;
DECLARE @DataArea nvarchar(4)  = N'goa';
DECLARE @PlanId   nvarchar(20) = N'MASTER';
DECLARE @Today    date = CAST(GETDATE() AS date);

IF OBJECT_ID('tempdb..#S') IS NOT NULL DROP TABLE #S;
CREATE TABLE #S (ItemId nvarchar(40), OrderType nvarchar(20), Lvl nvarchar(20), OrderId nvarchar(40),
                 Account nvarchar(40), OrderDate date, DeliveryDate date, ConfirmedDate date, Qty numeric(32, 6));

/* planned orders, active version of the plan */
INSERT INTO #S
SELECT p.ITEMID,
       CASE p.REFTYPE WHEN 31 THEN N'Production' WHEN 33 THEN N'Purchase' ELSE N'Other' + CAST(p.REFTYPE AS nvarchar(5)) END,
       CASE p.REQPOSTATUS WHEN 2 THEN N'PlannedApproved' WHEN 1 THEN N'PlannedCompleted' ELSE N'Planned' END,
       p.REFID, N'',
       CAST(p.REQDATEORDER AS date), CAST(p.REQDATEDLV AS date), NULL, p.QTY
FROM   REQPO p
JOIN   REQPLANVERSION v ON v.RECID = p.PLANVERSION AND v.ACTIVE = 1 AND v.REQPLANID = @PlanId
WHERE  p.DATAAREAID = @DataArea;

/* firmed production orders (not yet reported as finished) */
INSERT INTO #S
SELECT p.ITEMID, N'Production',
       CASE WHEN p.PRODSTATUS IN (0, 1) THEN N'Firmed'
            WHEN p.PRODSTATUS IN (2, 3) THEN N'Scheduled'
            ELSE N'Started' END,
       p.PRODID, N'',
       CAST(p.CREATEDDATETIME AS date), CAST(p.DLVDATE AS date), NULL, p.REMAININVENTPHYSICAL
FROM   PRODTABLE p
WHERE  p.DATAAREAID = @DataArea AND p.PRODSTATUS IN (0, 1, 2, 3, 4) AND p.REMAININVENTPHYSICAL <> 0;

/* firmed purchase order lines (open, not fully received) */
INSERT INTO #S
SELECT l.ITEMID, N'Purchase',
       CASE WHEN t.DOCUMENTSTATE >= 40 THEN N'Confirmed' ELSE N'Firmed' END,
       l.PURCHID, t.ORDERACCOUNT,
       CAST(l.CREATEDDATETIME AS date), CAST(l.DELIVERYDATE AS date),
       CASE WHEN l.SHIPPINGDATECONFIRMED > '1901-01-01' THEN CAST(l.SHIPPINGDATECONFIRMED AS date) END,
       l.REMAININVENTPHYSICAL
FROM   PURCHLINE l
JOIN   PURCHTABLE t ON t.PURCHID = l.PURCHID AND t.DATAAREAID = l.DATAAREAID
WHERE  l.DATAAREAID = @DataArea AND l.PURCHSTATUS = 1 AND l.REMAININVENTPHYSICAL <> 0 AND l.ITEMID <> '';

SELECT ItemId,
       OrderType,
       Lvl AS [Level],
       ISNULL(OrderId, N'') AS OrderId,
       ISNULL(Account, N'') AS Account,
       OrderDate,
       DeliveryDate,
       ConfirmedDate,
       CAST(Qty AS decimal(18, 4)) AS Qty,
       CASE WHEN DeliveryDate < @Today THEN 1 ELSE 0 END AS Overdue
FROM   #S
ORDER BY ItemId, DeliveryDate, OrderId;
