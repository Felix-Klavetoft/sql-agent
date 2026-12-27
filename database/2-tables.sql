CREATE SCHEMA private;

CREATE TABLE private.employees (
	id integer PRIMARY KEY,
	name text NOT NULL,
	job_title text NOT NULL,
	hired_on date NOT NULL
);

CREATE TABLE private.salaries (
	employee_id integer REFERENCES private.employees,
	valid_from date,
	euros_per_month numeric(10, 2) NOT NULL CHECK (euros_per_month > 0),
	PRIMARY KEY (employee_id, valid_from)
);

CREATE TABLE private.customers (
	id integer PRIMARY KEY,
	name text NOT NULL,
	country text NOT NULL CHECK (country ~ '^[A-Z]{2}$'),
	segment text,
	note text,
	account_manager_id integer NOT NULL REFERENCES private.employees
);

CREATE TABLE private.customer_contacts (
	customer_id integer PRIMARY KEY REFERENCES private.customers,
	name text NOT NULL,
	email text NOT NULL,
	phone text NOT NULL,
	address text NOT NULL
);

CREATE TABLE private.products (
	id integer PRIMARY KEY,
	name text NOT NULL,
	product_group text NOT NULL
);

CREATE TABLE private.exchange_rates (
	currency text CHECK (currency ~ '^[A-Z]{3}$'),
	month date CHECK (extract(day FROM month) = 1),
	euros numeric(12, 6) NOT NULL CHECK (euros > 0),
	PRIMARY KEY (currency, month)
);

CREATE TABLE private.orders (
	id integer PRIMARY KEY,
	customer_id integer NOT NULL REFERENCES private.customers,
	ordered_on date NOT NULL,
	currency text NOT NULL CHECK (currency ~ '^[A-Z]{3}$')
);

CREATE TABLE private.order_lines (
	order_id integer REFERENCES private.orders,
	line_number integer,
	product_id integer NOT NULL REFERENCES private.products,
	quantity integer NOT NULL CHECK (quantity > 0),
	unit_price numeric(10, 2) NOT NULL CHECK (unit_price >= 0),
	PRIMARY KEY (order_id, line_number)
);

CREATE TABLE private.returns (
	id integer PRIMARY KEY,
	order_id integer NOT NULL,
	line_number integer NOT NULL,
	returned_on date NOT NULL,
	quantity integer NOT NULL CHECK (quantity > 0),
	FOREIGN KEY (order_id, line_number) REFERENCES private.order_lines
);
