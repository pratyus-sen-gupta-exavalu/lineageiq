"""Create a small sample sales model in workspace.sales_demo for testing LineageIQ.

    python samples/databricks/create_sales_demo.py     # uses the Databricks settings in .env
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
from lineageiq.config import Config
from lineageiq.store import DatabricksStore

S = "workspace.sales_demo"
customers = [
    (1, "asha rao", "Asha.Rao@example.com", "South", "E", "2024-01-05"), (2, "liam chen", "liam.chen@example.com", "West", "S", "2024-01-11"),
    (3, "maria lopez", "Maria@Example.com", "West", "M", "2024-02-02"), (4, "omar haddad", "omar.h@example.com", "North", "S", "2024-02-19"),
    (5, "priya nair", "priya.nair@example.com", "South", "M", "2024-03-03"), (6, "jonas berg", "jonas@example.com", "North", "E", "2024-03-21"),
    (7, "sofia rossi", "Sofia.Rossi@example.com", "East", "S", "2024-04-08"), (8, "kenji sato", "kenji@example.com", "East", "M", "2024-04-30"),
    (9, "fatima ali", "fatima.ali@example.com", "South", "S", "2024-05-14"), (10, "noah miller", "noah@example.com", "West", "E", "2024-06-01"),
]
products = [(101, "Laptop Pro 14", "Computers", 1499.00), (102, "Wireless Mouse", "Accessories", 29.99),
            (103, "4K Monitor", "Displays", 399.00), (104, "USB-C Dock", "Accessories", 149.00),
            (105, "Mechanical Keyboard", "Accessories", 119.00), (106, "Tablet 11", "Computers", 649.00)]
statuses = ["completed", "completed", "completed", "shipped", "cancelled"]
orders = []
for i in range(1, 41):
    orders.append((1000 + i, (i * 7) % 10 + 1, 101 + (i * 5) % 6, f"2025-{(i % 6) + 1:02d}-{(i * 3) % 27 + 1:02d} {8 + i % 10:02d}:15:00",
                   1 + i % 4, products[(i * 5) % 6][3], [0, 5, 10, 0, 15][i % 5], statuses[i % 5]))


def q(v):
    return "NULL" if v is None else str(v) if isinstance(v, (int, float)) else "'" + str(v).replace("'", "''") + "'"


def values(rows):
    return ",\n".join("(" + ", ".join(q(v) for v in r) + ")" for r in rows)


stmts = [
    f"CREATE SCHEMA IF NOT EXISTS {S} COMMENT 'Sample data for testing LineageIQ'",
    f"""CREATE OR REPLACE TABLE {S}.raw_customers (customer_id INT, customer_name STRING, email STRING, region STRING,
        segment_code STRING, created_at DATE) COMMENT 'Raw customer master'""",
    f"INSERT INTO {S}.raw_customers VALUES {values(customers)}",
    f"""CREATE OR REPLACE TABLE {S}.raw_products (product_id INT, product_name STRING, category STRING, list_price DECIMAL(10,2))
        COMMENT 'Raw product catalogue'""",
    f"INSERT INTO {S}.raw_products VALUES {values(products)}",
    f"""CREATE OR REPLACE TABLE {S}.raw_orders (order_id INT, customer_id INT, product_id INT, order_ts TIMESTAMP, quantity INT,
        unit_price DECIMAL(10,2), discount_pct DECIMAL(5,2), status STRING) COMMENT 'Raw order lines'""",
    f"INSERT INTO {S}.raw_orders VALUES {values(orders)}",
    f"""CREATE OR REPLACE VIEW {S}.stg_customers AS
        SELECT c.customer_id, initcap(c.customer_name) AS customer_name, lower(c.email) AS email, c.region,
               CASE c.segment_code WHEN 'E' THEN 'Enterprise' WHEN 'M' THEN 'Mid-market' ELSE 'SMB' END AS customer_segment,
               c.created_at AS customer_since
        FROM {S}.raw_customers c""",
    f"""CREATE OR REPLACE VIEW {S}.stg_orders AS
        SELECT o.order_id, o.customer_id, o.product_id, CAST(o.order_ts AS DATE) AS order_date, o.quantity,
               o.unit_price * o.quantity * (1 - o.discount_pct / 100) AS net_amount, o.status
        FROM {S}.raw_orders o WHERE o.status <> 'cancelled'""",
    f"""CREATE OR REPLACE VIEW {S}.dim_customer AS
        SELECT s.customer_id, s.customer_name, s.region, s.customer_segment, s.customer_since FROM {S}.stg_customers s""",
    f"""CREATE OR REPLACE VIEW {S}.dim_product AS
        SELECT p.product_id, p.product_name, p.category, p.list_price FROM {S}.raw_products p""",
    f"""CREATE OR REPLACE VIEW {S}.fct_sales AS
        SELECT o.order_id, o.order_date, o.customer_id, o.product_id, o.quantity, o.net_amount AS revenue
        FROM {S}.stg_orders o""",
    f"""CREATE OR REPLACE VIEW {S}.rpt_revenue_by_segment AS
        SELECT c.customer_segment, c.region, p.category, SUM(f.revenue) AS total_revenue, COUNT(f.order_id) AS order_count
        FROM {S}.fct_sales f JOIN {S}.dim_customer c ON f.customer_id = c.customer_id
             JOIN {S}.dim_product p ON f.product_id = p.product_id
        GROUP BY c.customer_segment, c.region, p.category""",
    f"""CREATE OR REPLACE TABLE {S}.agg_daily_revenue COMMENT 'Daily revenue (CTAS: lineage via system tables)' AS
        SELECT f.order_date, SUM(f.revenue) AS revenue, COUNT(f.order_id) AS orders FROM {S}.fct_sales f GROUP BY f.order_date""",
]

def go(cur):
    for s in stmts:
        cur.execute(s)
        print("ok:", " ".join(s.split())[:80], flush=True)
    for t in ("raw_customers", "raw_products", "raw_orders", "stg_orders", "fct_sales", "rpt_revenue_by_segment", "agg_daily_revenue"):
        cur.execute(f"SELECT COUNT(*) FROM {S}.{t}")
        print(f"  {t}: {cur.fetchall()[0][0]} rows", flush=True)


if __name__ == "__main__":
    cfg = Config()
    DatabricksStore(cfg.catalog, cfg.schema, cfg.warehouse_id)._run(go)
