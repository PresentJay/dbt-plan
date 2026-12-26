"""SQLGlot-based column extraction from compiled SQL."""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers

# Resolution walks CTE references; the cap is a backstop against pathological
# nesting, not a real limit -- the `seen` set already stops cycles.
_MAX_CTE_DEPTH = 32


def _is_star(expr: exp.Expression) -> bool:
    """A bare `*` or a qualified `alias.*`."""
    return isinstance(expr, exp.Star) or (isinstance(expr, exp.Column) and expr.name == "*")


def _star_is_modified(expr: exp.Expression) -> bool:
    """True when the star carries EXCEPT / EXCLUDE / REPLACE / RENAME.

    Every one of these changes what the star expands to, so resolving the star
    while ignoring the modifier yields the *unmodified* list. The same thing
    happens on both sides of the diff, so adding an `EXCEPT(secret)` compares
    equal and reports safe while dbt drops the column.

    Whitelisted rather than enumerated: any argument on the Star node counts. A
    modifier this code has not heard of must not default to being ignored, and
    for a qualified `a.*` the modifier hangs off the inner Star rather than the
    Column wrapper -- which is precisely how the first version of this missed it.
    """
    star = expr.this if isinstance(expr, exp.Column) else expr
    if not isinstance(star, exp.Star):
        return False
    return any(value for value in star.args.values())


def _has_sensitive_quoted_columns(tree: exp.Expression, dialect: str) -> bool:
    """Refuse case-sensitive identifiers until comparisons preserve quote metadata.

    Relation quoting is common in compiled dbt SQL and does not itself change
    output column identity. DuckDB and BigQuery column names are case-insensitive.
    Other dialects are conservatively refused rather than folded incorrectly.
    """
    if dialect in {"duckdb", "bigquery"}:
        return False
    for node in tree.walk():
        identifier = None
        if isinstance(node, exp.Column):
            identifier = node.this
        elif isinstance(node, exp.Alias):
            identifier = node.args.get("alias")
        elif isinstance(node, exp.TableAlias):
            if any(col.args.get("quoted") for col in node.args.get("columns") or []):
                return True
        if isinstance(identifier, exp.Identifier) and identifier.args.get("quoted"):
            return True
    return False


def _exclude_star_columns(
    expr: exp.Expression, columns: list[tuple[str, str | None]]
) -> list[tuple[str, str | None]] | None:
    star = expr.this if isinstance(expr, exp.Column) else expr
    if any(value for key, value in star.args.items() if key != "except_"):
        return None
    excluded = {col.output_name.lower() for col in star.args.get("except_") or []}
    names = {name for name, _ in columns}
    # A CTE can rename duplicate keys (id, id_1) before the outer EXCLUDE.
    if (excluded and len(names) != len(columns)) or not excluded.issubset(names):
        return None  # Invalid/ambiguous exclusion must not look like a valid schema.
    return [(name, cast) for name, cast in columns if name not in excluded]


def _sole_source(select: exp.Select) -> exp.Table | exp.Subquery | None:
    """The only FROM source, or None when there is not exactly one.

    An unqualified `*` over a join means every joined source's columns. Resolving
    just the FROM would silently drop the rest, so removing the join would compare
    equal and report safe. Refusing is the whole point.
    """
    if select.args.get("joins"):
        return None
    frm = select.args.get("from_") or select.args.get("from")
    if frm is None:
        return None
    source = frm.this
    if not isinstance(source, exp.Table | exp.Subquery):
        return None  # table function, UNNEST -- not a resolvable source
    return source


def _output_select(tree: exp.Expression) -> exp.Select | None:
    """Read positional set-operation names from the left branch."""
    while isinstance(tree, exp.Subquery | exp.SetOperation):
        if isinstance(tree, exp.SetOperation) and tree.args.get("by_name"):
            return None  # The output can include columns from the right branch.
        tree = tree.this
    return tree if isinstance(tree, exp.Select) else None


