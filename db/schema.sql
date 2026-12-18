-- Inventory schema (standard, public). Same as docs/SCHEMA.md.
DROP TABLE IF EXISTS stock_movements, purchase_orders, suppliers, stock_levels,
    warehouses, products, categories CASCADE;

CREATE TABLE categories (
    category_id   SERIAL PRIMARY KEY,
    category_name VARCHAR(100) NOT NULL UNIQUE
);

CREATE TABLE products (
    product_id     SERIAL PRIMARY KEY,
    sku            VARCHAR(50)  NOT NULL UNIQUE,
    product_name   VARCHAR(200) NOT NULL,
    category_id    INT NOT NULL REFERENCES categories(category_id),
    unit           VARCHAR(20)  NOT NULL DEFAULT 'pcs',
    unit_cost      NUMERIC(10,2) NOT NULL,
    reorder_level  INT NOT NULL DEFAULT 0,
    status         VARCHAR(20) NOT NULL DEFAULT 'active'
                   CHECK (status IN ('active','discontinued'))
);

CREATE TABLE warehouses (
    warehouse_id   SERIAL PRIMARY KEY,
    warehouse_name VARCHAR(100) NOT NULL,
    city           VARCHAR(100),
    warehouse_type VARCHAR(20) NOT NULL CHECK (warehouse_type IN ('central','regional','store'))
);

CREATE TABLE stock_levels (
    warehouse_id   INT NOT NULL REFERENCES warehouses(warehouse_id),
    product_id     INT NOT NULL REFERENCES products(product_id),
    quantity       INT NOT NULL DEFAULT 0 CHECK (quantity >= 0),
    last_updated   TIMESTAMP NOT NULL,
    PRIMARY KEY (warehouse_id, product_id)
);

CREATE TABLE suppliers (
    supplier_id    SERIAL PRIMARY KEY,
    supplier_name  VARCHAR(200) NOT NULL,
    country        VARCHAR(100),
    lead_time_days INT NOT NULL DEFAULT 7
);

CREATE TABLE purchase_orders (
    po_id          SERIAL PRIMARY KEY,
    supplier_id    INT NOT NULL REFERENCES suppliers(supplier_id),
    warehouse_id   INT NOT NULL REFERENCES warehouses(warehouse_id),
    product_id     INT NOT NULL REFERENCES products(product_id),
    quantity       INT NOT NULL CHECK (quantity > 0),
    unit_cost      NUMERIC(10,2) NOT NULL,
    order_date     DATE NOT NULL,
    expected_date  DATE NOT NULL,
    received_date  DATE,
    status         VARCHAR(20) NOT NULL
                   CHECK (status IN ('ordered','received','cancelled'))
);

CREATE TABLE stock_movements (
    movement_id    SERIAL PRIMARY KEY,
    product_id     INT NOT NULL REFERENCES products(product_id),
    warehouse_id   INT NOT NULL REFERENCES warehouses(warehouse_id),
    txn_type       VARCHAR(10) NOT NULL CHECK (txn_type IN ('IN','OUT','ADJUST')),
    quantity       INT NOT NULL,
    txn_date       TIMESTAMP NOT NULL,
    reference      VARCHAR(50)
);
