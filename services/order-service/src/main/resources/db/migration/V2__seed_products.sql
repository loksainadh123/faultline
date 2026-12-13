-- Demo catalog. inventory-service seeds stock for the same SKUs.
INSERT INTO products (sku, name, price_cents, currency) VALUES
    ('SKU-0001', 'Mechanical keyboard', 1999, 'USD'),
    ('SKU-0002', 'Wireless mouse', 2499, 'USD'),
    ('SKU-0003', 'USB-C cable', 1499, 'USD'),
    ('SKU-0004', 'Laptop stand', 3999, 'USD'),
    ('SKU-0005', 'Webcam', 5999, 'USD'),
    ('SKU-0006', 'Headphones', 8999, 'USD'),
    ('SKU-0007', 'Desk lamp', 2999, 'USD'),
    ('SKU-0008', 'Monitor arm', 7999, 'USD'),
    ('SKU-0009', 'Notebook', 499, 'USD'),
    ('SKU-0010', 'Limited edition mug', 1299, 'USD');
