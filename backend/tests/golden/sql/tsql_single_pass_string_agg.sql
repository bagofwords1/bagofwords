WITH day_orders AS (
  SELECT o.id, o.order_number, o.created_at, o.process_code, o.status_code
  FROM dbo.orders o
  WHERE o.auto_flag = 'Y'
    AND o.created_at >= DATEADD(day, -1, CAST(GETDATE() AS date)) AND o.created_at < CAST(GETDATE() AS date)
    AND EXISTS (SELECT 1 FROM dbo.activation_log lg WHERE lg.object_type = 'DEVICE' AND lg.order_id = o.id) )
SELECT o1.order_number, o1.created_at, o1.process_code, o1.status_code,
       COUNT(bitem.id) AS item_count, STRING_AGG(bprod.name, ', ') AS item_names
FROM day_orders o1
JOIN dbo.order_items bitem ON bitem.order_id = o1.id
JOIN dbo.products bprod ON bprod.id = bitem.product_id AND bprod.kind IN ('Bundle','Kit')
WHERE EXISTS (
  SELECT 1 FROM dbo.order_items citem
  JOIN dbo.products cprod ON cprod.id = citem.product_id AND cprod.sub_type = 'ADDON'
  WHERE citem.parent_item_id = bitem.id
    AND citem.action_code = 'New' AND citem.status_code <> 'Cancelled')
GROUP BY o1.order_number, o1.created_at, o1.process_code, o1.status_code
ORDER BY o1.created_at
