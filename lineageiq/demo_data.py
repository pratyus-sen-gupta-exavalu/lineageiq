"""Small synthetic Oracle -> Databricks -> Power BI estate for demo mode and tests."""

from __future__ import annotations

import pandas as pd

from . import schema as S

DS = "ds-sales"
REP = "rep-exec"


def _df(name: str, rows: list[tuple]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=S.TABLES[name])


def demo_tables() -> dict[str, pd.DataFrame]:
    t = {n: pd.DataFrame(columns=c) for n, c in S.TABLES.items()}
    t["oracle_tables"] = _df("oracle_tables", [("ERP", "ORDERS", "TABLE"), ("ERP", "CUSTOMERS", "TABLE")])
    t["oracle_columns"] = _df("oracle_columns", [
        ("ERP", "ORDERS", "ORDER_ID", "NUMBER", "N"), ("ERP", "ORDERS", "ORDER_AMT", "NUMBER", "Y"),
        ("ERP", "ORDERS", "CUSTOMER_ID", "NUMBER", "N"), ("ERP", "ORDERS", "ORDER_DT", "DATE", "Y"),
        ("ERP", "CUSTOMERS", "CUST_ID", "NUMBER", "N"), ("ERP", "CUSTOMERS", "CUST_NAME", "VARCHAR2", "Y"),
        ("ERP", "CUSTOMERS", "CLIENT_TYPE", "VARCHAR2", "Y"), ("ERP", "CUSTOMERS", "REGION_CD", "VARCHAR2", "Y"),
    ])
    t["oracle_keys"] = _df("oracle_keys", [
        ("PK_ORDERS", "P", "ERP", "ORDERS", "ORDER_ID", None, None),
        ("FK_ORD_CUST", "R", "ERP", "ORDERS", "CUSTOMER_ID", "CUSTOMERS", "CUST_ID"),
    ])
    t["ingestion_mapping"] = _df("ingestion_mapping", [
        ("Oracle", "ERP.ORDERS", "main.bronze.orders", "oracle_erp_pipeline"),
        ("Oracle", "ERP.CUSTOMERS", "main.bronze.customers", "oracle_erp_pipeline"),
    ])
    t["uc_columns"] = _df("uc_columns", [
        ("main.bronze.orders", "order_id", "bigint", "1"), ("main.bronze.orders", "order_amt", "decimal(18,2)", "2"),
        ("main.bronze.orders", "customer_id", "bigint", "3"), ("main.bronze.orders", "order_dt", "date", "4"),
        ("main.bronze.customers", "cust_id", "bigint", "1"), ("main.bronze.customers", "cust_name", "string", "2"),
        ("main.bronze.customers", "customer_category", "string", "3"),
        ("main.bronze.customers", "zone", "string", "4"),
        ("main.silver.sales", "order_id", "bigint", "1"), ("main.silver.sales", "net_amount", "decimal(18,2)", "2"),
        ("main.silver.sales", "customer_id", "bigint", "3"), ("main.silver.sales", "order_date", "date", "4"),
        ("main.silver.customers", "customer_id", "bigint", "1"), ("main.silver.customers", "customer_name", "string", "2"),
        ("main.silver.customers", "customer_class", "string", "3"),
        ("main.silver.customers", "region", "string", "4"),
        ("main.gold.fact_sales", "order_id", "bigint", "1"), ("main.gold.fact_sales", "revenue", "decimal(18,2)", "2"),
        ("main.gold.fact_sales", "customer_id", "bigint", "3"), ("main.gold.fact_sales", "order_date", "date", "4"),
        ("main.gold.dim_customer", "customer_id", "bigint", "1"), ("main.gold.dim_customer", "customer_name", "string", "2"),
        ("main.gold.dim_customer", "customer_segment", "string", "3"),
    ])
    pairs = [
        ("bronze.orders", "order_id", "silver.sales", "order_id"), ("bronze.orders", "order_amt", "silver.sales", "net_amount"),
        ("bronze.orders", "customer_id", "silver.sales", "customer_id"), ("bronze.orders", "order_dt", "silver.sales", "order_date"),
        ("silver.sales", "order_id", "gold.fact_sales", "order_id"), ("silver.sales", "net_amount", "gold.fact_sales", "revenue"),
        ("silver.sales", "customer_id", "gold.fact_sales", "customer_id"), ("silver.sales", "order_date", "gold.fact_sales", "order_date"),
        ("bronze.customers", "cust_id", "silver.customers", "customer_id"),
        ("bronze.customers", "cust_name", "silver.customers", "customer_name"),
        ("bronze.customers", "customer_category", "silver.customers", "customer_class"),
        ("bronze.customers", "zone", "silver.customers", "region"),
    ]
    t["uc_lineage"] = _df("uc_lineage", [(f"main.{a}", b, f"main.{c}", d) for a, b, c, d in pairs])
    # dim_customer is built by SQL that UC lineage did not trace
    t["uc_sql_objects"] = _df("uc_sql_objects", [(
        "main.gold.dim_customer",
        "SELECT c.customer_id, upper(c.customer_name) AS customer_name, c.customer_class AS customer_segment "
        "FROM main.silver.customers c",
    )])
    t["pbi_dataset"] = _df("pbi_dataset", [(DS, "Sales Model", "ws-sales")])
    t["pbi_reports"] = _df("pbi_reports", [("ws-sales", "Sales", REP, "Executive Sales Dashboard", DS)])
    t["pbi_tables"] = _df("pbi_tables", [(DS, "FactSales", "main.gold.fact_sales"), (DS, "DimCustomer", "main.gold.dim_customer")])
    t["pbi_columns"] = _df("pbi_columns", [
        (DS, "FactSales", "Revenue", "Decimal", None, None, "false"),
        (DS, "FactSales", "OrderDate", "DateTime", None, None, "false"),
        (DS, "FactSales", "Total Revenue", None, None, "SUM('FactSales'[Revenue])", "true"),
        (DS, "DimCustomer", "CustomerSegment", "String", None, None, "false"),
        (DS, "DimCustomer", "CustomerName", "String", "customer_name", None, "false"),
    ])
    t["pbi_visual_columns"] = _df("pbi_visual_columns", [
        (REP, "Overview", "v1", "Revenue KPI", "FactSales", "Total Revenue"),
        (REP, "Overview", "v2", "Revenue by Segment", "DimCustomer", "CustomerSegment"),
        (REP, "Overview", "v2", "Revenue by Segment", "FactSales", "Total Revenue"),
    ])
    # Tableau: a published data source over the gold tables (as the Metadata API reports it)
    t["bi_tables"] = _df("bi_tables", [
        ("Tableau", "Sales Analytics", "fact_sales", "main.gold.fact_sales"),
        ("Tableau", "Sales Analytics", "dim_customer", "main.gold.dim_customer"),
    ])
    t["bi_columns"] = _df("bi_columns", [
        ("Tableau", "Sales Analytics", "fact_sales", "Revenue", "real", "revenue"),
        ("Tableau", "Sales Analytics", "fact_sales", "Order Date", "date", ""),
        ("Tableau", "Sales Analytics", "fact_sales", "Customer Id", "integer", ""),
        ("Tableau", "Sales Analytics", "dim_customer", "Customer Name", "string", "customer_name"),
        ("Tableau", "Sales Analytics", "dim_customer", "Segment", "string", ""),
    ])
    return t


def demo_samples() -> dict[tuple[str, str], pd.DataFrame]:
    """Sampled rows for the two customer tables. Oracle REGION_CD and Bronze zone share no name
    but hold the same region codes, so only the data can link them."""
    n = 60
    types, regions = ["Enterprise", "SMB", "Consumer"], ["NA-E", "NA-W", "EU-N", "EU-S", "APAC"]
    ora = pd.DataFrame({
        "CUST_ID": range(1, n + 1), "CUST_NAME": [f"Customer {i:03d}" for i in range(1, n + 1)],
        "CLIENT_TYPE": [types[i % 3] for i in range(n)], "REGION_CD": [regions[i % 5] for i in range(n)],
    })
    brz = pd.DataFrame({
        "cust_id": range(1, n + 1), "cust_name": ora.CUST_NAME,
        "customer_category": [t.lower() for t in ora.CLIENT_TYPE], "zone": ora.REGION_CD,
    })
    return {("oracle", "ERP.CUSTOMERS"): ora, ("uc", "main.bronze.customers"): brz}
