-- ============================================================================
-- Enterprise E-Commerce & BI Analytics Multi-Table Schema (12 Tables)
-- Compatible with PostgreSQL 16 (production) & SQLite 3 (local test fallback)
-- ============================================================================

-- 1. Regions
CREATE TABLE IF NOT EXISTS regions (
    region_id INTEGER PRIMARY KEY,
    region_code VARCHAR(16) NOT NULL UNIQUE,
    region_name VARCHAR(64) NOT NULL,
    country VARCHAR(32) NOT NULL DEFAULT 'CN'
);

-- 2. Customers
CREATE TABLE IF NOT EXISTS customers (
    customer_id INTEGER PRIMARY KEY,
    customer_name VARCHAR(100) NOT NULL,
    email VARCHAR(120) NOT NULL UNIQUE,
    city VARCHAR(64) NOT NULL,
    region_id INTEGER NOT NULL REFERENCES regions(region_id),
    membership_tier VARCHAR(20) NOT NULL, -- VIP, Gold, Silver, Regular
    acquisition_channel VARCHAR(32) NOT NULL, -- Organic, PaidSearch, Social, Referral
    registered_at VARCHAR(32) NOT NULL
);

-- 3. Merchants
CREATE TABLE IF NOT EXISTS merchants (
    merchant_id INTEGER PRIMARY KEY,
    merchant_name VARCHAR(120) NOT NULL,
    merchant_tier VARCHAR(20) NOT NULL, -- Flagship, Brand, Standard
    region_id INTEGER NOT NULL REFERENCES regions(region_id),
    rating DECIMAL(3, 2) NOT NULL,
    commission_rate DECIMAL(5, 4) NOT NULL
);

-- 4. Categories
CREATE TABLE IF NOT EXISTS categories (
    category_id INTEGER PRIMARY KEY,
    parent_category VARCHAR(64) NOT NULL,
    category_name VARCHAR(64) NOT NULL UNIQUE
);

-- 5. Products
CREATE TABLE IF NOT EXISTS products (
    product_id INTEGER PRIMARY KEY,
    sku VARCHAR(32) NOT NULL UNIQUE,
    product_name VARCHAR(150) NOT NULL,
    category_id INTEGER NOT NULL REFERENCES categories(category_id),
    merchant_id INTEGER NOT NULL REFERENCES merchants(merchant_id),
    unit_price DECIMAL(10, 2) NOT NULL,
    cost_price DECIMAL(10, 2) NOT NULL,
    product_status VARCHAR(20) NOT NULL -- Active, Discontinued, OutOfStock
);

-- 6. Orders
CREATE TABLE IF NOT EXISTS orders (
    order_id INTEGER PRIMARY KEY,
    order_no VARCHAR(32) NOT NULL UNIQUE,
    customer_id INTEGER NOT NULL REFERENCES customers(customer_id),
    order_status VARCHAR(20) NOT NULL, -- Completed, Paid, Shipped, Cancelled, Refunded
    order_date VARCHAR(32) NOT NULL,
    total_amount DECIMAL(12, 2) NOT NULL,
    discount_amount DECIMAL(12, 2) NOT NULL DEFAULT 0.00,
    net_amount DECIMAL(12, 2) NOT NULL,
    sales_channel VARCHAR(32) NOT NULL -- App, MiniProgram, Web, LiveStream
);

-- 7. Order Items
CREATE TABLE IF NOT EXISTS order_items (
    item_id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(order_id),
    product_id INTEGER NOT NULL REFERENCES products(product_id),
    quantity INTEGER NOT NULL,
    unit_price DECIMAL(10, 2) NOT NULL,
    subtotal DECIMAL(12, 2) NOT NULL
);

-- 8. Payments
CREATE TABLE IF NOT EXISTS payments (
    payment_id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(order_id),
    payment_method VARCHAR(32) NOT NULL, -- Alipay, WeChatPay, CreditCard, BankTransfer
    payment_status VARCHAR(20) NOT NULL, -- Succeeded, Failed, Refunded
    paid_amount DECIMAL(12, 2) NOT NULL,
    paid_at VARCHAR(32) NOT NULL
);