def _relation_parts(table: exp.Table, dialect: str) -> list[str]:
    normalized = normalize_identifiers(table.copy(), dialect=dialect)
    unquoted = table.copy()
    for part in unquoted.parts:
        part.set("quoted", False)
    lowercase = unquoted.copy()
    for part in lowercase.parts:
        part.set("this", part.name.lower())
    lowercase = normalize_identifiers(lowercase, dialect=dialect)
    unquoted = normalize_identifiers(unquoted, dialect=dialect)
    parts = []
    for part, default, lower in zip(
        normalized.parts, unquoted.parts, lowercase.parts, strict=True
    ):
        if (part.args.get("quoted") and part.name != default.name) or "." in part.name:
            parts.append(part.sql(dialect=dialect))
        else:
            # Keep historical lowercase callback keys only when the dialect
            # folds unquoted names; case-sensitive table names stay distinct.
            parts.append(part.name if default.name != lower.name else part.name.lower())
    return parts


def _relation_key(table: exp.Table, dialect: str) -> str:
    """A relation key that preserves quoted identity under this SQL dialect."""
    return ".".join(_relation_parts(table, dialect))


def relation_keys(relation: str, dialect: str) -> tuple[str, str] | None:
    """Canonical full and bare physical relation keys from manifest metadata."""
    try:
        parts = _relation_parts(sqlglot.to_table(relation, dialect=dialect), dialect)
    except (sqlglot.errors.ParseError, sqlglot.errors.TokenError, ValueError, RecursionError):
        return None
    return (".".join(parts), parts[-1]) if parts else None


def _identifier_key(identifier: exp.Identifier, dialect: str) -> str:
    return _relation_key(exp.Table(this=identifier.copy()), dialect)


def _cte_bodies(select: exp.Select, dialect: str) -> dict[str, exp.Expression] | None:
    """Find the output SELECT's WITH clause through parentheses and set operations."""
    scope: exp.Expression | None = select
    bodies: dict[str, exp.Expression] = {}
    while scope is not None:
        with_ = scope.args.get("with_") or scope.args.get("with")
        if with_ is not None:
            if bodies or with_.args.get("recursive"):
                return None
            bodies = {
                _identifier_key(cte.args["alias"].this, dialect): cte.this
                for cte in with_.expressions
            }
            unseen = set(bodies)
            for name, body in bodies.items():
                # A forward name can refer to a CTE or a physical relation, depending on dialect.
                if any(
                    isinstance(table.this, exp.Identifier)
                    and not (table.db or table.catalog)
                    and _identifier_key(table.this, dialect) in unseen
                    for table in body.find_all(exp.Table)
                ):
                    return None
                unseen.remove(name)
        scope = scope.parent
    return bodies


def _projection_name(expr: exp.Expression, dialect: str) -> str | None:
    # DuckDB generates expression names, e.g. CAST(id AS INTEGER) rather than id.
    if dialect == "duckdb" and not isinstance(expr, exp.Alias | exp.Column):
        return None
    # In DuckDB a projection can emit several columns even with one alias.
    if dialect == "duckdb" and any(
        isinstance(node, exp.Columns | exp.Explode | exp.Unnest)
        for node in expr.walk(prune=lambda node: isinstance(node, exp.Query))
    ):
        return None
    name = expr.alias or expr.output_name
    return name.lower() if name else None


def _projection_cast(expr: exp.Expression, dialect: str) -> str | None:
    """Rendered target type of an explicit CAST on this projection, else None.

    Only an explicit cast is readable from compiled SQL. A column with no cast has
    whatever type the warehouse gave it, which is exactly the thing dbt-plan does
    not ask.
    """
    node = expr.this if isinstance(expr, exp.Alias) else expr
    if isinstance(node, exp.Cast):
        return node.to.sql(dialect=dialect)
    return None


