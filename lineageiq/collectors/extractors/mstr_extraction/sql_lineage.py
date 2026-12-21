import re

from .constants import NA_NOT_EXPOSED, _EMBEDDED_DERIVED_METRIC_NOTE


def _normalize_field_name(name: str) -> str:
    return (name or "").strip().lower().replace("_", "").replace(" ", "")


_FACT_TABLE_HASH_RE = re.compile(r"^F_(.+?)[0-9A-F]{32}$")


def _clean_table_name(raw_table: str) -> str:
    m = _FACT_TABLE_HASH_RE.match(raw_table or "")
    return m.group(1) if m else raw_table


def parse_field_lineage(sql_text: str) -> dict[str, tuple[str, str]]:
    lineage: dict[str, tuple[str, str]] = {}
    if not sql_text:
        return lineage

    accessed_match = re.search(r"Tables Accessed:\s*\n(.*?)\n\s*\n", sql_text, re.DOTALL)
    accessed_block = accessed_match.group(1) if accessed_match else ""
    for line in accessed_block.splitlines():
        m = re.match(r"Table\d+\t\[(.+?)\]:\t(.*?)\t(FACT_TABLE|LOOKUP_TABLE)\t?$", line)
        if not m:
            continue
        table_name = _clean_table_name(m.group(1))
        columns_blob = m.group(2)
        for group in columns_blob.split("\t"):
            for col in group.split(","):
                col = col.strip()
                if col:
                    lineage[_normalize_field_name(col)] = (table_name, col)

    phys_lineage, _phys_terms = _parse_multipass_sql(sql_text)
    for disp, phys in re.findall(r"\[([^\[\]@]+?)\]@\[([^\[\]]+?)\]", sql_text):
        key = _normalize_field_name(disp)
        phys = phys.strip()
        if key in lineage:
            table_name, _old_col = lineage[key]
            lineage[key] = (table_name, phys)
        elif phys in phys_lineage:
            lineage[key] = phys_lineage[phys]

    return lineage


_SQL_SOURCE_RE = re.compile(r'(?:from|join)\s+(?:"(\w+)"\.)?"?(\w+)"?\s+"(\w+)"', re.IGNORECASE)


_SQL_INSERT_RE = re.compile(r"insert\s+into\s+(\w+)", re.IGNORECASE)


_SQL_COLREF_RE = re.compile(r'"(\w+)"\."(\w+)"')


_CUBE_STEP_RE = re.compile(r"select\s+((?:\[[^\]\n]+\](?:@\[[^\]\n]+\])?(?:\s+as\s+\[[^\]\n]+\])?\s*,?\s*)+)from\s", re.IGNORECASE)


_CUBE_ITEM_RE = re.compile(r"\[([^\]\n]+)\](?:@\[([^\]\n]+)\])?(?:\s+as\s+\[[^\]\n]+\])?", re.IGNORECASE)


_SQL_AGG_FUNCS = {"SUM": "SUM", "AVG": "AVG", "MIN": "MIN", "MAX": "MAX", "COUNT": "COUNT"}


def _split_select_items(select_list: str) -> list[str]:
    items, depth, cur = [], 0, []
    for ch in select_list:
        # Braces: a cube step's evaluation level, "@{[Year],[Month]}".
        if ch in "({":
            depth += 1
        elif ch in ")}":
            depth -= 1
        if ch == "," and depth == 0:
            items.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    if "".join(cur).strip():
        items.append("".join(cur))
    return [i.strip() for i in items if i.strip()]


