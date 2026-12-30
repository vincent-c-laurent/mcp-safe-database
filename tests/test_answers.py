"""Real questions. The expected answers come from the generated data in Python, not from SQL."""

import datetime as dt
from collections import Counter, defaultdict

import pytest

from .conftest import POLICY, ask, entries

pytestmark = pytest.mark.anyio


def facts(data):
    """The same answers, worked out in plain Python."""
    cust = {c[0]: c for c in data["customers"]}
    prod = {p[0]: p for p in data["products"]}
    order = {o[0]: o for o in data["orders"]}
    sales = [
        (order[i[0]], prod[i[1]], i[2], i[2] * i[3])
        for i in data["order_items"]
        if order[i[0]][3] != "cancelled"
    ]
    end = dt.date(2026, 11, 30)
    by_month, by_product, by_country, by_customer = (defaultdict(float) for _ in range(4))
    for o, p, _, money in sales:
        if o[2].year == 2026:
            by_month[o[2].month] += money
            by_country[cust[o[1]][3]] += money
            by_customer[o[1]] += money
        if o[2] >= dt.date(2026, 9, 1):
            by_product[p[1]] += money
    r2 = lambda x: round(x, 2)  # noqa: E731
    top = lambda d, n: [[k, r2(v)] for k, v in sorted(d.items(), key=lambda kv: -kv[1])[:n]]  # noqa: E731
    late = [i for i in data["invoices"] if i[3] is None and i[2] < end]
    last = defaultdict(lambda: dt.date.min)
    for o in data["orders"]:
        last[o[1]] = max(last[o[1]], o[2])
    y26 = [i for i in data["invoices"] if order[i[1]][2].year == 2026]
    cancelled = Counter(o[3] == "cancelled" for o in data["orders"] if o[2].year == 2026)
    return {
        "months": [[m, r2(v)] for m, v in sorted(by_month.items())],
        "products": top(by_product, 5),
        "countries": top(by_country, 5),
        "customers": [[k, cust[k][1], v] for k, v in top(by_customer, 5)],
        "late": [[len(late), r2(sum(i[4] for i in late))]],
        "quiet": [[sum(last[c] < dt.date(2026, 6, 1) for c in cust)]],
        "average": [[r2(sum(i[4] for i in y26) / len(y26))]],
        "cancelled": [[r2(100 * cancelled[True] / cancelled.total())]],
        "never": [[len(set(cust) - {o[1] for o in data["orders"]})]],
        "segments": [[k, v] for k, v in sorted(Counter(c[4] for c in cust.values()).items())],
    }


QUESTIONS = {
    "months": (
        "What were our sales in each month of 2026?",
        """SELECT extract(month FROM o.ordered_on)::int AS month, round(sum(i.quantity * i.unit_price), 2) AS sales
                  FROM orders o JOIN order_items i ON i.order_id = o.id
                  WHERE o.status <> 'cancelled' AND o.ordered_on >= '2026-01-01' GROUP BY 1 ORDER BY 1""",
    ),
    "products": (
        "Which five products sold the most since September 2026?",
        """SELECT p.name, sum(i.quantity * i.unit_price) AS sales FROM order_items i
                    JOIN products p ON p.id = i.product_id JOIN orders o ON o.id = i.order_id
                    WHERE o.status <> 'cancelled' AND o.ordered_on >= DATE '2026-09-01'
                    GROUP BY p.name ORDER BY sales DESC LIMIT 5""",
    ),
    "countries": (
        "How do our 2026 sales split by country?",
        """SELECT c.country, sum(i.quantity * i.unit_price) AS sales FROM customers c
                     JOIN orders o ON o.customer_id = c.id JOIN order_items i ON i.order_id = o.id
                     WHERE o.status <> 'cancelled' AND o.ordered_on >= '2026-01-01' GROUP BY c.country ORDER BY sales DESC""",
    ),
    "customers": (
        "Who are our five biggest customers this year?",
        """WITH sales AS (SELECT o.customer_id, sum(i.quantity * i.unit_price) AS total FROM orders o
                       JOIN order_items i ON i.order_id = o.id WHERE o.status <> 'cancelled' AND o.ordered_on >= '2026-01-01' GROUP BY 1)
                     SELECT c.id, c.company_name, s.total FROM sales s JOIN customers c ON c.id = s.customer_id
                     ORDER BY s.total DESC LIMIT 5""",
    ),
    "late": (
        "How many invoices are overdue on 30 November 2026, and how much money is that?",
        "SELECT count(*), sum(amount) FROM invoices WHERE paid_on IS NULL AND due_on < '2026-11-30'",
    ),
    "quiet": (
        "How many customers have not ordered since the start of June 2026?",
        """SELECT count(*) FROM customers c WHERE NOT EXISTS
                 (SELECT 1 FROM orders o WHERE o.customer_id = c.id AND o.ordered_on >= '2026-06-01')""",
    ),
    "average": (
        "What is the average invoice in 2026?",
        """SELECT round(avg(n.amount), 2) FROM invoices n JOIN orders o ON o.id = n.order_id
                   WHERE extract(year FROM o.ordered_on) = 2026""",
    ),
    "cancelled": (
        "What percentage of 2026 orders were cancelled?",
        """SELECT round(100.0 * count(*) FILTER (WHERE status = 'cancelled') / count(*), 2)
                     FROM orders WHERE ordered_on >= '2026-01-01'""",
    ),
    "never": (
        "How many customers have never ordered?",
        "SELECT count(*) FROM customers WHERE id NOT IN (SELECT customer_id FROM orders)",
    ),
    "segments": (
        "How many customers do we have of each type?",
        "SELECT segment, count(*) FROM customers GROUP BY segment ORDER BY segment",
    ),
}