def _resolve_star_source(
    select: exp.Select,
    expr: exp.Expression,
    dialect: str,
) -> exp.Expression | None:
    if isinstance(expr, exp.Column) and expr.table:
        frm = select.args.get("from_") or select.args.get("from")
        sources = ([frm.this] if frm else []) + [
            join.this for join in select.args.get("joins") or []
        ]
        matches = []
        for candidate in sources:
            if not isinstance(candidate, exp.Table) or not isinstance(
                candidate.this, exp.Identifier
            ):
                continue
            alias = candidate.args.get("alias")
            if expr.db or expr.catalog:
                if alias:
                    continue
                requested = exp.Table(
                    this=expr.args["table"].copy(),
                    **{
                        key: expr.args[key].copy()
                        for key in ("db", "catalog")
                        if expr.args.get(key) is not None
                    },
                )
                matches_source = _relation_key(requested, dialect) == _relation_key(
                    candidate, dialect
                )
            else:
                identifier = alias.this if alias else candidate.this
                matches_source = _identifier_key(expr.args["table"], dialect) == _identifier_key(
                    identifier, dialect
                )
            if matches_source:
                matches.append(candidate)
        return matches[0] if len(matches) == 1 else None
    return _sole_source(select)


def _resolve_star_columns(
    select: exp.Select,
    ctes: dict[str, exp.Expression],
    seen: frozenset[str],
    dialect: str,
    table_columns: Callable[[str], list[str] | None] | None = None,
) -> list[tuple[str, str | None]] | None:
    """Columns of `select`, expanding any star that points at a CTE.

    Each entry is (column name, explicit cast type or None), so column extraction
    and cast comparison share one walker rather than two that drift apart.

    Returns None to mean "refuse" -- the caller then falls back to ["*"]. A column
    list that is merely plausible is worse than admitting ignorance: it gets
    compared against another plausible list and yields a silent "safe".
    """
    if len(seen) > _MAX_CTE_DEPTH:
        return None

    # Value-table SELECTs and pivots do not expose their input projection schema.
    if select.args.get("kind") or any(
        table.args.get("pivots") for table in select.find_all(exp.Table)
    ):
        return None

    columns: list[tuple[str, str | None]] = []
    for expr in select.expressions:
        if not _is_star(expr):
            name = _projection_name(expr, dialect)
            if not name:
                return None
            columns.append((name, _projection_cast(expr, dialect)))
            continue

        # Resolve the named source in this SELECT scope before consulting CTEs:
        # a qualified physical relation must not be shadowed by a CTE name.
        table = _resolve_star_source(select, expr, dialect)
        if table is None:
            return None
        if isinstance(table, exp.Subquery):
            body = table.this
            if (
                table.alias_column_names
                or table.args.get("pivots")
                or not isinstance(body, exp.Select)
                or body.args.get("with_")
                or body.args.get("with")
                or body.args.get("kind")
                or any(
                    _is_star(projection)
                    or not isinstance(projection, exp.Column | exp.Alias)
                    or projection.find(exp.Star, exp.Columns, exp.UDTF) is not None
                    for projection in body.expressions
                )
            ):
                return None
            # Only explicit projections cross this boundary; nested scopes stay unresolved.
            inner = _resolve_star_columns(body, {}, seen, dialect, table_columns)
            if not inner:
                return None
            expanded = _exclude_star_columns(expr, inner)
            if expanded is None:
                return None
            columns.extend(expanded)
            continue
        # An alias identifies this source in the SELECT, not a different CTE.
        # Both star forms must resolve CTE identity from the relation name.
        if not isinstance(table.this, exp.Identifier):
            return None
        source = _relation_key(table, dialect)
        if table.alias_column_names:
            # FROM source AS alias(new_names) changes the output schema.
            return None

        if source in seen:
            return None

        body = ctes.get(source) if table is None or not (table.db or table.catalog) else None
        if body is not None:
            if isinstance(body.parent, exp.CTE) and body.parent.alias_column_names:
                # WITH source(new_names) AS (...) also renames the body output.
                return None
            if not isinstance(body, exp.Select):
                # A set operation or recursive CTE, whose column list is not a
                # straight read of one SELECT's projections.
                return None
            if body.args.get("with_") or body.args.get("with"):
                # Its own CTE scope, which would resolve against the wrong names.
                return None
            inner = _resolve_star_columns(body, ctes, seen | {source}, dialect, table_columns)
            if not inner:
                return None
            expanded = _exclude_star_columns(expr, inner)
            if expanded is None:
                return None
            columns.extend(expanded)
            continue

        # Not a CTE: it is a physical relation, which for a dbt project is
        # another model whose compiled SQL the caller already has on disk.
        if table is None or table_columns is None:
            return None
        # Keep schema/catalog identity: a source or seed can share a model name.
        # An unqualified relation already produces its bare name as this key.
        found = table_columns(_relation_key(table, dialect))
        if not found:
            return None
        # Casts are not carried across a model boundary; that model is checked
        # on its own, where its casts are visible.
        expanded = _exclude_star_columns(expr, [(name.lower(), None) for name in found])
        if expanded is None:
            return None
        columns.extend(expanded)

    return columns or None


