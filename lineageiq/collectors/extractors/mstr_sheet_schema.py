"""
The exact, finalized column headers for each "sheet" in a MicroStrategy
extraction, keyed the same way as reports.metadata's top-level keys.
Single source of truth for both halves of the pipeline:
  - mstr_extractor.py (EXTRACT) uses these to build each sheet's row-dicts.
  - mstr_excel_renderer.py (RENDER) uses these to know both the column
    order for each Excel sheet and how to pull each row-dict's values back
    out in that order.
Keeping this in one place is what guarantees the two halves can never
silently drift out of sync on header text or column order.

"reports"/"report_content" carry a "Source Type" column ("Report" or
"Pixel-Perfect Document") — Pixel-Perfect/Report Services Documents are
detected and extracted separately (mstr_extractor.extract_pixelperfect_metadata)
but clubbed into these same two sheets rather than given their own, since
they're structurally the same kind of fact (a set of fields, with lineage)
as a real Report.
"""

SHEET_HEADERS: dict[str, list[str]] = {
    "reports": [
        "Object ID", "Name", "Source Type", "Owner ID", "Owner Name", "Attribute Count",
        "Attributes (name [table.column])", "Metric Count",
        "Metrics (name [derived] [table.column] [formula])", "Prompts",
        "Filter", "Page-By", "VLDB", "Error",
    ],
    "report_content": [
        "Project ID", "Project", "Report ID", "Report", "Source Type",
        "Object ID", "Object Name", "Object Type",
        "Dataset ID", "Dataset", "Table Name", "Column Name", "Formula",
        "Number Format", "Sort", "Threshold",
        "Filter", "Page-By", "Error",
    ],
    "dossiers": [
        "Object ID", "Name", "Owner ID", "Owner Name", "Datasets", "Total Fields Available",
        "Chapter Count", "Visualization Count", "Active Filters", "Error",
    ],
    "dossier_visualization_content": [
        "Project ID", "Project", "Dossier ID", "Dossier", "Dossier Owner ID",
        "Dossier Owner Username", "Chapter ID", "Chapter", "Page ID", "Page",
        "Visualization ID", "Visualization", "Visualization Type",
        "Object ID", "Object Name", "Object Type",
        "Dataset ID", "Dataset", "Table Name", "Column Name", "Formula",
        "Number Format", "Sort", "Threshold",
        "Active Filters", "Error",
    ],
    "datasets": [
        "Dataset ID", "Dataset", "Owner ID", "Owner Name", "Created Date", "Updated Date",
        "Dataset Project ID", "Dataset Project",
        "Extract Analog (Subtype-Based Approximation)", "Field Count",
        "Used By Report Count", "Used By Dossier Count",
        "Used By Total Count", "Used By (Reports + Dossiers)",
    ],
    "dataset_fields": [
        "Dataset ID", "Dataset", "Object ID", "Object Name", "Object Type",
        "Formula", "Table", "Column", "Used Anywhere (Report or Dossier)",
        "Used In (Report, or Dossier > Chapter > Visualization)",
    ],
    "freeform_sql_reports": [
        "Project ID", "Project", "Report ID", "Report",
        "Freeform SQL Report ID", "Freeform SQL Report Name", "Freeform SQL Text",
    ],
    # "Recent Activity (Times Opened)" is the human-readable sentence;
    # "Times Opened"/"Last Opened" are the same facts as structured values
    # (see mstr_extractor._activity_cells), added so consumers read the
    # numbers directly instead of regexing them back out of the sentence.
    # Appended at the end because every consumer indexes rows by literal
    # header string, never positionally - so older extracts, whose rows
    # simply lack these two keys, keep working unchanged.
    "object_lifecycle": [
        "Project ID", "Project", "Object ID", "Object Name", "Object Type",
        "Created Date", "Updated Date", "Sub-Object ID", "Sub-Object Name",
        "Recent Activity (Times Opened)", "Times Opened", "Last Opened",
    ],
    # Both computed at Excel-render time from the sheets above, not
    # extracted from MicroStrategy -- see mstr_excel_renderer.py's
    # _compute_migration_plan_rows/_compute_report_similarity_rows, ports
    # of application/frontend/lib/migrationReadiness.ts and
    # lib/reportSimilarity.ts. Kept in SHEET_HEADERS/SHEET_TITLES like any
    # other sheet so render_metadata_to_excel's existing generic
    # sheet-writing loop needs no special case for them.
    "migration_plan": [
        "Object ID", "Name", "Tables", "Table Count", "Matching Columns",
        "Migration Path", "Complexity", "Why",
    ],
    "report_similarity": [
        "Report A", "Report B", "Shared Columns",
        "Report A Total Columns", "Report B Total Columns", "Similarity %",
    ],
    # Dossier -> Tableau migration detail (mstr_extractor.build_dossier_
    # detail_rows -> mstr_metadata_normalizer -> db/migrations/0020 tables).
    # Deliberately NOT in SHEET_TITLES: internal sheets, never rendered to
    # Excel or shown in the metadata browser. "Selected Elements"/"Target
    # Keys" hold JSON lists and "Format"/"Raw" JSON objects, not strings.
    "dossier_visualizations": [
        "Dossier ID", "Visualization ID", "Page Ordinal", "Visualization Ordinal",
        "Panel Stack ID", "Panel Stack", "Panel ID", "Panel",
        "Dataset ID", "Dataset", "Dataset Resolution", "Metrics Axis", "Metrics Index",
        # JSON: type-specific settings MicroStrategy doesn't store as fields
        # (a histogram's inferred bins -- mstr_extraction.histogram), with
        # "origin" saying whether each value was extracted or inferred.
        "Chart Config",
    ],
    "dossier_visualization_units": [
        "Dossier ID", "Visualization ID", "Object ID", "Object Name", "Unit Type", "Axis", "Axis Position",
        "Data Type", "Number Format", "Number Format Category", "Decimal Places", "Ordinal",
    ],
    "dossier_visualization_sorts": [
        "Dossier ID", "Visualization ID", "Axis", "Sort Type", "Object ID", "Object Name", "Form",
        "Order", "Ordinal",
    ],
    "dossier_visualization_thresholds": [
        "Dossier ID", "Visualization ID", "Threshold ID", "Threshold", "Threshold Type", "Condition",
        "Background Color", "Format", "Ordinal",
    ],
    # Metric formulas recovered from MicroStrategy's generated SQL
    # (mstr_extractor.parse_warehouse_sql_lineage) -> mstr_metric_formula_override
    # with source = 'sql'. "Formula Tables" holds a JSON list.
    "dossier_metric_formulas": [
        "Dossier ID", "Object ID", "Object Name", "Tableau Formula", "Formula Tables",
    ],
    "dossier_filters": [
        "Dossier ID", "Filter Key", "Scope", "Chapter ID", "Page ID", "Name", "Selector Type", "Display Style",
        "Source Object ID", "Source Object", "Source Object Type", "Source Table", "Source Column",
        "Multi Select", "Has All Option",
        "Selection Status", "Selected Elements", "Target Keys", "Ordinal", "Raw",
        "Is Active", "Current Value", "Applies To", "Dossier", "Available Options",
        # The source attribute/metric's data type and the control that implies
        # (mstr_extraction.filters.filter_control_type: "date_range", ...).
        "Source Data Type", "Control Type",
    ],
    "dossier_filter_options": [
        "Dossier ID", "Filter Key", "Element ID", "Element Name", "Ordinal",
    ],
    "dossier_filter_option_fetch_failures": [
        "Dossier ID", "Filter Key",
    ],
    # MicroStrategy's own join keys for a dataset's tables, parsed from its
    # generated SQL (mstr_extractor.parse_warehouse_sql_lineage) ->
    # mstr_dataset_join_edge -- trusted over the warehouse's own declared
    # foreign keys, which may simply not exist even though the join is
    # real (confirmed live: MultiFactModel's warehouse has none). "Dossier
    # ID" here is only the dossier this edge happened to be observed on,
    # for the same "is this row's owner one we're inserting" FK-safety
    # check every other dossier detail sheet uses -- the edge itself
    # belongs to the DATASET, not that one dossier.
    "dossier_dataset_joins": [
        "Dossier ID", "Dataset ID", "Dataset", "Table A", "Column A", "Table B", "Column B",
    ],
    # Dashboard layout + visual formatting (mstr_extraction.dossier_layout
    # -> db/migrations/0035 tables). Internal like the sheets above -- never
    # rendered to Excel. "Size Setting"/"Layout Raw"/"Properties"/"Props"
    # hold JSON objects. Status rows exist only for a dossier a layout
    # extraction was attempted for, so a dossier without one is left alone
    # on normalize rather than having its previous layout wiped.
    "dossier_layout_status": ["Dossier ID", "Status", "Error"],
    "dossier_canvases": [
        "Dossier ID", "Canvas Key", "Layout Kind", "Canvas Kind", "Chapter ID", "Page ID", "Panel ID",
        "Width Px", "Height Px", "Size Type", "Size Setting", "Layout Raw",
    ],
    "dossier_layout_items": [
        "Dossier ID", "Item Key", "Item Type", "Item Subtype", "Name", "Chapter ID", "Page ID",
        "Panel Stack ID", "Panel ID", "Parent Key", "Canvas Key", "Layout Kind",
        "X Px", "Y Px", "Width Px", "Height Px", "X Pct", "Y Pct", "Width Pct", "Height Pct",
        "Rel Left Pct", "Rel Top Pct", "Rel Width Pct", "Rel Height Pct",
        "Z Index", "Hidden Code", "Layout Weight", "Flow Row", "Flow Col", "Ordinal", "Properties", "Image Data",
    ],
    "dossier_format_records": [
        "Dossier ID", "Ordinal", "Style Name", "Viewer Class", "Family", "Visualization ID", "Match Basis",
        "Chart Shape", "Chart Subtype", "Map Style", "Font Family",
        "Label Font Size", "Label Font Color", "Label Font Bold", "Value Font Size", "Value Font Color",
        "Data Label Font Size", "Data Label Font Color", "Background Color", "Show Legend", "Legend Position",
        "Props",
    ],
    # Report -> Tableau migration detail (mstr_extractor.build_report_
    # detail_rows -> mstr_metadata_normalizer -> db/migrations/0024 tables)
    # -- the Report-side counterpart of the three dossier_visualization_*
    # sheets above. A plain Report has no "visualization" the way a
    # Dossier does (the whole report IS one grid), so these are keyed by
    # Report ID alone. Deliberately NOT in SHEET_TITLES, same reasoning as
    # the dossier detail sheets.
    "report_units": [
        "Report ID", "Object ID", "Object Name", "Unit Type", "Axis", "Axis Position",
        "Data Type", "Number Format", "Number Format Category", "Decimal Places", "Ordinal",
    ],
    "report_sorts": [
        "Report ID", "Axis", "Sort Type", "Object ID", "Object Name", "Form", "Order", "Ordinal",
    ],
    "report_thresholds": [
        "Report ID", "Threshold ID", "Threshold", "Threshold Type", "Condition",
        "Background Color", "Format", "Ordinal",
    ],
    "custom_sql": [
        "Project ID", "Project", "Object ID", "Object Name", "Source Kind",
        "SQL Available", "SQL Text", "Unavailable Reason", "Datasource ID", "Datasource Name", "SQL Source",
        # Where the extracted text came from: "model_service", "cube_sql_view"
        # or "dossier_generated_sql" (see mstr_extraction.custom_sql).
        "SQL Origin",
    ],
    "custom_sql_column": [
        "Custom SQL ID", "Column Name", "Data Type", "Field Kind", "Ordinal",
    ],
    "custom_sql_usage": [
        "Custom SQL ID", "Used By Object Type", "Used By Object ID", "Used By Object Name",
    ],
    "datasources": [
        "Project ID", "Project", "Object ID", "Object Name",
        "DB Type", "DB Version", "DBMS Name", "Connection ID", "Connection Name",
    ],
    "hierarchies": [
        "Project ID", "Project", "Object ID", "Object Name",
    ],
    "data_model_table": [
        "Dataset ID", "Dataset", "Table Name",
    ],
    "data_model_column": [
        "Dataset ID", "Dataset", "Table Name", "Column Name", "Data Type", "Field Kind",
    ],
}

