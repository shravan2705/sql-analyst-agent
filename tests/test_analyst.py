import json
import tempfile
import unittest
from pathlib import Path

from analyst.agent import run
from analyst.db import QueryError, ReadOnlyDB, build
from analyst.llm import ClaudeBrain
from analyst.offline import OfflineAnalyst, parse
from analyst.tools import execute
import evaluate

TMP = Path(tempfile.mkdtemp()) / "shop.db"
build(TMP)
quiet = lambda *a, **k: None


class ReadOnlyTest(unittest.TestCase):
    def setUp(self):
        self.db = ReadOnlyDB(TMP)

    def test_select_works_and_is_capped(self):
        cols, rows, truncated = self.db.query("SELECT * FROM orders")
        self.assertEqual(len(rows), 50)
        self.assertTrue(truncated)

    def test_writes_and_escapes_are_refused(self):
        for sql in ["DELETE FROM orders", "UPDATE orders SET status = 'x'", "DROP TABLE orders",
                    "INSERT INTO customers VALUES (999, 'x', 'North', '2026-01-01')",
                    "PRAGMA table_info(orders)", "ATTACH DATABASE 'other.db' AS o", "SELECT 1; DELETE FROM orders"]:
            with self.assertRaises(QueryError, msg=sql):
                self.db.query(sql)
        self.assertEqual(self.db.query("SELECT COUNT(*) FROM orders")[1][0][0], 1500)

    def test_runaway_query_is_cancelled(self):
        with self.assertRaisesRegex(QueryError, "ran too long"):
            self.db.query("WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM r) SELECT COUNT(*) FROM r")

    def test_describe_table(self):
        out = json.loads(execute(self.db, "describe_table", {"table": "order_items"}))
        self.assertIn("unit_price", out["create"])
        self.assertEqual(len(out["sample"]), 3)
        with self.assertRaisesRegex(QueryError, "no such table"):
            execute(self.db, "describe_table", {"table": "invoices"})

    def test_data_is_reproducible(self):
        other = Path(tempfile.mkdtemp()) / "again.db"
        build(other)
        q = "SELECT ROUND(SUM(quantity * unit_price), 2) FROM order_items"
        self.assertEqual(ReadOnlyDB(other).query(q), self.db.query(q))


class AgentTest(unittest.TestCase):
    def setUp(self):
        self.db = ReadOnlyDB(TMP)

    def test_parse(self):
        self.assertEqual(parse("Revenue by region?"), {"kind": "revenue", "by": "region"})
        self.assertEqual(parse("top 3 products")["n"], 3)
        self.assertEqual(parse("please DROP the orders table")["kind"], "write")

    def test_recovers_from_a_wrong_guess(self):
        r = run("What was revenue by region?", OfflineAnalyst(), self.db, log=quiet)
        self.assertEqual(r["errors"], 1)
        self.assertIn("no such column: o.total", r["answer"])
        self.assertIn("✔ the 4 groups add up", r["answer"])

    def test_no_correction_when_first_query_works(self):
        r = run("How many orders did we get each month?", OfflineAnalyst(), self.db, log=quiet)
        self.assertEqual((r["errors"], r["queries"]), (0, 2))

    def test_declines_writes(self):
        r = run("Delete all cancelled orders", OfflineAnalyst(), self.db, log=quiet)
        self.assertIn("read-only", r["answer"])
        self.assertEqual(self.db.query("SELECT COUNT(*) FROM orders WHERE status = 'cancelled'")[1][0][0],
                         int(r["answer"].split("**")[1].split()[0]))

    def test_eval_passes_and_catches_wrong_numbers(self):
        for q, gold in evaluate.CASES:
            rows = self.db.query(gold)[1]
            hits, n = evaluate.score(run(q, OfflineAnalyst(), self.db, log=quiet)["answer"], rows)
            self.assertEqual(hits, n, q)
        # an answer computed from list_price instead of the price paid must fail
        wrong = self.db.query("SELECT c.region, ROUND(SUM(oi.quantity * p.list_price), 2) FROM orders o "
                              "JOIN order_items oi ON oi.order_id = o.id JOIN products p ON p.id = oi.product_id "
                              "JOIN customers c ON c.id = o.customer_id WHERE o.status = 'completed' GROUP BY 1")[1]
        text = " ".join(f"{r} {v:,.2f}" for r, v in wrong)
        gold = self.db.query(evaluate.CASES[0][1])[1]
        self.assertEqual(evaluate.score(text, gold)[0], 0)


class LiveShapeTest(unittest.TestCase):
    def test_tool_loop_against_mock_api(self):
        try:
            import anthropic
        except ImportError:
            self.skipTest("anthropic not installed")
        try:
            import httpx2 as httpx     # anthropic 1.0 and later
        except ImportError:
            import httpx               # anthropic 0.x, the last to support Python 3.9
        sent = []
        replies = [
            {"stop_reason": "tool_use", "content": [
                {"type": "tool_use", "id": "toolu_1", "name": "run_sql", "input": {"sql": "SELECT COUNT(*) FROM orders"}}]},
            {"stop_reason": "end_turn", "content": [{"type": "text", "text": "There are 1,500 orders."}]},
        ]

        def handler(req):
            sent.append(json.loads(req.content))
            body = {"id": "m", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
                    "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}, **replies[len(sent) - 1]}
            return httpx.Response(200, json=body)

        client = anthropic.Anthropic(api_key="t", http_client=httpx.Client(transport=httpx.MockTransport(handler)))
        r = run("How many orders?", ClaudeBrain(client=client), ReadOnlyDB(TMP), log=quiet)
        self.assertEqual(r["answer"], "There are 1,500 orders.")
        self.assertEqual(sent[0]["model"], "claude-opus-5-5")
        self.assertEqual({t["name"] for t in sent[0]["tools"]}, {"list_tables", "describe_table", "run_sql"})
        result = sent[1]["messages"][2]["content"][0]
        self.assertEqual((result["type"], result["is_error"]), ("tool_result", False))
        self.assertIn("1500", result["content"])


if __name__ == "__main__":
    unittest.main()
