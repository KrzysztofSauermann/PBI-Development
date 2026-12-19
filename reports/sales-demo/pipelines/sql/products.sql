SELECT
    sku,
    product_name,
    category,
    unit_cost_pln
FROM products
WHERE is_active = :is_active
ORDER BY sku;