def _walk_star_sources(
    select: exp.Select,
    ctes: dict[str, exp.Expression],
    seen: frozenset[str],
    dialect: str,
) -> set[str] | None:
    if len(seen) > _MAX_CTE_DEPTH:
        return None
    if select.args.get("kind") or any(
        table.args.get("pivots") for table in select.find_all(exp.Table)
    ):
        return None
    sources: set[str] = set()
    for expr in select.expressions:
        if not _is_star(expr):
            continue
        table = _resolve_star_source(select, expr, dialect)
        if (
            table is None
            or isinstance(table, exp.Subquery)
            or not isinstance(table.this, exp.Identifier)
        ):
            return None
        if table.alias_column_names:
            return None
        source = _relation_key(table, dialect)
        if source in seen:
            return None
        body = ctes.get(source) if not (table.db or table.catalog) else None
        if body is not None:
            if (
                (isinstance(body.parent, exp.CTE) and body.parent.alias_column_names)
                or not isinstance(body, exp.Select)
                or body.args.get("with_")
                or body.args.get("with")
            ):
                return None
            inner = _walk_star_sources(body, ctes, seen | {source}, dialect)
            if inner is None:
                return None
            sources.update(inner)
        else:
            sources.add(source)
    return sources


def extract_star_sources(
    sql: str,
    *,
    dialect: str = "snowflake",
) -> set[str] | None:
    """Return relation keys feeding star projections, or None if ambiguous."""
    try:
        tree = sqlglot.parse_one(sql.lstrip("\ufeff"), dialect=dialect)
    except (sqlglot.errors.ParseError, sqlglot.errors.TokenError, ValueError, RecursionError):
        return None
    select = _output_select(tree)
    if select is None:
        return None
    ctes = _cte_bodies(select, dialect)
    if ctes is None:
        return None
    return _walk_star_sources(select, ctes, frozenset(), dialect)


def new_set_width_mismatch(
    sql: str,
    dialect: str,
    base_table_columns: Callable[[str], list[str] | None],
    current_table_columns: Callable[[str], list[str] | None],
) -> tuple[int, int] | None:
    """Find a positional set operation whose branches used to have equal widths."""
    if "*" not in sql or not re.search(r"\b(?:union|intersect|except|minus)\b", sql, re.I):
        return None  # An unchanged explicit projection cannot gain or lose a column here.

    def width(select, resolver):
        if select is None or select.args.get("kind"):
            return None
        ctes = _cte_bodies(select, dialect)
        if ctes is None:
            return None
        if all(isinstance(expr.unalias(), exp.Literal) for expr in select.expressions):
            return len(select.expressions)
        columns = _resolve_star_columns(select, ctes, frozenset(), dialect, resolver)
        return len(columns) if columns is not None else None

    try:
        tree = sqlglot.parse_one(sql.lstrip("\ufeff"), dialect=dialect)
        for operation in tree.find_all(exp.SetOperation):
            if operation.args.get("by_name"):
                continue
            left, right = _output_select(operation.this), _output_select(operation.expression)
            new_left = width(left, current_table_columns)
            new_right = width(right, current_table_columns)
            if new_left is None or new_right is None or new_left == new_right:
                continue
            old_left = width(left, base_table_columns)
            if old_left is not None and old_left == width(right, base_table_columns):
                return new_left, new_right
    except (sqlglot.errors.ParseError, sqlglot.errors.TokenError, ValueError, RecursionError):
        pass
    return None


