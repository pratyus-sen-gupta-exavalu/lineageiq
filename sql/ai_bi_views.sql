-- LineageIQ: flat views for Databricks AI/BI dashboards.
-- Replace main.lineage_metadata with your catalog.schema (LINEAGEIQ_CATALOG / LINEAGEIQ_SCHEMA).
-- AI/BI dashboards read tables and views, so these make lineage visible from a dashboard.
-- Build a dashboard on them (datasets = SELECT * FROM <view>) and add a link to the LineageIQ app URL.

CREATE OR REPLACE VIEW main.lineage_metadata.v_lineage_edges AS
SELECT e.level,
       s.system  AS source_system, s.name AS source_name, sp.name AS source_parent,
       t.system  AS target_system, t.name AS target_name, tp.name AS target_parent,
       e.relationship, e.method, e.confidence, e.status, e.reason
FROM main.lineage_metadata.lineage_edges e
JOIN main.lineage_metadata.lineage_nodes s  ON s.node_id = e.source_node
JOIN main.lineage_metadata.lineage_nodes t  ON t.node_id = e.target_node
LEFT JOIN main.lineage_metadata.lineage_nodes sp ON sp.node_id = s.parent_id
LEFT JOIN main.lineage_metadata.lineage_nodes tp ON tp.node_id = t.parent_id
WHERE e.status IN ('auto-accepted', 'accepted');

CREATE OR REPLACE VIEW main.lineage_metadata.v_lineage_end_to_end AS
SELECT report, visual, pbi_item, source_system, source_table, source_column, hops, min_confidence
FROM main.lineage_metadata.lineage_end_to_end;

CREATE OR REPLACE VIEW main.lineage_metadata.v_lineage_review AS
SELECT map_id, source_system, source_table, source_column, tgt_system, tgt_table, tgt_column, method, confidence, reason
FROM main.lineage_metadata.lineage_column_map
WHERE status = 'needs-review';

CREATE OR REPLACE VIEW main.lineage_metadata.v_lineage_method_mix AS
SELECT method, COUNT(*) AS links, ROUND(AVG(confidence), 2) AS avg_confidence
FROM main.lineage_metadata.lineage_column_map
WHERE status IN ('auto-accepted', 'accepted')
GROUP BY method;

CREATE OR REPLACE VIEW main.lineage_metadata.v_lineage_estate AS
SELECT system,
       COUNT_IF(node_type IN ('oracle_table', 'uc_table', 'pbi_table')) AS tables,
       COUNT_IF(node_type IN ('oracle_column', 'uc_column', 'pbi_column', 'pbi_measure')) AS columns
FROM main.lineage_metadata.lineage_nodes
GROUP BY system;

CREATE OR REPLACE VIEW main.lineage_metadata.v_lineage_source_usage AS
SELECT n.name AS source_column, p.name AS source_table,
       COALESCE(u.items, 0) AS powerbi_items_using_it
FROM main.lineage_metadata.lineage_nodes n
JOIN main.lineage_metadata.lineage_nodes p ON p.node_id = n.parent_id
LEFT JOIN (SELECT source_table, source_column, COUNT(*) AS items
           FROM main.lineage_metadata.lineage_end_to_end GROUP BY source_table, source_column) u
       ON u.source_table = p.name AND u.source_column = n.name
WHERE n.node_type = 'oracle_column';

-- Suggested dashboard widgets:
--   Counter  : SELECT COUNT(*) FROM v_lineage_review                       (waiting for review)
--   Bar      : SELECT * FROM v_lineage_method_mix                           (how links were found)
--   Bar      : SELECT * FROM v_lineage_estate                               (tables/columns by system)
--   Table    : SELECT * FROM v_lineage_end_to_end ORDER BY report, visual   (visual -> Oracle column)
--   Table    : SELECT * FROM v_lineage_source_usage WHERE powerbi_items_using_it = 0   (unused source columns)