-- 9. Shipments
CREATE TABLE IF NOT EXISTS shipments (
    shipment_id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(order_id),
    carrier VARCHAR(32) NOT NULL, -- SFExpress, JDLogistics, YTO, ZTO
    warehouse_city VARCHAR(64) NOT NULL,
    ship_status VARCHAR(20) NOT NULL, -- Delivered, InTransit, Delayed, Returned
    shipped_at VARCHAR(32) NOT NULL,
    delivered_at VARCHAR(32),
    shipping_fee DECIMAL(8, 2) NOT NULL
);

-- 10. Refunds
CREATE TABLE IF NOT EXISTS refunds (
    refund_id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(order_id),
    refund_reason VARCHAR(64) NOT NULL, -- QualityIssue, DamagedInTransit, SizeMismatch, ChangedMind
    refund_amount DECIMAL(12, 2) NOT NULL,
    refund_status VARCHAR(20) NOT NULL, -- Approved, Pending, Rejected
    requested_at VARCHAR(32) NOT NULL
);

-- 11. Marketing Campaigns
CREATE TABLE IF NOT EXISTS marketing_campaigns (
    campaign_id INTEGER PRIMARY KEY,
    campaign_name VARCHAR(120) NOT NULL,
    channel VARCHAR(32) NOT NULL, -- Douyin, Xiaohongshu, SearchAds, Email
    budget DECIMAL(12, 2) NOT NULL,
    start_date VARCHAR(32) NOT NULL,
    end_date VARCHAR(32) NOT NULL,
    campaign_status VARCHAR(20) NOT NULL -- Active, Completed, Paused
);

-- 12. Campaign Attributions
CREATE TABLE IF NOT EXISTS campaign_attributions (
    attribution_id INTEGER PRIMARY KEY,
    campaign_id INTEGER NOT NULL REFERENCES marketing_campaigns(campaign_id),
    order_id INTEGER NOT NULL REFERENCES orders(order_id),
    attributed_revenue DECIMAL(12, 2) NOT NULL,
    touchpoint_type VARCHAR(20) NOT NULL -- FirstClick, LastClick, Assisted
);

-- ============================================================================
-- Seed Data
-- ============================================================================

INSERT INTO regions (region_id, region_code, region_name, country) VALUES
(1, 'EAST', 'East China', 'CN'),
(2, 'NORTH', 'North China', 'CN'),
(3, 'SOUTH', 'South China', 'CN'),
(4, 'WEST', 'Southwest China', 'CN'),
(5, 'CENTRAL', 'Central China', 'CN');

INSERT INTO customers (customer_id, customer_name, email, city, region_id, membership_tier, acquisition_channel, registered_at) VALUES
(101, 'Zhang Wei', 'zhangwei@example.com', 'Shanghai', 1, 'VIP', 'Organic', '2025-01-12'),
(102, 'Li Na', 'lina@example.com', 'Hangzhou', 1, 'Gold', 'Social', '2025-02-18'),
(103, 'Wang Fang', 'wangfang@example.com', 'Beijing', 2, 'VIP', 'PaidSearch', '2025-03-05'),
(104, 'Chen Ming', 'chenming@example.com', 'Shenzhen', 3, 'Gold', 'Referral', '2025-03-22'),
(105, 'Liu Yang', 'liuyang@example.com', 'Guangzhou', 3, 'Silver', 'Social', '2025-04-10'),
(106, 'Zhao Lei', 'zhaolei@example.com', 'Chengdu', 4, 'Regular', 'Organic', '2025-05-14'),
(107, 'Sun Qiang', 'sunqiang@example.com', 'Wuhan', 5, 'Silver', 'PaidSearch', '2025-06-01'),
(108, 'Zhou Min', 'zhoumin@example.com', 'Nanjing', 1, 'VIP', 'Referral', '2025-06-20');

INSERT INTO merchants (merchant_id, merchant_name, merchant_tier, region_id, rating, commission_rate) VALUES
(201, 'NovaTech Flagship', 'Flagship', 1, 4.92, 0.0500),
(202, 'AeroHome Living', 'Brand', 3, 4.78, 0.0650),
(203, 'UrbanFit Apparel', 'Brand', 2, 4.65, 0.0800),
(204, 'PeakBrew Coffee', 'Standard', 4, 4.85, 0.0700);