DOSSIER_DETAIL_SHEETS: tuple[str, ...] = (
    "dossier_visualizations", "dossier_visualization_units", "dossier_visualization_sorts",
    "dossier_visualization_thresholds", "dossier_filters", "dossier_filter_options",
    "dossier_filter_option_fetch_failures",
    "dossier_metric_formulas", "dossier_dataset_joins",
    "dossier_layout_status", "dossier_canvases", "dossier_layout_items", "dossier_format_records",
)

REPORT_DETAIL_SHEETS: tuple[str, ...] = ("report_units", "report_sorts", "report_thresholds")

CUSTOM_SQL_SHEETS: tuple[str, ...] = ("custom_sql", "custom_sql_column", "custom_sql_usage")

# Display order + titles for the non-Overview sheets, in the same order
# the POC wrote them.
SHEET_TITLES: list[tuple[str, str]] = [
    ("reports", "Reports"),
    ("report_content", "Report Content"),
    ("dossiers", "Dossiers"),
    ("dossier_visualization_content", "Dossier Visualization Content"),
    ("datasets", "Datasets"),
    ("dataset_fields", "Dataset Fields"),
    ("freeform_sql_reports", "Freeform SQL Reports"),
    ("object_lifecycle", "Object Lifecycle"),
    ("migration_plan", "Migration Plan"),
    ("report_similarity", "Report Similarity"),
]