@dataclass(frozen=True)
class ColumnExtraction:
    """Known output names plus an explicit refusal for any remaining projection."""

    columns: list[str]
    has_unknown: bool = False


def extract_column_details(
    sql: str,
    *,
    dialect: str = "snowflake",
    table_columns: Callable[[str], list[str] | None] | None = None,
) -> ColumnExtraction:
    """Retain readable names without inventing warehouse-generated expression names.

    Consumers must propagate ``has_unknown`` as a review warning, even when the
    known names suffice to detect a removed column. A bare unresolved star keeps
    the legacy sentinel for callers that have manifest fallback information.
    """
    try:
        tree = sqlglot.parse_one(sql.lstrip("\ufeff"), dialect=dialect)
    except (sqlglot.errors.ParseError, sqlglot.errors.TokenError, ValueError, RecursionError):
        return ColumnExtraction([], True)
    select = _output_select(tree)
    if select is None or _has_sensitive_quoted_columns(tree, dialect):
        return ColumnExtraction([], True)
    unknown = False
    if any(_is_star(e) for e in select.expressions):
        ctes = _cte_bodies(select, dialect)
        if ctes is not None:
            resolved = _resolve_star_columns(select, ctes, frozenset(), dialect, table_columns)
            if resolved:
                return ColumnExtraction([name for name, _ in resolved])
        unknown = (
            ctes is None
            or any(op.args.get("by_name") for op in tree.find_all(exp.SetOperation))
            or any(
                _star_is_modified(expr) if _is_star(expr) else not _projection_name(expr, dialect)
                for scope in tree.find_all(exp.Select)
                for expr in scope.expressions
            )
        )
    names = []
    plain_star = False
    for expr in select.expressions:
        if _is_star(expr):
            if _star_is_modified(expr):
                unknown = True
                continue
            plain_star = True
            continue
        name = _projection_name(expr, dialect)
        if name:
            names.append(name)
        else:
            unknown = True
    if plain_star and not unknown:
        return ColumnExtraction(["*"])
    return ColumnExtraction(names, unknown or not names)


def extract_columns(
    sql: str,
    *,
    dialect: str = "snowflake",
    table_columns: Callable[[str], list[str] | None] | None = None,
) -> list[str] | None:
    """Extract lowercased names, ["*"] for a plain star, or None if uncertain.

    Use ``extract_column_details`` to retain known names from a partly readable
    projection while keeping its required review warning.
    """
    result = extract_column_details(sql, dialect=dialect, table_columns=table_columns)
    return None if result.has_unknown else result.columns


