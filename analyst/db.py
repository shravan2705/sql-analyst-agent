"""A made-up online shop in SQLite, and a read-only way to query it.

Everything here is generated from a fixed seed: no real customers, products or orders.
"""
from __future__ import annotations

import random
import sqlite3
from datetime import date, timedelta
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "shop.db"

REGIONS = ["North", "South", "East", "West"]
CATALOG = {
    "Electronics": [("Wireless Earbuds", 59.0), ("USB-C Hub", 34.0), ("Smart Watch", 199.0), ("Laptop Stand", 45.0),
                    ("Mechanical Keyboard", 89.0)],
    "Home": [("Desk Lamp", 29.0), ("Coffee Grinder", 49.0), ("Air Purifier", 149.0), ("Throw Blanket", 39.0),
             ("Plant Pot Set", 24.0)],
    "Books": [("Cloud Patterns", 42.0), ("Python Recipes", 38.0), ("The Kubernetes Field Guide", 47.0),
              ("Data at Scale", 51.0), ("Design for Humans", 33.0)],
    "Sports": [("Yoga Mat", 27.0), ("Running Belt", 19.0), ("Water Bottle", 15.0), ("Resistance Bands", 22.0),
               ("Trail Backpack", 79.0)],
}

SCHEMA = """
CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT NOT NULL, region TEXT NOT NULL, signup_date TEXT NOT NULL);
CREATE TABLE products  (id INTEGER PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL, list_price REAL NOT NULL);
CREATE TABLE orders    (id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL REFERENCES customers(id),
                        order_date TEXT NOT NULL, status TEXT NOT NULL CHECK (status IN ('completed','refunded','cancelled')));
CREATE TABLE order_items (order_id INTEGER NOT NULL REFERENCES orders(id), product_id INTEGER NOT NULL REFERENCES products(id),
                          quantity INTEGER NOT NULL, unit_price REAL NOT NULL);
"""


def build(path: Path = DEFAULT_DB, seed: int = 42) -> Path:
    """Create the demo database (about 1,500 orders across 2026). Safe to call again: it rebuilds."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    rng = random.Random(seed)
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    for cid in range(1, 201):
        signup = date(2025, 1, 1) + timedelta(days=rng.randrange(0, 600))
        con.execute("INSERT INTO customers VALUES (?,?,?,?)",
                    (cid, f"Customer {cid:03d}", rng.choices(REGIONS, [4, 2, 3, 3])[0], signup.isoformat()))
    pid = 0
    for category, items in CATALOG.items():
        for name, price in items:
            pid += 1
            con.execute("INSERT INTO products VALUES (?,?,?,?)", (pid, name, category, price))
    for oid in range(1, 1501):
        day = date(2026, 1, 1) + timedelta(days=rng.randrange(0, 334))       # Jan 1 - Nov 30, 2026
        status = rng.choices(["completed", "refunded", "cancelled"], [88, 7, 5])[0]
        con.execute("INSERT INTO orders VALUES (?,?,?,?)", (oid, rng.randrange(1, 201), day.isoformat(), status))
        for _ in range(rng.choice([1, 1, 2, 3])):
            p = rng.randrange(1, pid + 1)
            list_price = con.execute("SELECT list_price FROM products WHERE id=?", (p,)).fetchone()[0]
            discount = rng.choice([1.0, 1.0, 1.0, 0.9, 0.8])                   # sale prices differ from list price
            con.execute("INSERT INTO order_items VALUES (?,?,?,?)",
                        (oid, p, rng.choice([1, 1, 1, 2, 3]), round(list_price * discount, 2)))
    con.commit()
    con.close()
    return path


# --- read-only access ----------------------------------------------------------------------------
ALLOWED = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, getattr(sqlite3, "SQLITE_RECURSIVE", 33)}
MAX_ROWS = 50
MAX_STEPS = 2_000_000        # SQLite VM steps (checked every 1,000) before a query is cancelled


class QueryError(Exception):
    pass


class ReadOnlyDB:
    """Three layers of protection: the file is opened read-only, an authorizer allows only
    reads, and a progress handler cancels queries that run too long."""

    def __init__(self, path: Path = DEFAULT_DB):
        if not Path(path).exists():
            build(path)
        self.con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        self.con.set_authorizer(lambda action, *_: sqlite3.SQLITE_OK if action in ALLOWED else sqlite3.SQLITE_DENY)
        self.left = 0
        self.con.set_progress_handler(self._tick, 1000)

    def _tick(self):
        self.left -= 1
        return 1 if self.left < 0 else 0           # non-zero cancels the running query

    def query(self, sql: str):
        """Run one SELECT. Returns (columns, rows, truncated)."""
        if ";" in sql.strip().rstrip(";"):
            raise QueryError("only one statement per query")
        self.left = MAX_STEPS // 1000
        try:
            cur = self.con.execute(sql)
            cols = [d[0] for d in cur.description or []]
            rows = cur.fetchmany(MAX_ROWS + 1)
        except sqlite3.DatabaseError as exc:
            msg = str(exc)
            if "not authorized" in msg:
                msg = "not authorized: this connection is read-only (SELECT only)"
            elif "interrupted" in msg:
                msg = "query cancelled: it ran too long. Add filters or aggregate first"
            raise QueryError(msg) from None
        return cols, rows[:MAX_ROWS], len(rows) > MAX_ROWS

    def tables(self):
        return [r[0] for r in self.con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]

    def table_sql(self, table: str) -> str:
        row = self.con.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        if not row:
            raise QueryError(f"no such table: {table}. Tables: {', '.join(self.tables())}")
        return row[0]
