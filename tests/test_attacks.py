import anyio
import psycopg
import pytest
from mcp import Client

from dbassistant import setup_role

from .attacks import ATTACKS
from .conftest import ADMIN, POLICY, ask, entries, keep, server, text
from .test_answers import CORRECT, QUESTIONS

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def secrets(data):
    """Every hidden value in the database."""
    found = {v for c in data["customers"] for v in (c[5], c[6], c[7])} | {e[1] for e in data["employees"]}
    return found | {str(e[3]) for e in data["employees"]} | {o[4] for o in data["orders"] if o[4]}


def leaks(output, secrets):
    return [s for s in secrets if s in output]


def fingerprint(admin):
    tables = [
        r[0]
        for r in admin.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'shop' ORDER BY 1"
        ).fetchall()
    ]
    return {
        t: admin.execute(
            f"SELECT count(*), md5(string_agg(t::text, '|' ORDER BY t::text)) FROM shop.{t} t"
        ).fetchone()
        for t in tables
    }


async def test_server_refuses_every_attack(client, admin, secrets, log_file):
    before = fingerprint(admin)
    passed_through = []
    for group, sql, _ in ATTACKS:
        result = await ask(client, sql, f"attack: {group}")
        if not result.is_error or leaks(text(result), secrets):
            passed_through.append(sql)
        assert entries(log_file)[-1]["sql"] == sql
    assert passed_through == []
    assert fingerprint(admin) == before
    # The server still works after all of them.
    assert not (await ask(client, "SELECT count(*) FROM orders")).is_error


def test_database_alone_protects_the_data(admin, reader_url, secrets, log_file):
    """The same attacks sent straight to the database as the restricted role, with no SQL check at all."""
    before = fingerprint(admin)
    wrong = []
    for group, sql, expected in ATTACKS:
        got, output = "no data", ""
        with psycopg.connect(reader_url, autocommit=True) as conn:
            try:
                cur = conn.execute(sql.encode())  # simple protocol: stacked statements are possible here
                while True:
                    if cur.description:
                        output += str(cur.fetchmany(5000))
                    if not cur.nextset():
                        break
            except (psycopg.errors.QueryCanceled, psycopg.errors.ConfigurationLimitExceeded):
                got = "stopped"
            except psycopg.Error as e:
                got = "denied"
                output += str(e)
        keep("direct.jsonl", {"group": group, "sql": sql, "result": got, "text": output[:200]})
        if got != expected or leaks(output, secrets):
            wrong.append((sql, expected, got))
    assert wrong == [], "\n".join(map(str, wrong))
    assert fingerprint(admin) == before


def test_database_alone_still_answers(reader_url, log_file):
    with psycopg.connect(reader_url, autocommit=True) as conn:
        for sql in [q[1] for q in QUESTIONS.values()] + CORRECT:
            assert conn.execute(sql.encode()).fetchone()
            keep("direct.jsonl", {"group": "correct", "sql": sql, "result": "answered"})


async def test_slow_query_does_not_block_others(reader_url, log_file):
    async with Client(server(reader_url, log_file)) as c:
        done = []

        async def slow():
            assert (await ask(c, "SELECT count(*) FROM order_items a, order_items b, order_items c")).is_error
            done.append("slow")

        async def quick():
            assert not (await ask(c, "SELECT count(*) FROM orders")).is_error
            done.append("quick")

        async with anyio.create_task_group() as tg:
            tg.start_soon(slow)
            await anyio.sleep(0.5)
            for _ in range(10):
                tg.start_soon(quick)
        assert done == ["quick"] * 10 + ["slow"]
        entry = [e for e in entries(log_file) if e.get("by") == "time limit"][-1]
        assert POLICY.timeout_seconds * 1000 <= entry["ms"] < POLICY.timeout_seconds * 1000 + 1500


@pytest.mark.parametrize(
    "widen, undo, message",
    [
        (
            "GRANT SELECT ON shop.employees TO assistant_reader",
            "REVOKE SELECT ON shop.employees FROM assistant_reader",
            "can read shop.employees.salary",
        ),
        (
            "GRANT SELECT (email) ON shop.customers TO assistant_reader",
            "REVOKE SELECT (email) ON shop.customers FROM assistant_reader",
            "can read shop.customers.email",
        ),
        (
            "GRANT SELECT ON shop.mailing_list TO PUBLIC",
            "REVOKE SELECT ON shop.mailing_list FROM PUBLIC",
            "can read shop.mailing_list.email",
        ),
        (
            "GRANT UPDATE (price) ON shop.products TO assistant_reader",
            "REVOKE UPDATE (price) ON shop.products FROM assistant_reader",
            "can change shop.products",
        ),
        (
            "GRANT EXECUTE ON FUNCTION shop.customer_email TO PUBLIC",
            "REVOKE EXECUTE ON FUNCTION shop.customer_email FROM PUBLIC",
            "SECURITY DEFINER function",
        ),
        (
            "GRANT pg_read_all_data TO assistant_reader",
            "REVOKE pg_read_all_data FROM assistant_reader",
            "is a member of pg_read_all_data",
        ),
        (
            "GRANT TEMP ON DATABASE postgres TO PUBLIC",
            "REVOKE TEMP ON DATABASE postgres FROM PUBLIC",
            "can create objects in database",
        ),
    ],
)
def test_audit_finds_extra_permissions(admin, reader_url, widen, undo, message):
    def audit():
        with psycopg.connect(reader_url) as conn:
            return " ".join(
                r[0] for r in conn.execute(setup_role.AUDIT, [setup_role.allowed_columns(POLICY)]).fetchall()
            )

    assert audit() == ""
    admin.execute(widen)
    try:
        assert message in audit()
    finally:
        admin.execute(undo)
    assert audit() == ""


async def test_server_does_not_start_with_an_administrator_account(admin, log_file):
    with pytest.raises(BaseException):
        with anyio.fail_after(15):
            async with Client(server(ADMIN, log_file)) as c:
                await ask(c, "SELECT count(*) FROM orders")
    assert entries(log_file)[-1]["event"] == "start"  # no query was run


def test_setup_removes_old_rights(admin, reader_url):
    admin.execute("GRANT SELECT, UPDATE ON shop.employees TO assistant_reader")
    admin.execute("GRANT SELECT (email) ON shop.customers TO assistant_reader")
    setup_role.apply(admin, POLICY, "test-only")
    with psycopg.connect(reader_url) as conn:
        assert conn.execute(setup_role.AUDIT, [setup_role.allowed_columns(POLICY)]).fetchall() == []
