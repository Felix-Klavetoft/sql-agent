CREATE SCHEMA private;
CREATE SCHEMA reporting;

CREATE TABLE private.customers AS
SELECT
	id,
	(ARRAY['Birch', 'Harbor', 'Lantern', 'Meadow', 'Pebble', 'Quarry', 'Saffron', 'Willow'])[1 + (id - 1) / 5]
	|| ' ' || (ARRAY['Bistro', 'Canteen', 'Grocery', 'Hotel', 'Kiosk'])[1 + (id - 1) % 5] AS name,
	(ARRAY['SE', 'SE', 'NO', 'DK', 'FI'])[1 + id * 7 / 3 % 5] AS country
FROM generate_series(1, 40) AS id;

CREATE TABLE private.products (id integer, name text, product_group text, price numeric(8, 2));
INSERT INTO private.products VALUES
	(1, 'Dark roast 1 kg', 'Coffee', 14.50),
	(2, 'Light roast 1 kg', 'Coffee', 15.20),
	(3, 'Decaf 500 g', 'Coffee', 9.80),
	(4, 'Green tea 100 bags', 'Tea', 7.40),
	(5, 'Black tea 100 bags', 'Tea', 6.90),
	(6, 'Herbal tea 50 bags', 'Tea', 5.60),
	(7, 'Paper cups 500', 'Disposables', 21.00),
	(8, 'Napkins 1000', 'Disposables', 12.30),
	(9, 'Lids 500', 'Disposables', 11.10),
	(10, 'Oat biscuits 5 kg', 'Snacks', 32.00),
	(11, 'Chocolate bars 48', 'Snacks', 38.40),
	(12, 'Salted nuts 3 kg', 'Snacks', 29.70);

CREATE TABLE private.order_lines AS
WITH lines AS (
	SELECT
		n AS id,
		DATE '2026-01-01' + mod(abs(hashint4extended(n, 1)), 287)::integer AS day,
		1 + mod(abs(hashint4extended(n, 2)), 40)::integer AS customer_id,
		1 + mod(abs(hashint4extended(n, 3)), 12)::integer AS product_id,
		(1 + mod(abs(hashint4extended(n, 4)), 24))::integer * CASE WHEN n % 40 = 0 THEN -1 ELSE 1 END AS quantity
	FROM generate_series(1, 2400) AS n
)
SELECT
	id,
	day,
	customer_id,
	product_id,
	CASE WHEN day >= DATE '2026-07-01' AND customer_id % 7 = 0 THEN sign(quantity)::integer ELSE quantity END AS quantity
FROM lines
WHERE NOT (day >= DATE '2026-07-01' AND customer_id IN (11, 23, 34));

CREATE VIEW reporting.customers AS SELECT id, name, country FROM private.customers;
CREATE VIEW reporting.products AS SELECT id, name, product_group FROM private.products;
CREATE VIEW reporting.revenue AS
SELECT l.id, l.day, l.customer_id, l.product_id, l.quantity, l.quantity * p.price AS amount
FROM private.order_lines l JOIN private.products p ON p.id = l.product_id;

COMMENT ON VIEW reporting.customers IS 'One row for each customer';
COMMENT ON VIEW reporting.products IS 'One row for each product';
COMMENT ON VIEW reporting.revenue IS 'One row for each order line, also returns';
COMMENT ON COLUMN reporting.revenue.day IS 'Order date';
COMMENT ON COLUMN reporting.revenue.quantity IS 'Negative for a return';
COMMENT ON COLUMN reporting.revenue.amount IS 'Euros, negative for a return';

CREATE ROLE reader LOGIN PASSWORD 'reader';
ALTER ROLE reader SET default_transaction_read_only = on;
ALTER ROLE reader SET statement_timeout = '10s';
REVOKE ALL ON DATABASE wholesaler FROM PUBLIC;
GRANT CONNECT ON DATABASE wholesaler TO reader;
GRANT USAGE ON SCHEMA reporting TO reader;
GRANT SELECT ON ALL TABLES IN SCHEMA reporting TO reader;