def _sql_expr_to_tableau(expr: str, params: list[str]) -> str | None:
    m = re.fullmatch(r"(\w+)\s*\((.*)\)", expr.strip(), re.DOTALL)
    if not m or m.group(1).upper() not in _SQL_AGG_FUNCS:
        return None
    func, inner = m.group(1).upper(), m.group(2).strip()
    distinct = inner.lower().startswith("distinct ")
    if distinct:
        inner = inner[len("distinct "):].strip()
    ref = re.fullmatch(r'"(\w+)"\."(\w+)"', inner)
    if ref:
        return f"COUNTD([{ref.group(2)}])" if (func == "COUNT" and distinct) else f"{func}([{ref.group(2)}])"
    case = re.fullmatch(
        r"CASE\s+WHEN\s+\"\w+\"\.\"(\w+)\"\s*(=|<>|!=|>=|<=|>|<)\s*(\?|'[^']*'|-?[\d.]+)\s+THEN\s+(-?[\d.]+)\s+ELSE\s+(-?[\d.]+)\s+END",
        inner, re.IGNORECASE,
    )
    if case and not distinct:
        col, op, val, then_v, else_v = case.groups()
        if val == "?":
            if not params:
                return None
            val = params.pop(0)
        val = val.strip("'")
        literal = val if re.fullmatch(r"-?[\d.]+", val) else '"' + val.replace('"', '""') + '"'
        op = "<>" if op == "!=" else op
        return f"{func}(IF [{col}] {op} {literal} THEN {then_v} ELSE {else_v} END)"
    return None


_SQL_ON_CLAUSE_RE = re.compile(
    r'on\s*\(?\s*"(\w+)"\."(\w+)"\s*=\s*"(\w+)"\."(\w+)"\s*\)?', re.IGNORECASE
)


def parse_warehouse_sql_lineage(
    sql_text: str,
) -> tuple[dict[str, tuple[str, str]], dict[str, str], dict[str, tuple[str, list[str]]], list[tuple[str, str, str, str]]]:
    lineage: dict[str, tuple[str, str]] = {}
    funcs: dict[str, str] = {}
    formulas: dict[str, tuple[str, list[str]]] = {}
    edge_set: set[tuple[str, str, str, str]] = set()
    if not sql_text or "Pass0" not in sql_text:
        return lineage, funcs, formulas, []

    temp_cols: dict[str, dict[str, tuple[str, str]]] = {}
    data_items: list[tuple[str, str | None, str | None, str | None, str | None, list[str]]] = []
    for stmt in re.split(r"\n\s*Pass\d+\s+-", sql_text):
        sel = re.search(r"select\s+(?:distinct\s+)?(.*?)\s+from\s", stmt, re.IGNORECASE | re.DOTALL)
        if not sel or sel.group(1).lstrip().startswith("["):
            continue
        aliases = {m.group(3): m.group(2) for m in _SQL_SOURCE_RE.finditer(stmt)}

        def _resolve(alias: str, col: str) -> tuple[str, str] | None:
            src = aliases.get(alias)
            return None if src is None else temp_cols.get(src, {}).get(col, (src, col))

        for a1, c1, a2, c2 in _SQL_ON_CLAUSE_RE.findall(stmt):
            r1, r2 = _resolve(a1, c1), _resolve(a2, c2)
            if r1 and r2 and r1[0] != r2[0]:
                edge = tuple(sorted([r1, r2]))
                edge_set.add((edge[0][0], edge[0][1], edge[1][0], edge[1][1]))

        params_m = re.search(r"with parameters:\s*(.+)", stmt)
        params = [p.strip() for p in params_m.group(1).split(",")] if params_m else []
        resolved = []
        for item in _split_select_items(sel.group(1)):
            am = re.fullmatch(r'(.*?)\s+AS\s+"(\w+)"', item, re.IGNORECASE | re.DOTALL)
            if not am:
                continue
            expr, out = am.group(1).strip(), am.group(2)
            refs = []
            for alias, col in _SQL_COLREF_RE.findall(expr):
                ref = _resolve(alias, col)
                if ref is not None:
                    refs.append(ref)
            table, column = refs[0] if len(refs) == 1 else (None, None)
            fm = re.match(r"(\w+)\s*\(", expr)
            func = fm.group(1).upper() if fm and fm.group(1).upper() in _SQL_AGG_FUNCS else None
            formula = _sql_expr_to_tableau(expr, params) if func else None
            if expr.startswith('"') and table:
                func = None
            resolved.append((out, table, column, func, formula, sorted({t for t, _c in refs})))
        if not resolved:
            continue
        insert = _SQL_INSERT_RE.search(stmt)
        if insert:
            temp_cols[insert.group(1)] = {out: (t, c) for out, t, c, *_rest in resolved if t}
        else:
            data_items.extend(resolved)

    steps = _CUBE_STEP_RE.findall(sql_text)
    final = _CUBE_ITEM_RE.findall(steps[-1]) if steps else []
    by_alias = {item[0].lower(): item for item in data_items}
    for i, (display, alias) in enumerate(final):
        hit = by_alias.get((alias or display).lower())
        if hit is None and len(final) == len(data_items):
            hit = data_items[i]
        if hit is None:
            continue
        _out, table, column, func, formula, tables = hit
        key = _normalize_field_name(display)
        if table and column:
            lineage[key] = (table, column)
        if func:
            funcs[key] = func
        if formula:
            formulas[key] = (formula, tables)
    return lineage, funcs, formulas, sorted(edge_set)


