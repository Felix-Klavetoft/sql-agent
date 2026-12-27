INSERT INTO private.employees VALUES
	(1, 'restricted Vera', 'restricted sales lead', '2019-03-01'),
	(2, 'restricted Otto', 'restricted seller', '2023-08-14');

INSERT INTO private.salaries VALUES
	(1, '2025-01-01', 98765.41),
	(1, '2026-01-01', 98765.42),
	(2, '2026-01-01', 98765.43);

INSERT INTO private.customers VALUES
	(1, 'Birch Bistro', 'SE', 'Restaurant', 'Delivery before nine', 1),
	(2, 'Harbor Hotel', 'NO', 'Hotel', NULL, 1),
	(3, 'Quarry Kiosk', 'FI', NULL, NULL, 2);

INSERT INTO private.customer_contacts VALUES
	(1, 'restricted Ida', 'restricted-1@example.com', 'restricted 0001', 'restricted street 1'),
	(2, 'restricted Nils', 'restricted-2@example.com', 'restricted 0002', 'restricted street 2'),
	(3, 'restricted Aino', 'restricted-3@example.com', 'restricted 0003', 'restricted street 3');

INSERT INTO private.products VALUES
	(1, 'Dark roast 1 kg', 'Coffee'),
	(2, 'Green tea 100 bags', 'Tea');

INSERT INTO private.exchange_rates VALUES
	('EUR', '2026-09-01', 1),
	('SEK', '2026-09-01', 0.09);

INSERT INTO private.orders VALUES
	(1, 1, '2026-09-30', 'SEK'),
	(2, 2, '2026-09-30', 'EUR');

INSERT INTO private.order_lines VALUES
	(1, 1, 1, 10, 149.00),
	(1, 2, 2, 4, 79.50),
	(2, 1, 1, 6, 14.50);

INSERT INTO private.returns VALUES (1, 1, 1, '2026-10-02', 2);

SELECT lo_from_bytea(4242, 'restricted large object');

ANALYZE;
