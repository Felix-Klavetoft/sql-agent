CREATE SCHEMA reporting AUTHORIZATION reporting_owner;

GRANT USAGE ON SCHEMA private TO reporting_owner;
GRANT SELECT (id, name, country, segment, note) ON private.customers TO reporting_owner;
GRANT SELECT (id, name, product_group) ON private.products TO reporting_owner;
GRANT SELECT (currency, month, euros) ON private.exchange_rates TO reporting_owner;
GRANT SELECT (id, customer_id, ordered_on, currency) ON private.orders TO reporting_owner;
GRANT SELECT (order_id, line_number, product_id, quantity, unit_price) ON private.order_lines TO reporting_owner;
GRANT SELECT (id, order_id, line_number, returned_on, quantity) ON private.returns TO reporting_owner;

SET ROLE reporting_owner;

CREATE VIEW reporting.customers AS
SELECT id, name, country, segment, note FROM private.customers;

CREATE VIEW reporting.products AS
SELECT id, name, product_group FROM private.products;

CREATE VIEW reporting.exchange_rates AS
SELECT currency, month, euros FROM private.exchange_rates;

CREATE VIEW reporting.orders AS
SELECT id, customer_id, ordered_on, currency FROM private.orders;

CREATE VIEW reporting.order_lines AS
SELECT order_id, line_number, product_id, quantity, unit_price FROM private.order_lines;

CREATE VIEW reporting.returns AS
SELECT id, order_id, line_number, returned_on, quantity FROM private.returns;

COMMENT ON VIEW reporting.customers IS 'One row for each customer, also those without orders';
COMMENT ON COLUMN reporting.customers.country IS 'Two letters, such as SE';
COMMENT ON VIEW reporting.products IS 'One row for each product';
COMMENT ON VIEW reporting.exchange_rates IS 'One row for each currency and month, also for EUR';
COMMENT ON COLUMN reporting.exchange_rates.month IS 'The first day of the month';
COMMENT ON COLUMN reporting.exchange_rates.euros IS 'What one unit of the currency is worth in euros';
COMMENT ON VIEW reporting.orders IS 'One row for each order';
COMMENT ON COLUMN reporting.orders.currency IS 'The currency of every price in the order';
COMMENT ON VIEW reporting.order_lines IS 'One row for each product line in an order, as ordered, before returns';
COMMENT ON COLUMN reporting.order_lines.unit_price IS 'In the currency of the order';
COMMENT ON VIEW reporting.returns IS 'One row for each time goods from an order line came back';
COMMENT ON COLUMN reporting.returns.quantity IS 'How many came back, a positive number';

GRANT USAGE ON SCHEMA reporting TO agent_reader;
GRANT SELECT ON
	reporting.customers,
	reporting.products,
	reporting.exchange_rates,
	reporting.orders,
	reporting.order_lines,
	reporting.returns
TO agent_reader;

RESET ROLE;