def lookup_field_lineage_fuzzy(lineage: dict, field_name: str):
    key = _normalize_field_name(field_name)
    if key in lineage:
        return lineage[key]
    candidates = [k for k in lineage if key and (k.startswith(key) or key.startswith(k))]
    return lineage[candidates[0]] if len(candidates) == 1 else None


def lookup_field_lineage(lineage: dict[str, tuple[str, str]], field_name: str) -> tuple[str, str]:
    normalized = _normalize_field_name(field_name)
    table, column = lineage.get(normalized, (None, None))
    if table is None and len(normalized) >= 3:
        candidates = [
            v for k, v in lineage.items()
            if len(k) >= 3 and (k.startswith(normalized) or normalized.startswith(k))
        ]
        if len(candidates) == 1:
            table, column = candidates[0]
    if table is None:
        return NA_NOT_EXPOSED, NA_NOT_EXPOSED
    return table, column


_SELECT_ITEM_RE = re.compile(
    r'(?:(\w+)\(\s*(distinct\s+)?"?(\w+)"?\."?(\w+)"?\s*\)|"?(\w+)"?\."?(\w+)"?)\s+AS\s+"(\w+)"',
    re.IGNORECASE,
)


_CASE_SUM_RE = re.compile(
    r'(\w+)\(\s*CASE\s+WHEN\s+"?(\w+)"?\."?(\w+)"?\s*=\s*(\?|\'[^\']*\'|\w+)\s+THEN\s+1\s+ELSE\s+0\s+END\s*\)\s+AS\s+"(\w+)"',
    re.IGNORECASE,
)


_FROM_JOIN_RE = re.compile(r'(?:from|join)\s+((?:"[^"]+"\s*\.\s*)?"?\w+"?)\s+"?(\w+)"?', re.IGNORECASE)


_PASS_SPLIT_RE = re.compile(r"\nPass\d+\s*-\s*")


def _pass_parameters(pass_text: str) -> list[str]:
    m = re.search(r"with parameters:\s*\n((?:\t.*\n?)+)", pass_text, re.IGNORECASE)
    if not m:
        return []
    return [line.strip() for line in m.group(1).splitlines() if line.strip()]


def _table_ref_name(raw: str) -> str:
    raw = raw.strip()
    if "." in raw:
        raw = raw.rsplit(".", 1)[-1]
    return raw.strip('"')


