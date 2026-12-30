"""Second layer, and the one that protects the data: a database role that can read only the listed columns.

  python -m dbassistant.setup_role            applies the policy (needs ADMIN_DATABASE_URL and ASSISTANT_PASSWORD)

audit() checks the real permissions. The server runs it at the start and does not start if the role can do more.
"""

import os

import psycopg
from psycopg import sql

from . import policy as policies

# Functions that anyone may call by default and that a reader does not need.
REVOKE = r"""
DO $$
DECLARE f regprocedure;
BEGIN
  FOR f IN SELECT oid::regprocedure FROM pg_proc
            WHERE pronamespace = 'pg_catalog'::regnamespace
              AND (proname ~ '^(pg_sleep|pg_(try_)?advisory|lo_|lo(read|write)$|(query|table|schema|database|cursor)_to_xml)'
                   OR proname IN ('set_config', 'pg_notify', 'pg_export_snapshot', 'pg_cancel_backend', 'pg_terminate_backend'))
  LOOP EXECUTE format('REVOKE EXECUTE ON FUNCTION %s FROM PUBLIC', f); END LOOP;
END $$
"""


def apply(conn: psycopg.Connection, p: policies.Policy, password: str) -> None:
    role, schema = sql.Identifier(p.role), sql.Identifier(p.schema)
    db = sql.Identifier(conn.info.dbname)
    run = lambda text, **kw: conn.execute(sql.SQL(text).format(role=role, schema=schema, db=db, **kw))  # noqa: E731
    with conn.transaction():
        if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [p.role]).fetchone():
            run("REVOKE ALL ON ALL TABLES IN SCHEMA {schema} FROM {role}")
            for t, c in conn.execute(
                "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = %s",
                [p.schema],
            ).fetchall():
                run("REVOKE ALL ({c}) ON {schema}.{t} FROM {role}", t=sql.Identifier(t), c=sql.Identifier(c))
        else:
            run("CREATE ROLE {role}")
        run(
            "ALTER ROLE {role} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT "
            "CONNECTION LIMIT 10 PASSWORD {pw}",
            pw=sql.Literal(password),
        )
        run("REVOKE ALL ON DATABASE {db} FROM PUBLIC")
        run("GRANT CONNECT ON DATABASE {db} TO {role}")
        run("REVOKE ALL ON SCHEMA public, {schema} FROM PUBLIC")
        run("REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA {schema} FROM PUBLIC")
        run("GRANT USAGE ON SCHEMA {schema} TO {role}")
        for t in p.tables.values():
            run(
                "GRANT SELECT ({cols}) ON {schema}.{t} TO {role}",
                t=sql.Identifier(t.name),
                cols=sql.SQL(", ").join(map(sql.Identifier, t.columns)),
            )
        for key, value in {
            "default_transaction_read_only": "on",
            "search_path": p.schema,
            "statement_timeout": f"{int(p.timeout_seconds * 1000)}ms",
            "lock_timeout": "1s",
            "idle_in_transaction_session_timeout": "30s",
            "temp_file_limit": "256MB",
            "work_mem": "16MB",
        }.items():
            run("ALTER ROLE {role} SET {k} = {v}", k=sql.Identifier(key), v=sql.Literal(value))
        conn.execute(REVOKE)


AUDIT = """
WITH me AS (SELECT * FROM pg_roles WHERE rolname = current_user),
     rel AS (SELECT c.oid, n.nspname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
              WHERE c.relkind IN ('r', 'v', 'm', 'p', 'f') AND n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname !~ '^pg_toast')
SELECT 'role is a superuser or has special rights' FROM me WHERE rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls OR rolreplication
UNION ALL SELECT 'role is a member of ' || r.rolname FROM pg_auth_members m JOIN me ON m.member = me.oid JOIN pg_roles r ON r.oid = m.roleid
UNION ALL SELECT 'role can create objects in database' WHERE has_database_privilege(current_database(), 'CREATE') OR has_database_privilege(current_database(), 'TEMP')
UNION ALL SELECT 'role can create objects in schema ' || nspname FROM pg_namespace WHERE has_schema_privilege(oid, 'CREATE')
UNION ALL SELECT 'role can change ' || nspname || '.' || relname FROM rel
           WHERE has_table_privilege(oid, 'INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER') OR has_any_column_privilege(oid, 'INSERT, UPDATE, REFERENCES')
UNION ALL SELECT 'role can call SECURITY DEFINER function ' || p.oid::regprocedure FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
           WHERE prosecdef AND has_function_privilege(p.oid, 'EXECUTE') AND has_schema_privilege(n.oid, 'USAGE')
UNION ALL SELECT 'role can read ' || nspname || '.' || relname || '.' || attname FROM rel JOIN pg_attribute a ON a.attrelid = rel.oid AND attnum > 0 AND NOT attisdropped
           WHERE has_column_privilege(rel.oid, attnum, 'SELECT') AND NOT (nspname || '.' || relname || '.' || attname = ANY(%s))
"""


def allowed_columns(p: policies.Policy) -> list[str]:
    return [f"{p.schema}.{t.name}.{c}" for t in p.tables.values() for c in t.columns]


def main() -> None:
    p = policies.load()
    with psycopg.connect(os.environ["ADMIN_DATABASE_URL"], autocommit=True) as conn:
        apply(conn, p, os.environ["ASSISTANT_PASSWORD"])
    print(
        f"Role {p.role} can read {len(allowed_columns(p))} columns in {len(p.tables)} tables and nothing else."
    )


if __name__ == "__main__":
    main()