INSERT INTO categories (category_id, parent_category, category_name) VALUES
(1, 'Electronics', 'Smartphones'),
(2, 'Electronics', 'Audio'),
(3, 'Home', 'Smart Appliances'),
(4, 'Apparel', 'Sportswear'),
(5, 'Food & Beverage', 'Specialty Coffee');

INSERT INTO products (product_id, sku, product_name, category_id, merchant_id, unit_price, cost_price, product_status) VALUES
(301, 'SKU-PHN-01', 'NovaPhone Pro 256G', 1, 201, 5999.00, 4100.00, 'Active'),
(302, 'SKU-AUD-01', 'NovaBuds ANC Studio', 2, 201, 1299.00, 620.00, 'Active'),
(303, 'SKU-HOM-01', 'AeroClean Robot Vacuum', 3, 202, 2499.00, 1450.00, 'Active'),
(304, 'SKU-HOM-02', 'AeroAir Purifier Max', 3, 202, 1699.00, 920.00, 'Active'),
(305, 'SKU-APP-01', 'UrbanFit Carbon Running Shoes', 4, 203, 899.00, 360.00, 'Active'),
(306, 'SKU-APP-02', 'UrbanFit Thermal Jacket', 4, 203, 1199.00, 510.00, 'OutOfStock'),
(307, 'SKU-COF-01', 'PeakBrew Espresso Beans 1kg', 5, 204, 199.00, 75.00, 'Active');

INSERT INTO orders (order_id, order_no, customer_id, order_status, order_date, total_amount, discount_amount, net_amount, sales_channel) VALUES
(1001, 'ORD-2026-0001', 101, 'Completed', '2026-01-15', 7298.00, 300.00, 6998.00, 'App'),
(1002, 'ORD-2026-0002', 102, 'Completed', '2026-01-22', 2499.00, 100.00, 2399.00, 'MiniProgram'),
(1003, 'ORD-2026-0003', 103, 'Completed', '2026-02-04', 5999.00, 200.00, 5799.00, 'Web'),
(1004, 'ORD-2026-0004', 104, 'Refunded',  '2026-02-11', 1699.00, 0.00,   1699.00, 'LiveStream'),
(1005, 'ORD-2026-0005', 105, 'Completed', '2026-02-19', 1798.00, 98.00,  1700.00, 'App'),
(1006, 'ORD-2026-0006', 106, 'Completed', '2026-03-03', 597.00,  0.00,   597.00,  'MiniProgram'),
(1007, 'ORD-2026-0007', 107, 'Cancelled', '2026-03-10', 1199.00, 50.00,  1149.00, 'Web'),
(1008, 'ORD-2026-0008', 108, 'Completed', '2026-03-18', 8498.00, 498.00, 8000.00, 'App'),
(1009, 'ORD-2026-0009', 101, 'Shipped',   '2026-04-02', 1498.00, 0.00,   1498.00, 'LiveStream'),
(1010, 'ORD-2026-0010', 103, 'Completed', '2026-04-09', 2698.00, 150.00, 2548.00, 'App');

INSERT INTO order_items (item_id, order_id, product_id, quantity, unit_price, subtotal) VALUES
(1, 1001, 301, 1, 5999.00, 5999.00),
(2, 1001, 302, 1, 1299.00, 1299.00),
(3, 1002, 303, 1, 2499.00, 2499.00),
(4, 1003, 301, 1, 5999.00, 5999.00),
(5, 1004, 304, 1, 1699.00, 1699.00),
(6, 1005, 305, 2, 899.00,  1798.00),
(7, 1006, 307, 3, 199.00,  597.00),
(8, 1007, 306, 1, 1199.00, 1199.00),
(9, 1008, 301, 1, 5999.00, 5999.00),
(10, 1008, 303, 1, 2499.00, 2499.00),
(11, 1009, 302, 1, 1299.00, 1299.00),
(12, 1009, 307, 1, 199.00,  199.00),
(13, 1010, 303, 1, 2499.00, 2499.00),
(14, 1010, 307, 1, 199.00,  199.00);