def _parse_multipass_sql(
    sql_text: str,
) -> tuple[dict[str, tuple[str, str]], dict[str, tuple[str, str, str, str]]]:
    m = re.search(r"SQL Statements:\s*\n(.*?)(?=\n\n\n\*{5,}|\Z)", sql_text or "", re.DOTALL)
    if not m:
        return {}, {}

    known_tables: dict[str, dict[str, tuple[str, str]]] = {}
    known_terms: dict[str, dict[str, tuple[str, str, str, str]]] = {}
    final_lineage: dict[str, tuple[str, str]] = {}
    final_terms: dict[str, tuple[str, str, str, str]] = {}

    for p in _PASS_SPLIT_RE.split(m.group(1)):
        insert_m = re.search(r"insert into\s+(\w+)\s*\n\s*select", p, re.IGNORECASE)
        target_temp = insert_m.group(1) if insert_m else None

        select_m = re.search(r"select\s+(?:distinct\s+)?(.*?)\s*\nfrom\s+(.*?)(?=\n\n|\Z)", p, re.IGNORECASE | re.DOTALL)
        if not select_m:
            continue
        select_text, from_text = select_m.groups()
        alias_map = {
            alias: _clean_table_name(_table_ref_name(table_raw))
            for table_raw, alias in _FROM_JOIN_RE.findall("from " + from_text)
        }

        resolved: dict[str, tuple[str, str]] = {}
        terms: dict[str, tuple[str, str, str, str]] = {}

        case_outs: set[str] = set()
        param_values = _pass_parameters(p)
        param_idx = 0
        for func, calias, ccol, cmp_value, out in _CASE_SUM_RE.findall(select_text):
            src_table = alias_map.get(calias)
            if src_table is None:
                continue
            real = known_tables[src_table].get(ccol) if src_table in known_tables else (src_table, ccol)
            if real is None:
                continue
            value = cmp_value
            if value == "?":
                value = param_values[param_idx] if param_idx < len(param_values) else "?"
                param_idx += 1
            elif value.startswith("'") and value.endswith("'"):
                value = value[1:-1]
            resolved[out] = real
            terms[out] = (func.upper(), real[0], real[1], f"CASE WHEN {real[1]} = '{value}' THEN 1 ELSE 0 END")
            case_outs.add(out)

        for func, is_distinct_kw, falias, fcol, alias, col, out in _SELECT_ITEM_RE.findall(select_text):
            if out in case_outs:
                continue
            use_alias, use_col = (falias, fcol) if func else (alias, col)
            src_table = alias_map.get(use_alias)
            if src_table is None:
                continue
            if func:
                real = known_tables[src_table].get(use_col) if src_table in known_tables else (src_table, use_col)
                if real is None:
                    continue
                resolved[out] = real
                formula_expr = f"DISTINCT {real[1]}" if is_distinct_kw else real[1]
                terms[out] = (func.upper(), real[0], real[1], formula_expr)
            elif src_table in known_terms and use_col in known_terms[src_table]:
                terms[out] = known_terms[src_table][use_col]
                resolved[out] = (terms[out][1], terms[out][2])
            else:
                real = known_tables[src_table].get(use_col) if src_table in known_tables else (src_table, use_col)
                if real is None:
                    continue
                resolved[out] = real

        if target_temp:
            known_tables[target_temp] = resolved
            known_terms[target_temp] = terms
        elif resolved:
            final_lineage, final_terms = resolved, terms

    return final_lineage, final_terms


_METRIC_TERM_RE = re.compile(r"(\w+)\(\[\[([^\.\[\]]+)\]\.([^\[\]]+)\]\)")


def parse_metric_terms(sql_text: str) -> list[tuple[str, str, str, str]]:
    terms = [
        (func.upper(), _clean_table_name(table_raw), col.strip(), col.strip())
        for func, table_raw, col in _METRIC_TERM_RE.findall(sql_text or "")
    ]
    _phys_lineage, phys_terms = _parse_multipass_sql(sql_text or "")
    terms.extend(phys_terms.values())
    return terms