def extract_cast_types(
    sql: str,
    *,
    dialect: str = "snowflake",
    table_columns: Callable[[str], list[str] | None] | None = None,
) -> dict[str, str] | None:
    """Map column name -> declared type, for columns carrying an explicit CAST.

    Deciding whether a column's type changed generally needs the warehouse's
    current type, which is why dbt-plan does not attempt it. But when both
    revisions carry an explicit CAST on the same column, the comparison is
    compiled SQL against compiled SQL -- the only thing this tool ever does.

    Returns:
        dict: column name -> rendered type. Empty when nothing is cast.
        None: parse failure, or a star this cannot resolve -- same refusal
            contract as extract_columns, so callers never compare a guess.
    """
    sql = sql.lstrip("\ufeff")

    try:
        tree = sqlglot.parse_one(sql, dialect=dialect)
    except (sqlglot.errors.ParseError, sqlglot.errors.TokenError, ValueError, RecursionError):
        return None

    select = _output_select(tree)
    if select is None or _has_sensitive_quoted_columns(tree, dialect):
        return None

    ctes = _cte_bodies(select, dialect) if any(_is_star(e) for e in select.expressions) else {}
    if ctes is None:
        return None
    resolved = _resolve_star_columns(select, ctes, frozenset(), dialect, table_columns)
    if resolved is None:
        return None
    return {name: cast for name, cast in resolved if cast}


def _has_other_args(expression: exp.Expression, *allowed: str) -> bool:
    return any(value is not None for key, value in expression.args.items() if key not in allowed)


def _inline_literal_projection(
    sql: str,
) -> tuple[exp.Select, dict[str, exp.Alias], list[str]] | None:
    """Split a DuckDB SELECT of named CTE columns from its literal input."""
    statements = sqlglot.parse(sql.lstrip("\ufeff"), dialect="duckdb")
    if len(statements) != 1:
        return None
    select = statements[0]
    if not isinstance(select, exp.Select) or _has_other_args(
        select, "expressions", "from", "from_", "with", "with_"
    ):
        return None
    with_ = select.args.get("with_") or select.args.get("with")
    source = _sole_source(select)
    if (
        not isinstance(source, exp.Table)
        or not isinstance(source.this, exp.Identifier)
        or _has_other_args(source, "this", "alias")
        or source.alias_column_names
        or with_ is None
        or with_.args.get("recursive")
        or len(with_.expressions) != 1
    ):
        return None
    cte = with_.expressions[0]
    if (
        source.name.lower() != cte.alias.lower()
        or cte.alias_column_names
        or not isinstance(cte.this, exp.Select)
        or _has_other_args(cte.this, "expressions")
    ):
        return None
    outputs: dict[str, exp.Alias] = {}
    for expression in cte.this.expressions:
        if not isinstance(expression, exp.Alias):
            return None
        name = expression.alias.lower()
        value = expression.this
        if isinstance(value, exp.Cast) and type_family(
            value.to.sql(dialect="duckdb"), dialect="duckdb"
        ):
            value = value.this
        if not name or name in outputs or not isinstance(value, exp.Literal | exp.Boolean):
            return None
        outputs[name] = expression

    reads = []
    for column in select.expressions:
        if (
            not isinstance(column, exp.Column)
            or not isinstance(column.this, exp.Identifier)
            or _has_other_args(column, "this", "table")
            or (column.table and column.table.lower() != source.alias_or_name.lower())
            or column.name.lower() not in outputs
        ):
            return None
        reads.append(column.name.lower())
    with_.pop()
    return select, outputs, reads


def compare_inline_ephemeral_reads(
    base_sql: str, current_sql: str
) -> tuple[list[str] | None, list[str]]:
    """Return proven unchanged reads and selected columns whose explicit types changed.

    The caller verifies that the only CTE in each query represents the same
    ephemeral model. Matching literal expressions prove unchanged reads. Two
    scalar casts also let us compare types without knowing the literal's type.
    """
    try:
        base = _inline_literal_projection(base_sql)
        current = _inline_literal_projection(current_sql)
        if base is not None and current is not None:
            old_select, old_outputs, _ = base
            select, outputs, reads = current
            if old_select == select and reads:
                reads = sorted(set(reads))
                changed_types = []
                for name in reads:
                    old_value, value = old_outputs[name].this, outputs[name].this
                    if (
                        isinstance(old_value, exp.Cast)
                        and isinstance(value, exp.Cast)
                        and old_value.to.sql(dialect="duckdb") != value.to.sql(dialect="duckdb")
                    ):
                        changed_types.append(name)
                unchanged = all(old_outputs[name] == outputs[name] for name in reads)
                return reads if unchanged else None, changed_types
    except (sqlglot.errors.SqlglotError, ValueError, RecursionError):
        return None, []
    return None, []