INSERT INTO payments (payment_id, order_id, payment_method, payment_status, paid_amount, paid_at) VALUES
(1, 1001, 'Alipay',       'Succeeded', 6998.00, '2026-01-15 10:12:00'),
(2, 1002, 'WeChatPay',    'Succeeded', 2399.00, '2026-01-22 14:35:00'),
(3, 1003, 'CreditCard',   'Succeeded', 5799.00, '2026-02-04 09:08:00'),
(4, 1004, 'WeChatPay',    'Refunded',  1699.00, '2026-02-11 20:15:00'),
(5, 1005, 'Alipay',       'Succeeded', 1700.00, '2026-02-19 16:40:00'),
(6, 1006, 'WeChatPay',    'Succeeded', 597.00,  '2026-03-03 11:25:00'),
(7, 1007, 'CreditCard',   'Failed',    1149.00, '2026-03-10 18:02:00'),
(8, 1008, 'BankTransfer', 'Succeeded', 8000.00, '2026-03-18 13:50:00'),
(9, 1009, 'Alipay',       'Succeeded', 1498.00, '2026-04-02 21:05:00'),
(10, 1010, 'CreditCard',  'Succeeded', 2548.00, '2026-04-09 15:18:00');

INSERT INTO shipments (shipment_id, order_id, carrier, warehouse_city, ship_status, shipped_at, delivered_at, shipping_fee) VALUES
(1, 1001, 'SFExpress',   'Shanghai',  'Delivered', '2026-01-15 16:00:00', '2026-01-16 14:20:00', 0.00),
(2, 1002, 'JDLogistics', 'Shenzhen',  'Delivered', '2026-01-22 18:00:00', '2026-01-24 11:10:00', 15.00),
(3, 1003, 'SFExpress',   'Shanghai',  'Delivered', '2026-02-04 15:00:00', '2026-02-05 17:30:00', 0.00),
(4, 1004, 'YTO',         'Shenzhen',  'Returned',  '2026-02-12 09:00:00', '2026-02-15 10:00:00', 18.00),
(5, 1005, 'JDLogistics', 'Beijing',   'Delivered', '2026-02-19 20:00:00', '2026-02-21 09:45:00', 12.00),
(6, 1006, 'ZTO',         'Chengdu',   'Delivered', '2026-03-03 17:00:00', '2026-03-05 16:00:00', 10.00),
(7, 1008, 'SFExpress',   'Shanghai',  'Delivered', '2026-03-18 17:30:00', '2026-03-19 12:15:00', 0.00),
(8, 1009, 'SFExpress',   'Shanghai',  'InTransit', '2026-04-03 08:30:00', NULL,                  12.00),
(9, 1010, 'JDLogistics', 'Shanghai',  'Delivered', '2026-04-09 19:00:00', '2026-04-11 10:30:00', 0.00);

INSERT INTO refunds (refund_id, order_id, refund_reason, refund_amount, refund_status, requested_at) VALUES
(1, 1004, 'DamagedInTransit', 1699.00, 'Approved', '2026-02-16 09:30:00'),
(2, 1005, 'SizeMismatch',     899.00,  'Rejected', '2026-02-25 14:10:00');

INSERT INTO marketing_campaigns (campaign_id, campaign_name, channel, budget, start_date, end_date, campaign_status) VALUES
(1, 'Spring Tech Launch',     'Douyin',      120000.00, '2026-01-01', '2026-02-28', 'Completed'),
(2, 'Smart Home Festival',    'Xiaohongshu', 85000.00,  '2026-01-15', '2026-03-31', 'Completed'),
(3, 'VIP Loyalty Retention',  'Email',       25000.00,  '2026-03-01', '2026-04-30', 'Active'),
(4, 'Q2 Brand Search Boost',  'SearchAds',   95000.00,  '2026-04-01', '2026-06-30', 'Active');

INSERT INTO campaign_attributions (attribution_id, campaign_id, order_id, attributed_revenue, touchpoint_type) VALUES
(1, 1, 1001, 6998.00, 'LastClick'),
(2, 2, 1002, 2399.00, 'FirstClick'),
(3, 1, 1003, 5799.00, 'LastClick'),
(4, 2, 1004, 1699.00, 'Assisted'),
(5, 3, 1008, 8000.00, 'LastClick'),
(6, 4, 1009, 1498.00, 'FirstClick'),
(7, 3, 1010, 2548.00, 'LastClick');
