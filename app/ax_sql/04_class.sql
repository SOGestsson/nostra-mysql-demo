/* M7 app - 4. Spástuðull + item type for every item  ->  ItemClass_goa.txt
   Export every time (Góa is changing classes, cheap to send).
   SPAFACTOR 0=A 1=B 2=C 3=D 4=E 5=F 6=G.  ITEMTYPE 0=Item 1=BOM 2=Service (Þjónusta). */
SET NOCOUNT ON;
DECLARE @DataArea nvarchar(4) = N'goa';

SELECT it.ITEMID AS ItemId,
       ISNULL(SUBSTRING(N'ABCDEFG', it.SPAFACTOR + 1, 1), N'') AS ClassCode,
       CASE it.ITEMTYPE WHEN 0 THEN N'Vara' WHEN 1 THEN N'Uppskrift' WHEN 2 THEN N'Þjónusta'
            ELSE CAST(it.ITEMTYPE AS nvarchar(5)) END AS ItemType
FROM   INVENTTABLE it
WHERE  it.DATAAREAID = @DataArea
ORDER BY it.ITEMID;