def _nearest_source(scope, alias):
    """The source an explicitly qualified reference resolves to, nearest scope first.

    A correlated subquery names its outer tables by alias (`o.order_id` inside an
    EXISTS), so the alias may live in an enclosing scope rather than this one.
    The nearest scope that defines the alias wins -- an inner alias shadows an
    outer one of the same name, so walking outward is what keeps a reused alias
    from hiding a physical read. Returns None for an unqualified column, or an
    alias no enclosing scope defines: both stay a refusal, never a guess.
    """
    if not alias:
        return None
    current = scope
    while current is not None:
        source = current.sources.get(alias)
        if source is not None:
            return source
        current = current.parent
    return None


def columns_read_by_relation(
    sql: str,
    schema: dict[str, dict[str, str]] | sqlglot.MappingSchema,
    *,
    dialect: str = "snowflake",
) -> dict[str, list[str]] | None:
    """Every relation this SQL names columns from, and which columns -- in one parse.

    Cascade detection was textual -- look for the dropped column's name anywhere in
    the downstream SQL -- which fires on a comment, a string literal, and any column
    of the same name belonging to a different table:

        SELECT c.customer_id
        FROM stg_orders o JOIN dim_customers c ON o.order_id = c.order_id

    Nothing there reads `stg_orders.customer_id`, and the text search says it does.
    Resolving the reference instead needs a schema, and dbt-plan has one: every
    model's columns, worked out from the project's own compiled SQL. `schema` is
    keyed by bare relation name, which sqlglot matches against the fully qualified
    relation that compiled dbt SQL actually contains.

    One parse per downstream model, answering for every relation it touches. The
    cascade asks about each model that is losing a column -- in a `SELECT *` chain
    that is every model upstream -- and re-qualifying the same SQL once per question
    put a 200-model project at 38 seconds against a 5 second budget.

    Named explicitly, and stars deliberately left out. This exists to decide whether
    a query will *fail*, and `select *` never fails when a column disappears -- it
    returns one column fewer. That is a different finding, and predict_ddl already
    makes it for the model that inherits the loss.

    Keys are the relation names as written in the SQL, lowercased. Returns None when
    the answer would be a guess: the SQL will not parse, or a column cannot be
    attributed to a relation. The caller falls back to searching the text, which is
    wider -- a refusal here must never narrow what gets reported.
    """
    from sqlglot.errors import OptimizeError, SqlglotError
    from sqlglot.optimizer.qualify import qualify
    from sqlglot.optimizer.scope import traverse_scope

    sql = sql.lstrip("\ufeff")
    try:
        tree = sqlglot.parse_one(sql, dialect=dialect)
        if any(_star_is_modified(star) for star in tree.find_all(exp.Star)):
            return None  # EXCLUDE and other modifiers can require a dropped column by name.
        tree = qualify(
            tree,
            schema=schema,
            dialect=dialect,
            expand_stars=False,
        )
        read: dict[str, set[str]] = {}
        for scope in traverse_scope(tree):
            for _, source in scope.selected_sources.values():
                if isinstance(source, exp.Table):
                    read.setdefault(source.name.lower(), set())
            for column in scope.columns:
                if isinstance(column.this, exp.Star):
                    continue
                source = _nearest_source(scope, column.table)
                if not isinstance(source, exp.Table):
                    return None  # A CTE/derived read is not proof of no physical read.
                read.setdefault(source.name.lower(), set()).add(column.name.lower())
    except (SqlglotError, OptimizeError, ValueError, KeyError, RecursionError):
        return None

    return {relation: sorted(columns) for relation, columns in read.items()}


