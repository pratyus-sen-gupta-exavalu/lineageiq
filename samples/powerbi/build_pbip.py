"""Generate the SalesDemo Power BI Project (PBIP) over workspace.sales_demo in Databricks.

    python samples/powerbi/build_pbip.py            # writes samples/powerbi/SalesDemo/

Open SalesDemo/SalesDemo.pbip in Power BI Desktop, sign in to Databricks when asked, refresh and
publish to your workspace. LineageIQ reads the same folder with PBI_COLLECTOR=pbip and PBIP_PATH.
The workspace host and warehouse come from .env (DATABRICKS_HOST, DATABRICKS_WAREHOUSE_ID).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAME = "SalesDemo"  # project / item name; samples/inventory/build_pbip.py sets its own NAME, OUT, MODEL, PAGES
OUT = ROOT / NAME
SCHEMA = "https://developer.microsoft.com/json-schemas/fabric"


def env(key: str) -> str:
    env_file = ROOT.parent.parent / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith(key + "="):
                return line.split("=", 1)[1].strip()
    return os.environ.get(key, "")


HOST = re.sub(r"^https?://", "", env("DATABRICKS_HOST")).rstrip("/")
HTTP_PATH = f"/sql/1.0/warehouses/{env('DATABRICKS_WAREHOUSE_ID')}"
CATALOG, DB_SCHEMA = "workspace", "sales_demo"


def m_source(table: str) -> list[str]:
    return [
        "let",
        f'    Source = Databricks.Catalogs("{HOST}", "{HTTP_PATH}", [Catalog=null, Database=null, EnableAutomaticProxyDiscovery=null]),',
        f'    {CATALOG}_Database = Source{{[Name="{CATALOG}",Kind="Database"]}}[Data],',
        f'    {DB_SCHEMA}_Schema = {CATALOG}_Database{{[Name="{DB_SCHEMA}",Kind="Schema"]}}[Data],',
        f'    {table}_Table = {DB_SCHEMA}_Schema{{[Name="{table}",Kind="Table"]}}[Data]',
        "in",
        f"    {table}_Table",
    ]


# Power BI table -> (Databricks view, [(column, source column, data type)], [(measure, DAX)])
MODEL = {
    "Sales": ("fct_sales", [("Order ID", "order_id", "int64"), ("Order Date", "order_date", "dateTime"),
                            ("Customer ID", "customer_id", "int64"), ("Product ID", "product_id", "int64"),
                            ("Quantity", "quantity", "int64"), ("Revenue", "revenue", "decimal")],
              [("Total Revenue", "SUM(Sales[Revenue])"), ("Orders", "DISTINCTCOUNT(Sales[Order ID])"),
               ("Units Sold", "SUM(Sales[Quantity])"), ("Avg Order Value", "DIVIDE(SUM(Sales[Revenue]), DISTINCTCOUNT(Sales[Order ID]))")]),
    "Customer": ("dim_customer", [("Customer ID", "customer_id", "int64"), ("Customer Name", "customer_name", "string"),
                                  ("Region", "region", "string"), ("Segment", "customer_segment", "string"),
                                  ("Customer Since", "customer_since", "dateTime")], []),
    "Product": ("dim_product", [("Product ID", "product_id", "int64"), ("Product Name", "product_name", "string"),
                                ("Category", "category", "string"), ("List Price", "list_price", "decimal")], []),
    "Segment Revenue": ("rpt_revenue_by_segment", [("Customer Segment", "customer_segment", "string"), ("Region", "region", "string"),
                                                   ("Category", "category", "string"), ("Total Revenue", "total_revenue", "decimal"),
                                                   ("Order Count", "order_count", "int64")], []),
}


RELATIONSHIPS = [
    {"name": "sales-customer", "fromTable": "Sales", "fromColumn": "Customer ID", "toTable": "Customer", "toColumn": "Customer ID"},
    {"name": "sales-product", "fromTable": "Sales", "fromColumn": "Product ID", "toTable": "Product", "toColumn": "Product ID"},
]


def model_bim() -> dict:
    tables = []
    for name, (view, cols, measures) in MODEL.items():
        tables.append({
            "name": name,
            "lineageTag": str(uuid.uuid5(uuid.NAMESPACE_URL, f"t/{name}")),
            "columns": [{"name": c, "dataType": dt, "sourceColumn": src, "summarizeBy": "none",
                         "lineageTag": str(uuid.uuid5(uuid.NAMESPACE_URL, f"c/{name}/{c}")),
                         **({"formatString": "#,0.00"} if dt == "decimal" else {})} for c, src, dt in cols],
            "measures": [{"name": m, "expression": dax, "formatString": "#,0.00",
                          "lineageTag": str(uuid.uuid5(uuid.NAMESPACE_URL, f"m/{name}/{m}"))} for m, dax in measures],
            "partitions": [{"name": f"{name}-partition", "mode": "import", "source": {"type": "m", "expression": m_source(view)}}],
        })
    return {
        "compatibilityLevel": 1567,
        "model": {
            "culture": "en-US",
            "defaultPowerBIDataSourceVersion": "powerBI_V3",
            "sourceQueryCulture": "en-US",
            "tables": tables,
            "relationships": RELATIONSHIPS,
            "annotations": [{"name": "PBI_QueryOrder", "value": json.dumps(list(MODEL))}],
        },
    }


def field(table: str, prop: str, measure: bool = False, agg: int | None = None) -> dict:
    ref = {"Expression": {"SourceRef": {"Entity": table}}, "Property": prop}
    if measure:
        f, qref = {"Measure": ref}, f"{table}.{prop}"
    elif agg is not None:
        f, qref = {"Aggregation": {"Expression": {"Column": ref}, "Function": agg}}, f"Sum({table}.{prop})"
    else:
        f, qref = {"Column": ref}, f"{table}.{prop}"
    return {"field": f, "queryRef": qref, "nativeQueryRef": prop}


# page -> [(visual id, type, title, (x, y, w, h), {role: [fields]})]
PAGES = {
    "SalesOverview": ("Sales Overview", [
        ("revenueCard", "card", "Total revenue", (20, 20, 290, 130), {"Values": [field("Sales", "Total Revenue", True)]}),
        ("ordersCard", "card", "Orders", (330, 20, 290, 130), {"Values": [field("Sales", "Orders", True)]}),
        ("aovCard", "card", "Average order value", (640, 20, 290, 130), {"Values": [field("Sales", "Avg Order Value", True)]}),
        ("unitsCard", "card", "Units sold", (950, 20, 290, 130), {"Values": [field("Sales", "Units Sold", True)]}),
        ("revenueByCategory", "clusteredColumnChart", "Revenue by product category", (20, 170, 600, 260),
         {"Category": [field("Product", "Category")], "Y": [field("Sales", "Total Revenue", True)]}),
        ("revenueBySegment", "clusteredBarChart", "Revenue by customer segment", (640, 170, 600, 260),
         {"Category": [field("Customer", "Segment")], "Y": [field("Sales", "Total Revenue", True)]}),
        ("revenueTrend", "lineChart", "Revenue by order date", (20, 450, 900, 250),
         {"Category": [field("Sales", "Order Date")], "Y": [field("Sales", "Total Revenue", True)]}),
        ("regionTable", "tableEx", "Units by region", (940, 450, 300, 250),
         {"Values": [field("Customer", "Region"), field("Sales", "Units Sold", True)]}),
    ]),
    "Segments": ("Segments", [
        ("segmentTable", "tableEx", "Revenue by segment, region and category", (20, 20, 1220, 680),
         {"Values": [field("Segment Revenue", "Customer Segment"), field("Segment Revenue", "Region"),
                     field("Segment Revenue", "Category"), field("Segment Revenue", "Total Revenue", agg=0),
                     field("Segment Revenue", "Order Count", agg=0)]}),
    ]),
}


def visual(vid: str, vtype: str, title: str, pos: tuple, roles: dict, z: int) -> dict:
    x, y, w, h = pos
    return {
        "$schema": f"{SCHEMA}/item/report/definition/visualContainer/1.3.0/schema.json",
        "name": vid,
        "position": {"x": x, "y": y, "z": z, "width": w, "height": h, "tabOrder": z},
        "visual": {
            "visualType": vtype,
            "query": {"queryState": {role: {"projections": fields} for role, fields in roles.items()}},
            "visualContainerObjects": {"title": [{"properties": {
                "show": {"expr": {"Literal": {"Value": "true"}}},
                "text": {"expr": {"Literal": {"Value": f"'{title}'"}}}}}]},
            "drillFilterOtherVisuals": True,
        },
    }


def write(path: Path, doc) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def platform(kind: str, name: str) -> dict:
    return {"$schema": f"{SCHEMA}/gitIntegration/platformProperties/2.0.0/schema.json",
            "metadata": {"type": kind, "displayName": name},
            "config": {"version": "2.0", "logicalId": str(uuid.uuid5(uuid.NAMESPACE_URL, f"lineageiq/{kind}/{name}"))}}


def main() -> None:
    if not HOST or HTTP_PATH.endswith("/"):
        raise SystemExit("Set DATABRICKS_HOST and DATABRICKS_WAREHOUSE_ID in .env first")
    shutil.rmtree(OUT, ignore_errors=True)
    write(OUT / f"{NAME}.pbip", {"$schema": f"{SCHEMA}/pbip/pbipProperties/1.0.0/schema.json", "version": "1.0",
                                   "artifacts": [{"report": {"path": f"{NAME}.Report"}}],
                                   "settings": {"enableAutoRecovery": True}})
    sm = OUT / f"{NAME}.SemanticModel"
    write(sm / ".platform", platform("SemanticModel", NAME))
    write(sm / "definition.pbism", {"$schema": f"{SCHEMA}/item/semanticModel/definitionProperties/1.0.0/schema.json",
                                    "version": "4.0", "settings": {}})
    write(sm / "model.bim", model_bim())
    rp = OUT / f"{NAME}.Report"
    write(rp / ".platform", platform("Report", NAME))
    write(rp / "definition.pbir", {"$schema": f"{SCHEMA}/item/report/definitionProperties/1.0.0/schema.json",
                                   "version": "4.0", "datasetReference": {"byPath": {"path": f"../{NAME}.SemanticModel"}}})
    d = rp / "definition"
    write(d / "version.json", {"$schema": f"{SCHEMA}/item/report/definition/versionMetadata/1.0.0/schema.json", "version": "2.0.0"})
    write(d / "report.json", {"$schema": f"{SCHEMA}/item/report/definition/report/1.2.0/schema.json",
                              "themeCollection": {"baseTheme": {"name": "CY24SU10", "reportVersionAtImport": "5.61",
                                                                "type": "SharedResources"}},
                              "layoutOptimization": "None"})
    write(d / "pages" / "pages.json", {"$schema": f"{SCHEMA}/item/report/definition/pagesMetadata/1.0.0/schema.json",
                                       "pageOrder": list(PAGES), "activePageName": next(iter(PAGES))})
    for pid, (title, visuals) in PAGES.items():
        write(d / "pages" / pid / "page.json", {"$schema": f"{SCHEMA}/item/report/definition/page/1.2.0/schema.json",
                                                "name": pid, "displayName": title, "displayOption": "FitToPage",
                                                "height": 720, "width": 1280})
        for z, (vid, vtype, vtitle, pos, roles) in enumerate(visuals):
            write(d / "pages" / pid / "visuals" / vid / "visual.json", visual(vid, vtype, vtitle, pos, roles, z * 1000))
    print(f"Wrote {OUT}")


if __name__ == "__main__":
    main()
