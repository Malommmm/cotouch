CREATE TABLE orders (
    id BIGINT PRIMARY KEY,
    customer_ref VARCHAR(64) NOT NULL,
    total_cents BIGINT NOT NULL,
    status VARCHAR(24) NOT NULL,
    version INT NOT NULL
);
