"""Rows of the inventory sample, shared by the Oracle and Databricks scripts (same data on both sides).

Oracle schema WMS (source, warehouse management system) -> Databricks workspace.inventory_demo (raw landing
tables, then views) -> Power BI report InventoryDemo. The estate is shaped to exercise the IntelliMap:
  * table N:1   WMS.STOCK_EAST + WMS.STOCK_WEST           -> raw_stock_levels (one table, source_region added)
  * column N:1  CONTACT_FIRST + CONTACT_LAST              -> raw_suppliers.contact_name
  * column 1:N  WAREHOUSES.CITY_STATE ("Austin, TX")      -> raw_warehouses.city, raw_warehouses.state
  * renamed     SUPP_NO -> supplier_id, ORD_QTY -> ordered_qty, FRT_AMT -> freight_amount, ...
"""

suppliers = [  # SUPP_NO, SUPP_NAME, CONTACT_FIRST, CONTACT_LAST, COUNTRY_CD, RATING
    (501, "Northwind Components", "Elena", "Park", "US", "A"),
    (502, "Bluefin Electronics", "Marco", "Bianchi", "IT", "B"),
    (503, "Sakura Parts Co", "Yuki", "Tanaka", "JP", "A"),
    (504, "Andes Logistics Supply", "Lucia", "Fernandez", "PE", "C"),
    (505, "Rhine Precision GmbH", "Felix", "Wagner", "DE", "A"),
    (506, "Ganges Industrial", "Ravi", "Menon", "IN", "B"),
]
items = [  # ITEM_NO, ITEM_DESC, ITEM_GRP, UOM, STD_COST, SUPP_NO
    (9001, "Steel bolt M8", "Fasteners", "BOX", 12.50, 501),
    (9002, "Hex nut M8", "Fasteners", "BOX", 6.20, 501),
    (9003, "Copper wire 2mm", "Electrical", "ROLL", 48.00, 502),
    (9004, "Circuit breaker 16A", "Electrical", "EA", 21.75, 502),
    (9005, "Bearing 6204", "Mechanical", "EA", 4.90, 503),
    (9006, "Drive belt A42", "Mechanical", "EA", 9.40, 503),
    (9007, "Pallet wrap 500m", "Packaging", "ROLL", 18.00, 504),
    (9008, "Carton 60x40", "Packaging", "BNDL", 14.30, 504),
    (9009, "Torque sensor", "Electrical", "EA", 189.00, 505),
    (9010, "Hydraulic hose 1m", "Mechanical", "EA", 27.60, 506),
]
warehouses = [  # WH_CODE, WH_NAME, CITY_STATE, REGION
    ("E01", "Newark Hub", "Newark, NJ", "EAST"),
    ("E02", "Atlanta DC", "Atlanta, GA", "EAST"),
    ("W01", "Reno Fulfilment", "Reno, NV", "WEST"),
    ("W02", "Austin Crossdock", "Austin, TX", "WEST"),
]


def _stock(region: str) -> list[tuple]:
    """WH_CODE, ITEM_NO, QTY_ON_HAND, QTY_RESERVED, SNAP_DT: three weekly snapshots per warehouse and item."""
    rows = []
    for wi, (wh, _, _, reg) in enumerate(warehouses):
        if reg != region:
            continue
        for ii, it in enumerate(items):
            for wk, day in enumerate(("2025-06-02", "2025-06-09", "2025-06-16")):
                on_hand = 40 + (wi * 37 + ii * 53 + wk * 11) % 260
                rows.append((wh, it[0], on_hand, (on_hand * (ii % 4)) // 10, day))
    return rows


stock_east, stock_west = _stock("EAST"), _stock("WEST")

statuses = ["RECEIVED", "RECEIVED", "OPEN", "RECEIVED", "CANCELLED"]
purchase_orders = []  # PO_NO, SUPP_NO, ITEM_NO, WH_CODE, PO_DATE, ORD_QTY, UNIT_COST, FRT_AMT, PO_STATUS
for i in range(1, 49):
    it = items[(i * 3) % len(items)]
    wh = warehouses[i % len(warehouses)][0]
    purchase_orders.append((70000 + i, it[5], it[0], wh, f"2025-{(i % 6) + 1:02d}-{(i * 5) % 27 + 1:02d}",
                            20 * (1 + i % 7), round(it[4] * (0.92 + (i % 5) * 0.03), 2), float(15 + (i * 13) % 90),
                            statuses[i % 5]))