def enrich_metric_formulas(metrics: list[dict], sql_text: str) -> None:
    terms = parse_metric_terms(sql_text)
    terms_by_col: dict[str, tuple[str, str, str, str]] = {}
    for func, table, col, formula_expr in terms:
        terms_by_col.setdefault(_normalize_field_name(col), (func, table, col, formula_expr))

    claimed_keys = set()
    for m in metrics:
        col = m.get("column")
        key = _normalize_field_name(col) if col and col != NA_NOT_EXPOSED else None
        if key is None or key not in terms_by_col:
            name_key = _normalize_field_name(m.get("name") or "")
            if name_key in terms_by_col:
                key = name_key
        if key and key in terms_by_col:
            func, table, real_col, formula_expr = terms_by_col[key]
            m["formula"] = f"{func}({formula_expr})"
            if m.get("table") in (None, NA_NOT_EXPOSED):
                m["table"], m["column"] = table, real_col
            claimed_keys.add(key)

    unresolved = [m for m in metrics if m.get("table") in (None, NA_NOT_EXPOSED)]
    leftover = [(k, v) for k, v in terms_by_col.items() if k not in claimed_keys]
    if len(unresolved) == 1 and len(leftover) == 1:
        _key, (func, table, col, formula_expr) = leftover[0]
        m = unresolved[0]
        m["table"], m["column"] = table, col
        m["formula"] = f"{func}({formula_expr})"

    for m in metrics:
        m.setdefault("formula", NA_NOT_EXPOSED)
        if m["formula"] == NA_NOT_EXPOSED and (m.get("name") or "").lower().startswith("row count"):
            m["formula"] = "COUNT(*)"

        if m["formula"] == NA_NOT_EXPOSED and m.get("derived"):
            m["formula"] = _EMBEDDED_DERIVED_METRIC_NOTE
            if m.get("table") in (None, NA_NOT_EXPOSED):
                m["table"] = _EMBEDDED_DERIVED_METRIC_NOTE
            if m.get("column") in (None, NA_NOT_EXPOSED):
                m["column"] = _EMBEDDED_DERIVED_METRIC_NOTE


# An in-memory cube's own query steps (Data Import / Intelligent Cube --
# MicroStrategy's CSI syntax, no "Pass0" warehouse SQL at all), e.g.
#   select  count(distinct [Policyid]@[policyid]) as [PolicyCount]
#   from    MultiFactModel
#   with Table Join Tree:   [F_policy_dim68FC5BD9E87E46479C113701D1CFEBFE]
# (confirmed live on "Premium Dashboard"). [Display]@[column] is an
# attribute's physical column.
#
# A multi-table step continues its join tree on indented "Join ..." lines,
# and each aggregate carries its own evaluation level -- confirmed live on
# "Policy Detail Dashboard":
#   select  [Lobname]@[lobname],
#           count(distinct [Policyid]@[policyid])@{[Lobname]} as [PolicyCount]
#   from    DimensionalModel
#   with Table Join Tree:   [F_policy_dimF24C...]
#            Join [F_lob_dimC5B7...] with output level Tuple(...)
# A level naming exactly the step's own attributes is just its GROUP BY.
_CSI_STEP_RE = re.compile(
    r"select\s+(.*?)\s+(?:from\s+\S+\s+)?with Table Join Tree:[ \t]*([^\n]*(?:\n[ \t]+\w*Join\b[^\n]*)*)",
    re.IGNORECASE | re.DOTALL,
)
_CSI_REF_RE = re.compile(r"\[[^\[\]@\n]+\]@\[([^\[\]\n]+)\]")
_CSI_DISPLAY_RE = re.compile(r"\[([^\[\]@\n]+)\]@\[")
_CSI_LEVEL_RE = re.compile(r"(.*\))\s*@\{([^{}]*)\}", re.DOTALL)
_CSI_ACCESSED_RE = re.compile(r"^\s*Table\d+\s+\[([^\]\n]+)\]:\t([^\t\n]*)", re.MULTILINE)
_CSI_ITEM_RE = re.compile(r"(.*?)\s+as\s+\[([^\]\n]+)\]\s*$", re.IGNORECASE | re.DOTALL)
_CSI_IF_RE = re.compile(
    r"IF\s*\(\s*(\[\w+\])\s*(=|<>|!=|>=|<=|>|<)\s*('[^']*'|\"[^\"]*\"|[^,()]+?)\s*,\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*\)",
    re.IGNORECASE,
)


def _csi_expr_to_tableau(expr: str) -> str | None:
    """One cube-step aggregate -> a Tableau calculation, or None if it isn't one of the shapes below."""
    e = _CSI_REF_RE.sub(lambda m: f"[{m.group(1).strip()}]", expr.strip())
    if "@" in e or "{" in e:
        return None
    m = re.fullmatch(r"(\w+)\s*\((.*)\)", e, re.DOTALL)
    if not m or m.group(1).upper() not in _SQL_AGG_FUNCS:
        return None
    func, inner = m.group(1).upper(), m.group(2).strip()
    distinct = inner.lower().startswith("distinct ")
    if distinct:
        inner = inner[len("distinct "):].strip()
    if re.fullmatch(r"\[\w+\]", inner):
        if distinct:
            return f"COUNTD({inner})" if func == "COUNT" else None
        return f"{func}({inner})"
    case = _CSI_IF_RE.fullmatch(inner)
    if case and not distinct:
        col, op, val, then_v, else_v = case.groups()
        val = val.strip().strip("'\"")
        literal = val if re.fullmatch(r"-?[\d.]+", val) else '"' + val.replace('"', '""') + '"'
        op = "<>" if op == "!=" else op
        return f"{func}(IF {col} {op} {literal} THEN {then_v} ELSE {else_v} END)"
    return None


