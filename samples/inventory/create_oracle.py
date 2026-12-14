"""Load the WMS source schema into the local Oracle Free container (same rows as workspace.inventory_demo.raw_*).

    docker exec lineageiq-oracle createAppUser WMS Wms_pass1      # once: the WMS schema owner
    python samples/inventory/create_oracle.py

Column names follow the source system (SUPP_NO, ORD_QTY, FRT_AMT ...), stock is kept in two regional tables
and names / locations are not yet reshaped, so the IntelliMap has N:1 and 1:N mappings to find. SELECT is
granted to the ERP user, which LineageIQ connects as (ORACLE_USER), so it can read the WMS dictionary.
"""
import sys
import time
from pathlib import Path

import oracledb

sys.path.insert(0, str(Path(__file__).resolve().parent))
from data import items, purchase_orders, stock_east, stock_west, suppliers, warehouses  # noqa: E402

DSN, USER, PASSWORD, READER = "localhost:1521/FREEPDB1", "WMS", "Wms_pass1", "ERP"
for i in range(60):
    try:
        conn = oracledb.connect(user=USER, password=PASSWORD, dsn=DSN)
        break
    except Exception as e:
        print("waiting for Oracle:", str(e)[:80], flush=True)
        time.sleep(5)
else:
    sys.exit("Oracle did not come up (did you run createAppUser WMS?)")

STOCK = """CREATE TABLE {t} (
        WH_CODE VARCHAR2(5) REFERENCES WAREHOUSES(WH_CODE), ITEM_NO NUMBER(10) REFERENCES ITEMS(ITEM_NO),
        QTY_ON_HAND NUMBER(8), QTY_RESERVED NUMBER(8), SNAP_DT DATE, PRIMARY KEY (WH_CODE, ITEM_NO, SNAP_DT))"""
DDL = {
    "SUPPLIERS": """CREATE TABLE SUPPLIERS (
        SUPP_NO NUMBER(10) PRIMARY KEY, SUPP_NAME VARCHAR2(100), CONTACT_FIRST VARCHAR2(50), CONTACT_LAST VARCHAR2(50),
        COUNTRY_CD CHAR(2), RATING CHAR(1))""",
    "ITEMS": """CREATE TABLE ITEMS (
        ITEM_NO NUMBER(10) PRIMARY KEY, ITEM_DESC VARCHAR2(100), ITEM_GRP VARCHAR2(30), UOM VARCHAR2(5),
        STD_COST NUMBER(10,2), SUPP_NO NUMBER(10) REFERENCES SUPPLIERS(SUPP_NO))""",
    "WAREHOUSES": """CREATE TABLE WAREHOUSES (
        WH_CODE VARCHAR2(5) PRIMARY KEY, WH_NAME VARCHAR2(100), CITY_STATE VARCHAR2(60), REGION VARCHAR2(10))""",
    "STOCK_EAST": STOCK.format(t="STOCK_EAST"),
    "STOCK_WEST": STOCK.format(t="STOCK_WEST"),
    "PURCHASE_ORDERS": """CREATE TABLE PURCHASE_ORDERS (
        PO_NO NUMBER(10) PRIMARY KEY, SUPP_NO NUMBER(10) REFERENCES SUPPLIERS(SUPP_NO),
        ITEM_NO NUMBER(10) REFERENCES ITEMS(ITEM_NO), WH_CODE VARCHAR2(5) REFERENCES WAREHOUSES(WH_CODE),
        PO_DATE DATE, ORD_QTY NUMBER(8), UNIT_COST NUMBER(10,2), FRT_AMT NUMBER(10,2), PO_STATUS VARCHAR2(12))""",
}
COMMENTS = {
    "SUPPLIERS": "Supplier master (source of workspace.inventory_demo.raw_suppliers)",
    "ITEMS": "Item master (source of raw_items)",
    "WAREHOUSES": "Warehouses (source of raw_warehouses)",
    "STOCK_EAST": "Stock snapshots, east warehouses (source of raw_stock_levels)",
    "STOCK_WEST": "Stock snapshots, west warehouses (source of raw_stock_levels)",
    "PURCHASE_ORDERS": "Purchase orders (source of raw_purchase_orders)",
}
cur = conn.cursor()
for t in reversed(list(DDL)):
    try:
        cur.execute(f"DROP TABLE {t} CASCADE CONSTRAINTS PURGE")
    except oracledb.DatabaseError:
        pass
for t, ddl in DDL.items():
    cur.execute(ddl)
cur.executemany("INSERT INTO SUPPLIERS VALUES (:1, :2, :3, :4, :5, :6)", suppliers)
cur.executemany("INSERT INTO ITEMS VALUES (:1, :2, :3, :4, :5, :6)", items)
cur.executemany("INSERT INTO WAREHOUSES VALUES (:1, :2, :3, :4)", warehouses)
for t, rows in (("STOCK_EAST", stock_east), ("STOCK_WEST", stock_west)):
    cur.executemany(f"INSERT INTO {t} VALUES (:1, :2, :3, :4, TO_DATE(:5, 'YYYY-MM-DD'))", rows)
cur.executemany("INSERT INTO PURCHASE_ORDERS VALUES (:1, :2, :3, :4, TO_DATE(:5, 'YYYY-MM-DD'), :6, :7, :8, :9)", purchase_orders)
for t, c in COMMENTS.items():
    cur.execute(f"COMMENT ON TABLE {t} IS '{c}'")
    cur.execute(f"GRANT SELECT ON {t} TO {READER}")
conn.commit()
for t in DDL:
    cur.execute(f"SELECT COUNT(*) FROM {t}")
    print(t, cur.fetchone()[0], "rows")