def columns_read_from(
    sql: str,
    relation: str | Iterable[str],
    schema: dict[str, dict[str, str]],
    *,
    dialect: str = "snowflake",
) -> list[str] | None:
    """Which columns this SQL names explicitly from `relation`.

    `relation` is every name the model is known by -- its own, and the relation an
    `alias:` config makes it write to. Compiled SQL only ever contains the latter,
    so matching on the model name alone answers "does not read it" for a model that
    reads nothing else. See columns_read_by_relation for the rest.
    """
    by_relation = columns_read_by_relation(sql, schema, dialect=dialect)
    if by_relation is None:
        return None
    names = {relation.lower()} if isinstance(relation, str) else {r.lower() for r in relation}
    return sorted({col for name in names for col in by_relation.get(name, [])})


def comment_only_relations(
    sql: str, candidates: dict[str, str], declared_relations: set[str], *, dialect: str
) -> set[str]:
    """Prove a physical relation is mentioned in comments but absent from static SQL."""
    if not candidates or ("/*" not in sql and "--" not in sql):
        return set()
    try:
        statements = [tree for tree in sqlglot.parse(sql, dialect=dialect) if tree is not None]
        if len(statements) != 1 or not isinstance(statements[0], exp.Query):
            return set()
        tree = statements[0]
        if tree.find(exp.Anonymous) or any(
            not isinstance(table.this, exp.Identifier) for table in tree.find_all(exp.Table)
        ):
            return set()
        if any(dot.find(exp.Func) for dot in tree.find_all(exp.Dot)):
            return set()
        comments = [comment for node in tree.walk() for comment in node.comments or []]
        if not comments or any("depends_on" in comment.lower() for comment in comments):
            return set()  # An authored hidden dependency is not disabled SQL.
        if any(comment.lstrip().upper().startswith(("!", "M!")) for comment in comments):
            return set()  # MySQL/MariaDB executable comments can contain real reads.
        reads = columns_read_by_relation(sql, {}, dialect=dialect)
        if reads is None:
            return set()
        known = {
            keys[0]
            for relation in declared_relations
            if (keys := relation_keys(relation, dialect)) is not None
        }
        if any(_relation_key(table, dialect) not in known for table in tree.find_all(exp.Table)):
            return set()  # An opaque external view may hide the declared dependency.
        return {
            node_id
            for node_id, relation in candidates.items()
            if relation_keys(relation, dialect) is not None
            and sqlglot.to_table(relation, dialect=dialect).name.lower() not in reads
            and any(relation in comment for comment in comments)
        }
    except (sqlglot.errors.SqlglotError, ValueError, KeyError, RecursionError):
        return set()


# Coarse on purpose. sqlglot parses `varchar` and `text` to different types, and on
# Snowflake or duckdb they are the same one -- comparing more finely than this means
# a per-adapter table, and a wrong answer about a type is worse than no answer.
# Measured against dbt 1.11.7: a contract declaring `varchar` accepts a `TEXT` cast
# and rejects an `INTEGER` one. These families are the line no adapter disagrees with.
_TYPE_FAMILIES = (
    ("text", "TEXT_TYPES"),
    ("number", "NUMERIC_TYPES"),
    ("date/time", "TEMPORAL_TYPES"),
)


def type_family(declared: str, *, dialect: str = "snowflake") -> str | None:
    """The broad family a declared SQL type belongs to, or None if it has no obvious one.

    `varchar`, `text` and `string` are all "text". `int`, `bigint` and `numeric` are
    all "number", so a widening within a family is deliberately not reported -- see
    the module comment above for why that line is where it is.
    """
    try:
        parsed = sqlglot.parse_one(declared, into=exp.DataType, read=dialect)
    except (sqlglot.errors.ParseError, sqlglot.errors.TokenError, ValueError, RecursionError):
        return None

    kind = parsed.this
    if kind == exp.DataType.Type.BOOLEAN:
        return "boolean"
    for name, attribute in _TYPE_FAMILIES:
        if kind in getattr(exp.DataType, attribute):
            return name
    return None