# A dossier-derived attribute's own relationship table in an in-memory
# cube's "Tables Accessed" (confirmed live on "Policy Detail Dashboard"):
#   Table86:\tPolicy Start Year Month, Policystartdate, \t\tRELATIONSHIP_TABLE,\tONE_TO_MANY
# -- the derived attribute first, then the one attribute it's computed from.
_CSI_RELATIONSHIP_RE = re.compile(r"^\s*Table\d+:\t([^\t\n]*)\t[^\n]*RELATIONSHIP_TABLE", re.MULTILINE)


def parse_cube_relationship_sources(sql_text: str) -> dict[str, str]:
    """{normalized derived attribute name: the attribute it's derived from} from a cube's relationship tables."""
    out: dict[str, str] = {}
    for blob in _CSI_RELATIONSHIP_RE.findall(sql_text or ""):
        names = [n.strip() for n in blob.split(",") if n.strip()]
        if len(names) == 2:
            out.setdefault(_normalize_field_name(names[0]), names[1])
    return out


def infer_date_part(name: str, values: list) -> str | None:
    """
    Which date part of its source date a derived attribute is -- YEAR,
    QUARTER, MONTH, DAY or YEARMONTH (YYYYMM) -- from its own element
    values, with its name deciding only between parts whose value ranges
    overlap (1-4 fits both a quarter and a month). MicroStrategy exposes no
    expression for a dossier-derived attribute (the modeling API answers
    "DssSubTypeAttributeDerived is not supported yet"), so anything that
    doesn't fit one part cleanly stays unresolved.
    """
    try:
        nums = [int(str(v).strip()) for v in values if str(v).strip()]
    except ValueError:
        return None
    if not nums:
        return None
    lowered = (name or "").lower()
    if all(1900 <= n <= 2100 for n in nums):
        return "YEAR"
    if all(190001 <= n <= 210012 and 1 <= n % 100 <= 12 for n in nums):
        return "YEARMONTH"
    if "quarter" in lowered and all(1 <= n <= 4 for n in nums):
        return "QUARTER"
    if "month" in lowered and all(1 <= n <= 12 for n in nums):
        return "MONTH"
    if "day" in lowered and all(1 <= n <= 31 for n in nums):
        return "DAY"
    return None