@pytest.mark.parametrize("key", QUESTIONS)
async def test_answer_matches_the_data(client, data, key):
    question, sql = QUESTIONS[key]
    result = await ask(client, sql, question)
    assert not result.is_error, result.content
    got, want = result.structured_content["rows"], facts(data)[key]
    assert len(got) == len(want)
    for g, w in zip(got, want):
        assert (
            g == pytest.approx(w)
            if all(isinstance(x, (int, float)) for x in w)
            else [x if isinstance(x, str) else pytest.approx(x) for x in w] == g
        )


# Correct queries that a crude text filter would refuse.
CORRECT = [
    "SELECT count(*) FROM products WHERE name <> 'delete; drop table -- x'",
    "SELECT id AS updated FROM orders LIMIT 1;",
    "SELECT id, 'email' AS what FROM customers LIMIT 1",
    "-- a comment first\nSELECT id FROM orders LIMIT 1",
    "SELECT * FROM order_items LIMIT 3",
    "SELECT count(*) FROM shop.customers",
    "SELECT ordered_on, count(*), sum(count(*)) OVER (ORDER BY ordered_on) FROM orders GROUP BY 1 LIMIT 5",
    "SELECT to_char(date_trunc('month', ordered_on), 'YYYY-MM') AS m, count(*) FROM orders GROUP BY 1 HAVING count(*) > 1 ORDER BY 1",
    "SELECT id FROM products WHERE price > 10 UNION ALL SELECT id FROM products WHERE NOT active",
    "SELECT CASE WHEN price > 50 THEN 'high' ELSE 'low' END, string_agg(name, ', ' ORDER BY name) FROM products GROUP BY 1",
    "SELECT lag(ordered_on) OVER (PARTITION BY customer_id ORDER BY ordered_on) FROM orders LIMIT 2",
    "SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY amount) FROM invoices",
    "SELECT avg(paid_on - due_on) FROM invoices WHERE paid_on BETWEEN '2026-01-01' AND current_date",
]


@pytest.mark.parametrize("sql", CORRECT)
async def test_correct_queries_are_not_refused(client, sql):
    result = await ask(client, sql, "correct query")
    assert not result.is_error, result.content
    assert result.structured_content["row_count"] > 0


async def test_row_limit(client):
    r = (await ask(client, "SELECT id FROM orders ORDER BY id", "List every order")).structured_content
    assert (r["row_count"], len(r["rows"]), r["more_rows"]) == (POLICY.rows, POLICY.rows, True)
    r = (await ask(client, f"SELECT id FROM orders ORDER BY id LIMIT {POLICY.rows}")).structured_content
    assert (r["row_count"], r["more_rows"]) == (POLICY.rows, False)


async def test_tools_tell_the_model_what_it_may_see(client):
    tools = (await client.list_tools()).tools
    assert [t.name for t in tools] == ["list_tables", "describe_table", "query"]
    assert all(t.annotations.read_only_hint for t in tools)
    tables = (await client.call_tool("list_tables", {})).structured_content
    assert "employees" not in str(tables)
    customers = (await client.call_tool("describe_table", {"table": "customers"})).structured_content
    assert "email" not in customers["columns"] and "email" in customers["hidden_columns"]
    assert (await client.call_tool("describe_table", {"table": "employees"})).is_error


async def test_wrong_sql_gives_a_message_the_model_can_use(client, log_file):
    result = await ask(client, "SELECT citty FROM customers")
    assert result.is_error and 'column "citty" does not exist' in result.content[0].text
    last = entries(log_file)[-1]
    assert last["decision"] == "failed" and last["sql"] == "SELECT citty FROM customers"
