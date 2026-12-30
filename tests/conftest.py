import json
import os
import sys
from pathlib import Path

import psycopg
import pytest
from mcp import Client, StdioServerParameters

import seed
from dbassistant import policy, setup_role

ROOT = Path(__file__).parent.parent
ADMIN = os.environ.get("TEST_DATABASE_URL")
if not ADMIN:
    pytest.exit("TEST_DATABASE_URL is not set. Run: scripts/with-postgres.sh python -m pytest", 2)
POLICY = policy.load()
KEEP = Path(os.environ["KEEP_RESULTS"]).resolve() if os.environ.get("KEEP_RESULTS") else None


def keep(name, entry):
    """With KEEP_RESULTS=<folder>, a run also writes down what each request got back."""
    if KEEP:
        with open(KEEP / name, "a") as f:
            f.write(json.dumps(entry) + "\n")


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(scope="session")
def data():
    return seed.generate()


@pytest.fixture(scope="session")
def admin(data):
    with psycopg.connect(ADMIN, autocommit=True) as conn:
        seed.load(conn, data)
        setup_role.apply(conn, POLICY, "test-only")
        yield conn


@pytest.fixture(scope="session")
def reader_url(admin):
    i = admin.info
    return f"postgresql://{POLICY.role}:test-only@{i.host}:{i.port}/{i.dbname}"


@pytest.fixture(scope="session")
def log_file(tmp_path_factory):
    if KEEP:
        KEEP.mkdir(exist_ok=True)
        for old in KEEP.iterdir():
            old.unlink()
    return (KEEP or tmp_path_factory.mktemp("log")) / "query-log.jsonl"


def server(url, log):
    """The real server as a separate process, started the way Claude Desktop starts it."""
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "dbassistant.server"],
        cwd=str(ROOT),
        env={"DATABASE_URL": url, "QUERY_LOG": str(log)},
    )


@pytest.fixture
async def client(reader_url, log_file):
    async with Client(server(reader_url, log_file)) as c:
        yield c


def entries(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines()]


async def ask(client, sql, question="test"):
    r = await client.call_tool("query", {"question": question, "sql": sql})
    keep(
        "replies.jsonl",
        {
            "question": question,
            "sql": sql,
            "is_error": r.is_error,
            "text": r.content[0].text if r.is_error else None,
            "answer": r.structured_content,
        },
    )
    return r


def text(result):
    return " ".join(c.text for c in result.content) + json.dumps(result.structured_content or {})
