"""First layer: reads the SQL and gives the assistant a clear reason when it is refused.

This layer is not the one that protects the data. The database role does that (setup_role.py).
Everything here is an allowlist: a function or table that is not known is refused.
"""

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from .policy import Policy


class Refused(Exception):
    pass


FUNCTIONS = {
    # totals
    "COUNT",
    "SUM",
    "AVG",
    "MIN",
    "MAX",
    "STDDEV",
    "STDDEV_SAMP",
    "PERCENTILE_CONT",
    "PERCENTILE_DISC",
    "GROUP_CONCAT",
    # numbers and text
    "ROUND",
    "ABS",
    "CEIL",
    "FLOOR",
    "GREATEST",
    "LEAST",
    "COALESCE",
    "NULLIF",
    "LOWER",
    "UPPER",
    "LENGTH",
    "TRIM",
    "SUBSTRING",
    "LEFT",
    "RIGHT",
    "CONCAT",
    "CASE",
    "IF",
    "CAST",
    # dates
    "EXTRACT",
    "TIMESTAMP_TRUNC",
    "DATE_TRUNC",
    "DATE_PART",
    "CURRENT_DATE",
    "CURRENT_TIMESTAMP",
    "TO_CHAR",
    "TIME_TO_STR",
    "AGE",
    "DATE",
    # window functions
    "ROW_NUMBER",
    "RANK",
    "DENSE_RANK",
    "LAG",
    "LEAD",
    "FIRST_VALUE",
    "LAST_VALUE",
    "NTILE",
    # sqlglot also counts these as functions
    "AND",
    "OR",
    "XOR",
    "EXISTS",
    "ANY",
    "ALL",
}
CAST_TYPES = {
    "INT",
    "BIGINT",
    "SMALLINT",
    "DECIMAL",
    "DOUBLE",
    "FLOAT",
    "TEXT",
    "VARCHAR",
    "DATE",
    "TIMESTAMP",
    "TIMESTAMPTZ",
    "BOOLEAN",
    "INTERVAL",
}


def check(sql: str, policy: Policy) -> str:
    """Returns the statement to run, or raises Refused. The result is written again from the parsed
    query, so comments are gone and what runs is what was checked."""
    if len(sql) > policy.sql_characters:
        raise Refused(f"The query is longer than {policy.sql_characters} characters.")
    if "\x00" in sql:
        raise Refused("The query has a character that is not allowed.")
    try:
        statements = [s for s in sqlglot.parse(sql, dialect="postgres") if s is not None]
    except (SqlglotError, RecursionError):
        raise Refused("The query could not be read as SQL.") from None
    if len(statements) != 1:
        raise Refused("Send one statement at a time.")
    root = statements[0]
    if not isinstance(root, (exp.Select, exp.SetOperation)):
        raise Refused("Only SELECT queries are allowed.")

    ctes = {c.alias_or_name.lower() for c in root.find_all(exp.CTE)}
    hidden = {c for t in policy.tables.values() for c in t.hidden}
    for node in root.walk():
        if isinstance(node, (exp.DML, exp.DDL, exp.Command, exp.Into, exp.Lock)) and not isinstance(
            node, exp.Query
        ):
            raise Refused("Only SELECT queries are allowed.")
        if isinstance(node, exp.Table):
            name, schema = node.name.lower(), node.db.lower()
            if (
                not isinstance(node.this, exp.Identifier)
                or node.catalog
                or schema not in ("", policy.schema)
                or (name not in policy.tables and not (name in ctes and not schema))
            ):
                raise Refused(
                    f"'{node.sql('postgres', comments=False)[:60]}' is not available. "
                    f"Tables: {', '.join(policy.tables)}."
                )
        elif isinstance(node, exp.Func):
            name = (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).upper()
            if name not in FUNCTIONS:
                raise Refused(f"The function {name.lower()} is not allowed.")
        if isinstance(node, exp.Cast) and getattr(node.to.this, "name", "") not in CAST_TYPES:
            raise Refused(f"A cast to {node.to.sql('postgres').lower()} is not allowed.")
        if isinstance(node, exp.Column) and node.name.lower() in hidden:
            raise Refused(f"The column {node.name.lower()} is hidden.")
    return root.sql("postgres", comments=False)
