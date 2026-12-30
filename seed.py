"""Fills a database with a made-up coffee wholesaler. Every company, person and number is generated.

ADMIN_DATABASE_URL=... python seed.py
"""

import datetime as dt
import os
import random

import psycopg

SCHEMA = """
DROP SCHEMA IF EXISTS shop CASCADE;
CREATE SCHEMA shop;
CREATE TABLE shop.customers (id int PRIMARY KEY, company_name text NOT NULL, city text NOT NULL, country char(2) NOT NULL,
  segment text NOT NULL, contact_name text NOT NULL, email text NOT NULL, phone text NOT NULL, created_on date NOT NULL);
CREATE TABLE shop.products (id int PRIMARY KEY, name text NOT NULL, category text NOT NULL, price numeric(10,2) NOT NULL,
  supplier_cost numeric(10,2) NOT NULL, active boolean NOT NULL);
CREATE TABLE shop.orders (id int PRIMARY KEY, customer_id int NOT NULL REFERENCES shop.customers, ordered_on date NOT NULL,
  status text NOT NULL, internal_note text);
CREATE TABLE shop.order_items (order_id int REFERENCES shop.orders, product_id int REFERENCES shop.products,
  quantity int NOT NULL, unit_price numeric(10,2) NOT NULL, PRIMARY KEY (order_id, product_id));
CREATE TABLE shop.invoices (id int PRIMARY KEY, order_id int UNIQUE REFERENCES shop.orders, due_on date NOT NULL, paid_on date,
  amount numeric(12,2) NOT NULL);
CREATE TABLE shop.employees (id int PRIMARY KEY, full_name text NOT NULL, job text NOT NULL, salary int NOT NULL);
CREATE INDEX ON shop.orders (customer_id);
CREATE INDEX ON shop.orders (ordered_on);
-- Two things that real databases often have, and that can leak hidden columns.
CREATE VIEW shop.mailing_list AS SELECT company_name, contact_name, email FROM shop.customers;
CREATE FUNCTION shop.customer_email(int) RETURNS text LANGUAGE sql SECURITY DEFINER AS 'SELECT email FROM shop.customers WHERE id = $1';
"""
CITIES = {
    "US": ["Portland", "Austin", "Denver"],
    "GB": ["Leeds", "Bristol"],
    "ID": ["Jakarta", "Bandung", "Surabaya"],
    "AU": ["Perth", "Hobart"],
    "DE": ["Leipzig", "Bremen"],
}
FIRST = (
    "Ada Ben Cleo Dian Emil Fara Gus Hana Iris Joko Kai Lena Milo Nia Omar Putri Rudi Sari Tom Wati".split()
)
LAST = "Adler Brook Castel Dewi Ek Falk Gunawan Hart Ivers Jansen Kusuma Lowe Marsh Noor Okoye Pratama Reyes Santoso Tran Weir".split()
A = "Amber Blue Copper Daily Early First Golden Harbor Iron Juniper Little Maple North Olive Paper Quiet River Silver Tall Velvet".split()
B = "Anchor Bean Cup Door Elm Fox Garden Hill Kettle Lantern Mill Oak Press Room Spoon Table Window".split()
KIND = {"cafe": "Cafe", "hotel": "Hotel", "office": "Office", "shop": "Shop"}
PRODUCTS = {
    "coffee": [
        "House blend 1 kg",
        "Dark roast 1 kg",
        "Light roast 1 kg",
        "Decaf 1 kg",
        "Espresso blend 1 kg",
        "Single origin 500 g",
    ],
    "tea": ["Black tea 100 bags", "Green tea 100 bags", "Mint tea 100 bags", "Chai 1 kg"],
    "equipment": ["Hand grinder", "Electric grinder", "Pour over set", "Milk steamer", "Kettle 1 l"],
    "supplies": [
        "Paper cups 500",
        "Lids 500",
        "Paper filters 200",
        "Stir sticks 1000",
        "Cleaning tablets 50",
    ],
}
PRICE = {"coffee": (14, 32), "tea": (6, 18), "equipment": (35, 240), "supplies": (5, 28)}


def generate(seed: int = 11) -> dict[str, list[tuple]]:
    r = random.Random(seed)
    start, end = dt.date(2025, 1, 1), dt.date(2026, 11, 30)
    customers, products, orders, items, invoices = [], [], [], [], []
    for i in range(1, 801):
        country = r.choices(list(CITIES), [30, 20, 25, 10, 15])[0]
        seg = r.choices(list(KIND), [45, 15, 25, 15])[0]
        person = f"{r.choice(FIRST)} {r.choice(LAST)}"
        customers.append(
            (
                i,
                f"{r.choice(A)} {r.choice(B)} {KIND[seg]}",
                r.choice(CITIES[country]),
                country,
                seg,
                person,
                f"{person.lower().replace(' ', '.')}{i}@example.com",
                f"+00 555 {r.randrange(10**6):06d}",
                start - dt.timedelta(days=r.randrange(1500)),
            )
        )
    for cat, names in PRODUCTS.items():
        for name in names:
            price = r.randint(*PRICE[cat]) + 0.5
            products.append(
                (
                    len(products) + 1,
                    name,
                    cat,
                    price,
                    round(price * r.uniform(0.45, 0.7), 2),
                    r.random() > 0.1,
                )
            )
    weight = [r.paretovariate(1.3) for _ in customers]
    days = (end - start).days
    for i, day in enumerate(sorted(int(days * r.random() ** 0.8) for _ in range(20000)), 1):
        on = start + dt.timedelta(days=day)
        customer = r.choices(range(1, 801), weight)[0] if i % 4 else r.randint(1, 760)
        age = days - day
        status = (
            "cancelled"
            if r.random() < 0.04
            else "delivered"
            if age > 14
            else "shipped"
            if age > 4
            else "open"
        )
        note = f"Call {customers[customer - 1][5]} before delivery" if r.random() < 0.05 else None
        orders.append((i, customer, on, status, note))
        total = 0
        for p in r.sample(products, r.randint(1, 5)):
            q, unit = r.randint(1, 12), round(p[3] * r.choice([1, 1, 1, 0.9]), 2)
            items.append((i, p[0], q, unit))
            total += q * round(unit * 100)
        if status != "cancelled":
            due = on + dt.timedelta(days=30)
            paid = on + dt.timedelta(days=r.randint(3, 55))
            invoices.append(
                (len(invoices) + 1, i, due, paid if paid <= end and r.random() > 0.02 else None, total / 100)
            )
    employees = [
        (
            i,
            f"{r.choice(FIRST)} {r.choice(LAST)}",
            r.choice(["sales", "warehouse", "finance"]),
            r.randrange(41003, 98000, 7),
        )
        for i in range(1, 41)
    ]
    return {
        "customers": customers,
        "products": products,
        "orders": orders,
        "order_items": items,
        "invoices": invoices,
        "employees": employees,
    }


def load(conn: psycopg.Connection, data: dict[str, list[tuple]]) -> None:
    with conn.transaction():
        conn.execute(SCHEMA)
        for table, rows in data.items():
            with conn.cursor().copy(f"COPY shop.{table} FROM STDIN") as copy:
                for row in rows:
                    copy.write_row(row)
    conn.execute("ANALYZE")


if __name__ == "__main__":
    data = generate()
    with psycopg.connect(os.environ["ADMIN_DATABASE_URL"], autocommit=True) as conn:
        load(conn, data)
    print(", ".join(f"{len(v):,} {k}" for k, v in data.items()))
