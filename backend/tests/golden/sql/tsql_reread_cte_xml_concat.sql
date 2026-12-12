WITH day_orders AS (
  SELECT o.id, o.order_number, o.created_at, o.process_code, o.status_code
  FROM dbo.orders o
  WHERE o.auto_flag = 'Y'
    AND o.created_at >= '2031-03-09' AND o.created_at < '2031-03-10' ),
bundle_items AS (
  SELECT DISTINCT o1.id AS order_id, bprod.name AS item_name, bitem.id AS item_id
  FROM day_orders o1
  JOIN dbo.order_items bitem ON bitem.order_id = o1.id
  JOIN dbo.products bprod ON bprod.id = bitem.product_id AND bprod.kind IN ('Bundle','Kit')
  JOIN dbo.order_items citem ON citem.parent_item_id = bitem.id
       AND citem.action_code = 'New' AND citem.status_code <> 'Cancelled'
  JOIN dbo.products cprod ON cprod.id = citem.product_id AND cprod.sub_type = 'ADDON' ),
bundle_agg AS (
  SELECT order_id, COUNT(DISTINCT item_id) AS item_count,
         STUFF((SELECT DISTINCT ', ' + x.item_name FROM bundle_items x
                WHERE x.order_id = ip.order_id
                FOR XML PATH(''), TYPE).value('.', 'nvarchar(max)'), 1, 2, '') AS item_names
  FROM bundle_items ip GROUP BY order_id )
SELECT o1.order_number, FORMAT(o1.created_at, 'HH:mm:ss dd/MM/yyyy') AS created_at,
       COALESCE(lt.label, o1.process_code) AS process_name, COALESCE(ls.label, o1.status_code) AS status,
       ia.item_count, ia.item_names
FROM day_orders o1
JOIN bundle_agg ia ON ia.order_id = o1.id
LEFT JOIN dbo.lookup_values lt ON lt.kind = 'PROCESS' AND lt.name COLLATE DATABASE_DEFAULT = o1.process_code COLLATE DATABASE_DEFAULT
LEFT JOIN dbo.lookup_values ls ON ls.kind = 'ORDER_STATUS' AND ls.name COLLATE DATABASE_DEFAULT = o1.status_code COLLATE DATABASE_DEFAULT
WHERE EXISTS (SELECT 1 FROM dbo.activation_log lg WHERE lg.object_type = 'DEVICE' AND lg.order_id = o1.id)
ORDER BY o1.created_at
