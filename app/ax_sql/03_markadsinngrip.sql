/* M7 app - 3. Markaðsinngrip per item and month  ->  Markadsinngrip_goa.txt
   Source: SPASALESCAMP (Advania SPA, form Markaðsinngrip), model LÍK.
   SALESQTY is a DAILY rate from STARTDATE to ENDDATE (verified 20.10.2026: the SPA code makes
   one FORECASTSALES line per day + one header line, so FORECASTSALES must NOT be summed).
   Each line is spread over its days and summed per item and month.
   A month whose lines sum to 0 is a real 0. Months with no line are left out (= use forecast).
   Overwrite / Inngrip = max over the month's lines (OVERWRITE is 0 on all lines today). */
SET NOCOUNT ON;
DECLARE @DataArea nvarchar(4)  = N'goa';
DECLARE @ModelId  nvarchar(20) = N'LÍK';
DECLARE @FromDate date = '2021-01-01';

IF OBJECT_ID('tempdb..#Mon') IS NOT NULL DROP TABLE #Mon;
SELECT TOP (120) DATEADD(month, ROW_NUMBER() OVER (ORDER BY (SELECT NULL)) - 1, @FromDate) AS MStart
INTO   #Mon FROM sys.all_objects;

IF OBJECT_ID('tempdb..#C') IS NOT NULL DROP TABLE #C;
SELECT c.ITEMID, YEAR(m.MStart) AS Y, MONTH(m.MStart) AS M,
       SUM(c.SALESQTY *
           (DATEDIFF(day,
                     CASE WHEN CAST(c.STARTDATE AS date) > m.MStart THEN CAST(c.STARTDATE AS date) ELSE m.MStart END,
                     CASE WHEN CAST(c.ENDDATE AS date) < EOMONTH(m.MStart) THEN CAST(c.ENDDATE AS date) ELSE EOMONTH(m.MStart) END) + 1)
          ) AS Qty,
       MAX(c.OVERWRITE) AS Ovr,
       MAX(c.INNGRIP)   AS Inn
INTO   #C
FROM   SPASALESCAMP c
JOIN   #Mon m ON m.MStart <= CAST(c.ENDDATE AS date) AND EOMONTH(m.MStart) >= CAST(c.STARTDATE AS date)
WHERE  c.DATAAREAID = @DataArea
  AND  c.MODELID    = @ModelId
  AND  c.ITEMID    <> ''
  AND  c.ENDDATE   >= c.STARTDATE
GROUP BY c.ITEMID, YEAR(m.MStart), MONTH(m.MStart);

SELECT ITEMID AS ItemId,
       Y AS [Year],
       M AS [Month],
       CAST(ROUND(Qty, 2) AS decimal(18, 2)) AS Qty,
       Ovr AS Overwrite,
       Inn AS Inngrip
FROM   #C
ORDER BY ITEMID, Y, M;
