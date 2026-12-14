"""Create the inventory sample in workspace.inventory_demo (Databricks side of Oracle WMS -> Databricks -> Power BI).

    python samples/inventory/create_databricks.py      # uses the Databricks settings in .env

Raw landing tables hold what the (stand-in) ingestion pipeline wrote from Oracle WMS, already reshaped the way
the IntelliMap has to discover: two stock tables merged, contact names combined, CITY_STATE split.
Views on top give staging, dimensions, facts and a report view; agg_stock_by_region is a CTAS table.
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.chdir(ROOT)
from data import items, purchase_orders, stock_east, stock_west, suppliers, warehouses  # noqa: E402
from lineageiq.config import Config  # noqa: E402
from lineageiq.store import DatabricksStore  # noqa: E402

S = "workspace.inventory_demo"


def q(v):
    return "NULL" if v is None else str(v) if isinstance(v, (int, float)) else "'" + str(v).replace("'", "''") + "'"


def values(rows):
    return ",\n".join("(" + ", ".join(q(v) for v in r) + ")" for r in rows)


raw_suppliers = [(s[0], s[1], f"{s[2]} {s[3]}", s[4], s[5]) for s in suppliers]
raw_warehouses = [(w[0], w[1], w[2].split(", ")[0], w[2].split(", ")[1], w[3].title()) for w in warehouses]
raw_stock = [(*r, "East") for r in stock_east] + [(*r, "West") for r in stock_west]
raw_po = [(p[0], p[1], p[2], p[3], p[4], p[5], p[6], p[7], p[8].lower()) for p in purchase_orders]

stmts = [
    f"CREATE SCHEMA IF NOT EXISTS {S} COMMENT 'Inventory sample data for testing LineageIQ (source: Oracle WMS)'",
    f"""CREATE OR REPLACE TABLE {S}.raw_suppliers (supplier_id INT, supplier_name STRING, contact_name STRING,
        country_code STRING, rating STRING) COMMENT 'Landed from WMS.SUPPLIERS (contact_name = CONTACT_FIRST || CONTACT_LAST)'""",
    f"INSERT INTO {S}.raw_suppliers VALUES {values(raw_suppliers)}",
    f"""CREATE OR REPLACE TABLE {S}.raw_items (item_id INT, description STRING, item_group STRING, unit_of_measure STRING,
        standard_cost DECIMAL(10,2), supplier_id INT) COMMENT 'Landed from WMS.ITEMS'""",
    f"INSERT INTO {S}.raw_items VALUES {values(items)}",
    f"""CREATE OR REPLACE TABLE {S}.raw_warehouses (warehouse_code STRING, warehouse_name STRING, city STRING, state STRING,
        region STRING) COMMENT 'Landed from WMS.WAREHOUSES (CITY_STATE split into city and state)'""",
    f"INSERT INTO {S}.raw_warehouses VALUES {values(raw_warehouses)}",
    f"""CREATE OR REPLACE TABLE {S}.raw_stock_levels (warehouse_code STRING, item_id INT, on_hand_qty INT, reserved_qty INT,
        snapshot_date DATE, source_region STRING) COMMENT 'Landed from WMS.STOCK_EAST and WMS.STOCK_WEST (one table)'""",
    f"INSERT INTO {S}.raw_stock_levels VALUES {values(raw_stock)}",
    f"""CREATE OR REPLACE TABLE {S}.raw_purchase_orders (po_id INT, supplier_id INT, item_id INT, warehouse_code STRING,
        po_date DATE, ordered_qty INT, unit_cost DECIMAL(10,2), freight_amount DECIMAL(10,2), status STRING)
        COMMENT 'Landed from WMS.PURCHASE_ORDERS'""",
    f"INSERT INTO {S}.raw_purchase_orders VALUES {values(raw_po)}",
    f"""CREATE OR REPLACE VIEW {S}.stg_stock AS
        SELECT s.warehouse_code, s.item_id, s.snapshot_date, s.on_hand_qty, s.reserved_qty,
               s.on_hand_qty - s.reserved_qty AS available_qty
        FROM {S}.raw_stock_levels s""",
    f"""CREATE OR REPLACE VIEW {S}.stg_purchase_orders AS
        SELECT p.po_id, p.supplier_id, p.item_id, p.warehouse_code, p.po_date, p.ordered_qty,
               p.ordered_qty * p.unit_cost + p.freight_amount AS landed_cost, p.status
        FROM {S}.raw_purchase_orders p WHERE p.status <> 'cancelled'""",
    f"""CREATE OR REPLACE VIEW {S}.dim_item AS
        SELECT i.item_id, i.description AS item_name, i.item_group, i.unit_of_measure, i.standard_cost, i.supplier_id
        FROM {S}.raw_items i""",
    f"""CREATE OR REPLACE VIEW {S}.dim_supplier AS
        SELECT s.supplier_id, s.supplier_name, s.contact_name, s.country_code,
               CASE s.rating WHEN 'A' THEN 'Preferred' WHEN 'B' THEN 'Approved' ELSE 'On watch' END AS supplier_tier
        FROM {S}.raw_suppliers s""",
    f"""CREATE OR REPLACE VIEW {S}.dim_warehouse AS
        SELECT w.warehouse_code, w.warehouse_name, concat(w.city, ', ', w.state) AS location, w.region
        FROM {S}.raw_warehouses w""",
    f"""CREATE OR REPLACE VIEW {S}.fct_inventory AS
        SELECT st.snapshot_date, st.warehouse_code, st.item_id, st.on_hand_qty, st.available_qty,
               st.available_qty * i.standard_cost AS stock_value
        FROM {S}.stg_stock st JOIN {S}.raw_items i ON st.item_id = i.item_id""",
    f"""CREATE OR REPLACE VIEW {S}.fct_purchases AS
        SELECT p.po_id, p.po_date, p.supplier_id, p.item_id, p.warehouse_code, p.ordered_qty, p.landed_cost
        FROM {S}.stg_purchase_orders p""",
    f"""CREATE OR REPLACE VIEW {S}.rpt_supplier_spend AS
        SELECT s.supplier_name, s.country_code, s.supplier_tier, i.item_group,
               SUM(f.landed_cost) AS total_spend, COUNT(f.po_id) AS po_count
        FROM {S}.fct_purchases f JOIN {S}.dim_supplier s ON f.supplier_id = s.supplier_id
             JOIN {S}.dim_item i ON f.item_id = i.item_id
        GROUP BY s.supplier_name, s.country_code, s.supplier_tier, i.item_group""",
    f"""CREATE OR REPLACE TABLE {S}.agg_stock_by_region COMMENT 'Stock value by region and week (CTAS: lineage via system tables)' AS
        SELECT w.region, f.snapshot_date, SUM(f.stock_value) AS stock_value, SUM(f.available_qty) AS available_qty
        FROM {S}.fct_inventory f JOIN {S}.dim_warehouse w ON f.warehouse_code = w.warehouse_code
        GROUP BY w.region, f.snapshot_date""",
]


def go(cur):
    for s in stmts:
        cur.execute(s)
        print("ok:", " ".join(s.split())[:90], flush=True)
    # query every view once so Unity Catalog records column lineage for it
    for t in ("raw_suppliers", "raw_items", "raw_warehouses", "raw_stock_levels", "raw_purchase_orders", "stg_stock",
              "stg_purchase_orders", "dim_item", "dim_supplier", "dim_warehouse", "fct_inventory", "fct_purchases",
              "rpt_supplier_spend", "agg_stock_by_region"):
        cur.execute(f"SELECT COUNT(*) FROM {S}.{t}")
        print(f"  {t}: {cur.fetchall()[0][0]} rows", flush=True)


if __name__ == "__main__":
    cfg = Config()
    DatabricksStore(cfg.catalog, cfg.schema, cfg.warehouse_id)._run(go)
