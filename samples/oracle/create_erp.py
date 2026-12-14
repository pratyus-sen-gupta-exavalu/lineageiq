"""Load the ERP source schema into a local Oracle Free container (same rows as workspace.sales_demo.raw_*).

    docker run -d --name lineageiq-oracle -p 1521:1521 -e ORACLE_PASSWORD=<admin password> \
        -e APP_USER=ERP -e APP_USER_PASSWORD=Erp_pass1 gvenzl/oracle-free:23-slim-faststart
    python samples/oracle/create_erp.py

ORDERS deliberately uses source-system column names that differ from the Databricks landing table
(CUST_ID -> customer_id, QTY -> quantity, ...) so name rules and the LLM matcher have real work to do.
samples/oracle/ingestion_mapping.csv says which Databricks table each Oracle table lands in.
"""
import sys
import time
from pathlib import Path

import oracledb

# reuse the sample rows only: create_sales_demo.py's data block (the file also rebuilds Databricks objects when run)
_src = (Path(__file__).resolve().parents[1] / "databricks" / "create_sales_demo.py").read_text(encoding="utf-8")
_ns: dict = {}
exec(_src[_src.index("customers = ["):_src.index("def q(")], _ns)
customers, products, orders = _ns["customers"], _ns["products"], _ns["orders"]

DSN = "localhost:1521/FREEPDB1"
for i in range(60):
    try:
        conn = oracledb.connect(user="ERP", password="Erp_pass1", dsn=DSN)
        break
    except Exception as e:
        print("waiting for Oracle:", str(e)[:80], flush=True)
        time.sleep(5)
else:
    sys.exit("Oracle did not come up")

DDL = {
    "CUSTOMERS": """CREATE TABLE CUSTOMERS (
        CUSTOMER_ID NUMBER(10) PRIMARY KEY, CUSTOMER_NAME VARCHAR2(100), EMAIL VARCHAR2(200),
        REGION VARCHAR2(20), SEGMENT_CODE CHAR(1), CREATED_AT DATE)""",
    "PRODUCTS": """CREATE TABLE PRODUCTS (
        PRODUCT_ID NUMBER(10) PRIMARY KEY, PRODUCT_NAME VARCHAR2(100), CATEGORY VARCHAR2(50), LIST_PRICE NUMBER(10,2))""",
    "ORDERS": """CREATE TABLE ORDERS (
        ORDER_ID NUMBER(10) PRIMARY KEY,
        CUST_ID NUMBER(10) REFERENCES CUSTOMERS(CUSTOMER_ID),
        PROD_ID NUMBER(10) REFERENCES PRODUCTS(PRODUCT_ID),
        ORDER_DATE_TIME TIMESTAMP, QTY NUMBER(6), UNIT_PRICE NUMBER(10,2), DISC_PCT NUMBER(5,2), ORDER_STATUS VARCHAR2(20))""",
}
cur = conn.cursor()
for t in ("ORDERS", "PRODUCTS", "CUSTOMERS"):
    try:
        cur.execute(f"DROP TABLE {t} CASCADE CONSTRAINTS PURGE")
    except oracledb.DatabaseError:
        pass
for t, ddl in DDL.items():
    cur.execute(ddl)
cur.executemany("INSERT INTO CUSTOMERS VALUES (:1, :2, :3, :4, :5, TO_DATE(:6, 'YYYY-MM-DD'))", customers)
cur.executemany("INSERT INTO PRODUCTS VALUES (:1, :2, :3, :4)", products)
cur.executemany("INSERT INTO ORDERS VALUES (:1, :2, :3, TO_TIMESTAMP(:4, 'YYYY-MM-DD HH24:MI:SS'), :5, :6, :7, :8)", orders)
for t, c in (("CUSTOMERS", "Customer master (source of workspace.sales_demo.raw_customers)"),
             ("PRODUCTS", "Product catalogue (source of raw_products)"), ("ORDERS", "Order lines (source of raw_orders)")):
    cur.execute(f"COMMENT ON TABLE {t} IS '{c}'")
conn.commit()
for t in DDL:
    cur.execute(f"SELECT COUNT(*) FROM {t}")
    print(t, cur.fetchone()[0], "rows")
