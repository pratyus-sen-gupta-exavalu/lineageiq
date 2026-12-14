"""Generate the InventoryDemo Power BI Project (PBIP) over workspace.inventory_demo in Databricks.

    python samples/inventory/build_pbip.py          # writes samples/inventory/InventoryDemo/
    python samples/powerbi/publish_pbip.py <workspace_id> InventoryDemo samples/inventory/InventoryDemo

Reuses samples/powerbi/build_pbip.py (same PBIP layout, Databricks.Catalogs source); only the model and the
report pages differ.
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "powerbi"))
import build_pbip as bp  # noqa: E402

field = bp.field
bp.NAME = "InventoryDemo"
bp.OUT = HERE / bp.NAME
bp.DB_SCHEMA = "inventory_demo"

# Power BI table -> (Databricks view, [(column, source column, data type)], [(measure, DAX)])
bp.MODEL = {
    "Inventory": ("fct_inventory", [("Snapshot Date", "snapshot_date", "dateTime"), ("Warehouse Code", "warehouse_code", "string"),
                                    ("Item ID", "item_id", "int64"), ("On Hand", "on_hand_qty", "int64"),
                                    ("Available", "available_qty", "int64"), ("Stock Value", "stock_value", "decimal")],
                  [("Total Stock Value", "SUM(Inventory[Stock Value])"), ("Units Available", "SUM(Inventory[Available])"),
                   ("Units On Hand", "SUM(Inventory[On Hand])")]),
    "Purchases": ("fct_purchases", [("PO ID", "po_id", "int64"), ("PO Date", "po_date", "dateTime"), ("Supplier ID", "supplier_id", "int64"),
                                    ("Item ID", "item_id", "int64"), ("Warehouse Code", "warehouse_code", "string"),
                                    ("Ordered Qty", "ordered_qty", "int64"), ("Landed Cost", "landed_cost", "decimal")],
                  [("Total Spend", "SUM(Purchases[Landed Cost])"), ("PO Count", "DISTINCTCOUNT(Purchases[PO ID])"),
                   ("Avg PO Value", "DIVIDE(SUM(Purchases[Landed Cost]), DISTINCTCOUNT(Purchases[PO ID]))")]),
    "Item": ("dim_item", [("Item ID", "item_id", "int64"), ("Item Name", "item_name", "string"), ("Item Group", "item_group", "string"),
                          ("UOM", "unit_of_measure", "string"), ("Standard Cost", "standard_cost", "decimal")], []),
    "Supplier": ("dim_supplier", [("Supplier ID", "supplier_id", "int64"), ("Supplier", "supplier_name", "string"),
                                  ("Contact", "contact_name", "string"), ("Country", "country_code", "string"),
                                  ("Tier", "supplier_tier", "string")], []),
    "Warehouse": ("dim_warehouse", [("Warehouse Code", "warehouse_code", "string"), ("Warehouse", "warehouse_name", "string"),
                                    ("Location", "location", "string"), ("Region", "region", "string")], []),
    "Supplier Spend": ("rpt_supplier_spend", [("Supplier", "supplier_name", "string"), ("Country", "country_code", "string"),
                                              ("Tier", "supplier_tier", "string"), ("Item Group", "item_group", "string"),
                                              ("Total Spend", "total_spend", "decimal"), ("PO Count", "po_count", "int64")], []),
}
bp.RELATIONSHIPS = [
    {"name": "inv-item", "fromTable": "Inventory", "fromColumn": "Item ID", "toTable": "Item", "toColumn": "Item ID"},
    {"name": "inv-wh", "fromTable": "Inventory", "fromColumn": "Warehouse Code", "toTable": "Warehouse", "toColumn": "Warehouse Code"},
    {"name": "po-supplier", "fromTable": "Purchases", "fromColumn": "Supplier ID", "toTable": "Supplier", "toColumn": "Supplier ID"},
    {"name": "po-item", "fromTable": "Purchases", "fromColumn": "Item ID", "toTable": "Item", "toColumn": "Item ID",
     "crossFilteringBehavior": "oneDirection", "isActive": False},
]
bp.PAGES = {
    "StockOverview": ("Stock Overview", [
        ("stockValueCard", "card", "Stock value", (20, 20, 400, 130), {"Values": [field("Inventory", "Total Stock Value", True)]}),
        ("availableCard", "card", "Units available", (440, 20, 400, 130), {"Values": [field("Inventory", "Units Available", True)]}),
        ("onHandCard", "card", "Units on hand", (860, 20, 380, 130), {"Values": [field("Inventory", "Units On Hand", True)]}),
        ("valueByRegion", "clusteredColumnChart", "Stock value by region", (20, 170, 600, 260),
         {"Category": [field("Warehouse", "Region")], "Y": [field("Inventory", "Total Stock Value", True)]}),
        ("valueByGroup", "clusteredBarChart", "Stock value by item group", (640, 170, 600, 260),
         {"Category": [field("Item", "Item Group")], "Y": [field("Inventory", "Total Stock Value", True)]}),
        ("stockTrend", "lineChart", "Units available by week", (20, 450, 900, 250),
         {"Category": [field("Inventory", "Snapshot Date")], "Y": [field("Inventory", "Units Available", True)]}),
        ("warehouseTable", "tableEx", "Stock by warehouse", (940, 450, 300, 250),
         {"Values": [field("Warehouse", "Warehouse"), field("Warehouse", "Location"), field("Inventory", "Units Available", True)]}),
    ]),
    "Suppliers": ("Supplier Spend", [
        ("spendCard", "card", "Total spend", (20, 20, 400, 130), {"Values": [field("Purchases", "Total Spend", True)]}),
        ("poCard", "card", "Purchase orders", (440, 20, 400, 130), {"Values": [field("Purchases", "PO Count", True)]}),
        ("avgPoCard", "card", "Average PO value", (860, 20, 380, 130), {"Values": [field("Purchases", "Avg PO Value", True)]}),
        ("spendBySupplier", "clusteredBarChart", "Spend by supplier", (20, 170, 600, 530),
         {"Category": [field("Supplier", "Supplier")], "Y": [field("Purchases", "Total Spend", True)]}),
        ("spendTable", "tableEx", "Spend by supplier tier and item group", (640, 170, 600, 530),
         {"Values": [field("Supplier Spend", "Tier"), field("Supplier Spend", "Item Group"),
                     field("Supplier Spend", "Total Spend", agg=0), field("Supplier Spend", "PO Count", agg=0)]}),
    ]),
}

if __name__ == "__main__":
    bp.main()
