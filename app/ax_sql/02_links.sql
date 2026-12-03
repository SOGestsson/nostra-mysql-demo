/* M7 app - 2. Samspil, one row per DIRECT link (not resolved chains - the app chains them)
   SPAREPAIRTABLE: ITEMID = receiving (new) item, JOINITEMID = source (old) item, PERCENT_ 167 = factor 1.67
   Only active links. To see if the table has date/other fields: SELECT TOP 5 * FROM SPAREPAIRTABLE */
SET NOCOUNT ON;
DECLARE @DataArea nvarchar(4) = N'goa';

SELECT l.ITEMID AS ReceivingItemId,
       l.JOINITEMID AS SourceItemId,
       CAST(l.PERCENT_ / 100.0 AS decimal(18, 6)) AS Factor
FROM   SPAREPAIRTABLE l
WHERE  l.DATAAREAID = @DataArea
  AND  l.ACTIVE = 1
  AND  l.ITEMID <> '' AND l.JOINITEMID <> ''
  AND  l.ITEMID <> l.JOINITEMID
  AND  l.PERCENT_ <> 0
ORDER BY l.ITEMID, l.JOINITEMID;