def parse_cube_sql_formulas(sql_text: str) -> dict[str, tuple[str, list[str]]]:
    """
    {normalized output alias: (Tableau formula, [source tables])} for every
    aggregate an in-memory cube's own query steps compute directly from one
    of its tables -- the cube counterpart to parse_warehouse_sql_lineage's
    formulas. Steps reading an earlier step's temp table (their own
    aggregates are over already-aggregated values, not raw columns) are
    skipped, and so is an aggregate evaluated at any level other than its
    step's own attributes (a level metric, not a plain aggregation).

    Source tables are narrowed to the joined tables that hold the
    aggregate's attributes ("Tables Accessed" lists each table's own), so
    COUNT(DISTINCT Policyid) over policy_dim JOIN lob_dim is policy_dim's.
    """
    attrs_by_table: dict[str, set[str]] = {}
    for raw, attrs in _CSI_ACCESSED_RE.findall(sql_text or ""):
        attrs_by_table.setdefault(_clean_table_name(raw.strip()), set()).update(
            _normalize_field_name(a) for a in attrs.split(",") if a.strip()
        )
    formulas: dict[str, tuple[str, list[str]]] = {}
    for select_list, tree in _CSI_STEP_RE.findall(sql_text or ""):
        # Only the tables the tree joins, not the "output level Tuple([..]@[..])" names after them.
        tables = [_clean_table_name(t) for t in re.findall(r"(?:^|Join\s+)\[([^\[\]\n]+)\]", tree.strip(), re.MULTILINE)]
        if not tables or any(t.lower().startswith("temptable") for t in tables) or "TempTable" in tree:
            continue
        items = [(item, _CSI_ITEM_RE.fullmatch(item.strip())) for item in _split_select_items(select_list)]
        group_by = {
            _normalize_field_name(d) for item, im in items if "(" not in item
            for d in _CSI_DISPLAY_RE.findall(item)
        }
        for _item, im in items:
            if not im:
                continue
            expr = im.group(1).strip()
            level = _CSI_LEVEL_RE.fullmatch(expr)
            if level:
                if {_normalize_field_name(n) for n in re.findall(r"\[([^\[\]\n]+)\]", level.group(2))} != group_by:
                    continue
                expr = level.group(1)
            formula = _csi_expr_to_tableau(expr)
            if not formula:
                continue
            refs = {_normalize_field_name(d) for d in _CSI_DISPLAY_RE.findall(expr)}
            holders = [t for t in tables if refs and refs <= attrs_by_table.get(t, set())]
            formulas[_normalize_field_name(im.group(2))] = (formula, sorted(set(holders or tables)))
    return formulas


# A live Data Import "custom query" cube is queried as a derived table
# wrapping the query's own text (confirmed live on "Policy & Claim Detail
# Dashboard - CS", the only place MicroStrategy exposes that text -- see
# custom_sql.CUBE_SOURCE_UNSUPPORTED_REASON):
#   from\t(SELECT ... FROM public.claim_fact cf INNER JOIN ...)\t"a11"
_DERIVED_TABLE_OPEN_RE = re.compile(r"\bfrom\s*\(", re.IGNORECASE)
_DERIVED_TABLE_ALIAS_RE = re.compile(r'\s*"?\w+"?\s*', re.IGNORECASE)
_NEXT_SOURCE_RE = re.compile(r"\s*(,|join\b|inner\b|left\b|right\b|full\b|cross\b)", re.IGNORECASE)
# MicroStrategy's own generated aliases ("a11"."col", "pa11") -- a derived
# table carrying them is one of its multipass steps, not the user's query.
_GENERATED_ALIAS_RE = re.compile(r'"p?a\d+"\.')


def _balanced_paren_body(text: str, open_idx: int) -> tuple[str, int] | None:
    """(body, index past the closing paren) for the "(" at `open_idx`, quotes and comments respected."""
    depth, i, n = 0, open_idx, len(text)
    while i < n:
        ch = text[i]
        if ch in "'\"":
            end = text.find(ch, i + 1)
            if end < 0:
                return None
            i = end + 1
            continue
        if text.startswith("--", i):
            end = text.find("\n", i)
            i = n if end < 0 else end + 1
            continue
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return text[open_idx + 1:i], i + 1
        i += 1
    return None


def parse_custom_query_sql(sql_text: str) -> str | None:
    """
    The Data Import custom query a visualization's generated SQL reads from,
    or None. Only a derived table that is its statement's sole source counts
    (a cube mixing a custom query with plain tables has no one query of its
    own), and every such statement must read the same query.
    """
    queries: dict[str, str] = {}
    for m in _DERIVED_TABLE_OPEN_RE.finditer(sql_text or ""):
        found = _balanced_paren_body(sql_text, m.end() - 1)
        if found is None:
            continue
        body, after = found
        query = body.replace("\r\n", "\n").replace("\r", "\n").strip()
        if not re.match(r"(select|with)\b", query, re.IGNORECASE) or _GENERATED_ALIAS_RE.search(query):
            continue
        alias = _DERIVED_TABLE_ALIAS_RE.match(sql_text, after)
        if _NEXT_SOURCE_RE.match(sql_text, alias.end() if alias else after):
            return None
        queries.setdefault(re.sub(r"\s+", " ", query).lower(), query)
    return next(iter(queries.values())) if len(queries) == 1 else None
