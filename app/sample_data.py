from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    country TEXT NOT NULL,
    signup_date TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY,
    sku TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    unit_price_cents INTEGER NOT NULL CHECK (unit_price_cents > 0)
);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL,
    product_id INTEGER NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    total_cents INTEGER NOT NULL CHECK (total_cents > 0),
    status TEXT NOT NULL CHECK (status IN ('completed', 'pending', 'refunded')),
    order_date TEXT NOT NULL,
    FOREIGN KEY (customer_id) REFERENCES customers(id),
    FOREIGN KEY (product_id) REFERENCES products(id)
);

CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL,
    method TEXT NOT NULL CHECK (method IN ('card', 'bank_transfer', 'wallet')),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    paid_at TEXT NOT NULL,
    FOREIGN KEY (order_id) REFERENCES orders(id)
);
"""

CUSTOMERS = [
    (1, "Aarav Mehta", "aarav@example.com", "India", "2025-01-10"),
    (2, "Elena Vance", "elena@example.com", "USA", "2025-01-18"),
    (3, "Kenji Sato", "kenji@example.com", "Japan", "2025-02-02"),
    (4, "Maya Lin", "maya@example.com", "Singapore", "2025-02-14"),
    (5, "Lucas Weber", "lucas@example.com", "Germany", "2025-03-01"),
    (6, "Nora Patel", "nora@example.com", "UK", "2025-03-19"),
]

PRODUCTS = [
    (1, "EL-100", "Mechanical Keyboard", "electronics", 12000),
    (2, "EL-200", "4K Monitor", "electronics", 35000),
    (3, "EL-300", "USB-C Dock", "electronics", 8500),
    (4, "BK-100", "Database Internals", "books", 4500),
    (5, "BK-200", "Designing Data Systems", "books", 5500),
    (6, "OF-100", "Ergonomic Chair", "office", 28000),
    (7, "OF-200", "Standing Desk Lamp", "office", 6500),
]

PAYMENT_METHODS = ("card", "bank_transfer", "wallet")
ORDER_STATUSES = ("completed", "completed", "completed", "pending", "refunded")


def seed_sample_database(db_path: str | Path) -> Path:
    """Idempotently create and populate the synthetic SQLMind commerce SQLite database."""
    target = Path(db_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target))
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(SCHEMA_SQL)

        existing = conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
        if existing == 0:
            conn.executemany(
                "INSERT INTO customers (id, name, email, country, signup_date) "
                "VALUES (?, ?, ?, ?, ?)",
                CUSTOMERS,
            )
            conn.executemany(
                "INSERT INTO products (id, sku, name, category, unit_price_cents) "
                "VALUES (?, ?, ?, ?, ?)",
                PRODUCTS,
            )

            price_by_id = {p[0]: p[4] for p in PRODUCTS}
            orders: list[tuple[int, int, int, int, int, str, str]] = []
            payments: list[tuple[int, int, str, int, str]] = []
            payment_id = 1

            for order_id in range(1, 151):
                customer_id = ((order_id - 1) % len(CUSTOMERS)) + 1
                product_id = ((order_id * 3 - 1) % len(PRODUCTS)) + 1
                quantity = ((order_id - 1) % 3) + 1
                total_cents = price_by_id[product_id] * quantity
                status = ORDER_STATUSES[(order_id - 1) % len(ORDER_STATUSES)]
                month = ((order_id - 1) % 9) + 1
                day = ((order_id - 1) % 27) + 1
                order_date = f"2025-{month:02d}-{day:02d}"
                orders.append(
                    (order_id, customer_id, product_id, quantity, total_cents, status, order_date)
                )
                if status == "completed":
                    method = PAYMENT_METHODS[(order_id - 1) % len(PAYMENT_METHODS)]
                    payments.append(
                        (payment_id, order_id, method, total_cents, f"{order_date}T12:00:00Z")
                    )
                    payment_id += 1

            conn.executemany(
                "INSERT INTO orders "
                "(id, customer_id, product_id, quantity, total_cents, status, order_date) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                orders,
            )
            conn.executemany(
                "INSERT INTO payments (id, order_id, method, amount_cents, paid_at) "
                "VALUES (?, ?, ?, ?, ?)",
                payments,
            )
            conn.commit()
    finally:
        conn.close()
    return target.resolve()


def main() -> None:
    parser = argparse.ArgumentParser(description="Create or verify the synthetic SQLMind database.")
    parser.add_argument("--path", default="data/sample.db", help="Target SQLite database path")
    args = parser.parse_args()
    resolved = seed_sample_database(args.path)
    print(f"Sample database ready: {resolved}")


if __name__ == "__main__":
    main()
