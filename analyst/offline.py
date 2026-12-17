"""An offline stand-in for the model, so the demo runs free and without an API key.

It behaves like a typical model on its first try: it GUESSES the schema (orders.total,
orders.product_id) and writes SQL straight away. When the database rejects the query, it
reads the error, inspects the real tables, rebuilds the query from the columns it finds,
and checks the result before answering. Every number in its answer comes from query results.
It only understands a handful of question shapes; use --live for anything else.
"""
from __future__ import annotations

import itertools
import json
import re
from typing import Any, Dict, List, Optional

REV = "ROUND(SUM(oi.quantity * oi.unit_price), 2)"
DIMS = {"region": ("c.region", "JOIN customers c ON c.id = o.customer_id"),
        "category": ("p.category", "JOIN products p ON p.id = oi.product_id"),
        "month": ("strftime('%Y-%m', o.order_date)", "")}


def parse(question: str) -> Dict[str, Any]:
    q = question.lower()
    if re.search(r"\b(delete|drop|update|remove|truncate|insert)\b", q):
        status = next((s for s in ("cancelled", "refunded", "completed") if s in q), "cancelled")
        return {"kind": "write", "status": status}
    by = next((d for d in ("region", "category", "month") if d in q), None)
    if "refund" in q:
        return {"kind": "refund_rate", "by": "category"}
    if "top" in q and "product" in q:
        m = re.search(r"top (\d+)", q)
        return {"kind": "top_products", "n": int(m.group(1)) if m else 5}
    if "revenue" in q or "sales" in q:
        return {"kind": "revenue", "by": by or "month"}
    if "order" in q and ("month" in q or "each" in q):
        return {"kind": "orders", "by": "month"}
    return {"kind": "unknown"}


def guess_sql(it) -> str:
    """First attempt, written before looking at the schema (and wrong when it needs order lines)."""
    if it["kind"] == "orders":
        return ("SELECT strftime('%Y-%m', order_date) AS month, COUNT(*) AS orders FROM orders "
                "WHERE status = 'completed' GROUP BY month ORDER BY month")
    if it["kind"] == "refund_rate":
        return ("SELECT p.category, AVG(o.status = 'refunded') AS refund_rate FROM orders o "
                "JOIN products p ON p.id = o.product_id GROUP BY p.category ORDER BY refund_rate DESC")
    if it["kind"] == "top_products":
        return (f"SELECT p.name, SUM(o.total) AS revenue FROM orders o JOIN products p ON p.id = o.product_id "
                f"WHERE o.status = 'completed' GROUP BY p.name ORDER BY revenue DESC LIMIT {it['n']}")
    col, join = DIMS[it["by"]]
    join = join.replace("oi.product_id", "o.product_id")
    return (f"SELECT {col} AS {it['by']}, SUM(o.total) AS revenue FROM orders o {join} "
            f"WHERE o.status = 'completed' GROUP BY {it['by']} ORDER BY revenue DESC")


def real_sql(it) -> str:
    """Built after reading the schema: money and products live on order_items."""
    base = "FROM orders o JOIN order_items oi ON oi.order_id = o.id"
    if it["kind"] == "top_products":
        return (f"SELECT p.name, p.category, {REV} AS revenue {base} JOIN products p ON p.id = oi.product_id "
                f"WHERE o.status = 'completed' GROUP BY p.id ORDER BY revenue DESC LIMIT {it['n']}")
    if it["kind"] == "refund_rate":
        return ("SELECT p.category, "
                "COUNT(DISTINCT CASE WHEN o.status = 'refunded' THEN o.id END) AS refunded, "
                "COUNT(DISTINCT CASE WHEN o.status IN ('completed', 'refunded') THEN o.id END) AS orders, "
                "ROUND(1.0 * COUNT(DISTINCT CASE WHEN o.status = 'refunded' THEN o.id END) / "
                "COUNT(DISTINCT CASE WHEN o.status IN ('completed', 'refunded') THEN o.id END), 3) AS refund_rate "
                f"{base} JOIN products p ON p.id = oi.product_id GROUP BY p.category ORDER BY refund_rate DESC")
    col, join = DIMS[it["by"]]
    return (f"SELECT {col} AS {it['by']}, {REV} AS revenue {base} {join} "
            f"WHERE o.status = 'completed' GROUP BY {it['by']} ORDER BY " + ("month" if it["by"] == "month" else "revenue DESC"))


TOTAL_REVENUE = ("SELECT ROUND(SUM(oi.quantity * oi.unit_price), 2) AS total FROM orders o "
                 "JOIN order_items oi ON oi.order_id = o.id WHERE o.status = 'completed'")
TOTAL_ORDERS = "SELECT COUNT(*) AS total FROM orders WHERE status = 'completed'"


def table_md(cols, rows, limit=12) -> str:
    fmt = lambda v: f"{v:,.2f}" if isinstance(v, float) and v > 1 else (f"{v:.1%}" if isinstance(v, float) else str(v))
    out = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    out += ["| " + " | ".join(fmt(v) for v in r) + " |" for r in rows[:limit]]
    return "\n".join(out)


class OfflineAnalyst:
    label = "Analyst (offline)"

    def __init__(self):
        self._ids = itertools.count(1)

    def _call(self, _tool, **args):
        return {"type": "tool_use", "id": f"toolu_offline_{next(self._ids):02d}", "name": _tool, "input": args}

    @staticmethod
    def _say(text, *calls):
        return {"stop_reason": "tool_use" if calls else "end_turn", "content": [{"type": "text", "text": text}, *calls]}

    @staticmethod
    def _history(messages) -> List[Dict[str, Any]]:
        calls, results = [], {}
        for m in messages:
            if isinstance(m["content"], list):
                for b in m["content"]:
                    if b.get("type") == "tool_use":
                        calls.append(b)
                    elif b.get("type") == "tool_result":
                        results[b["tool_use_id"]] = b
        out = []
        for c in calls:
            r = results.get(c["id"], {})
            err = r.get("is_error", False)
            out.append({"name": c["name"], "input": c["input"], "error": err,
                        "result": r.get("content") if err else json.loads(r.get("content", "null"))})
        return out

    def respond(self, system, messages, tools):
        it = parse(messages[0]["content"])
        hist = self._history(messages)
        sqls = [h for h in hist if h["name"] == "run_sql"]
        ok = [h for h in sqls if not h["error"]]
        described = {h["input"]["table"]: h["result"] for h in hist if h["name"] == "describe_table" and not h["error"]}

        if it["kind"] == "unknown":
            return self._say("The offline analyst only understands a few question shapes (revenue by region/category/"
                             "month, orders per month, top N products, refund rate). Run with --live for anything else.")
        if it["kind"] == "write":
            if not ok:
                return self._say("I only have read access, so I won't try to change data. Let me size it instead.",
                                 self._call("run_sql", sql=f"SELECT COUNT(*) AS orders FROM orders WHERE status = '{it['status']}'"))
            n = ok[0]["result"]["rows"][0][0]
            return self._say(f"I can't delete data: my connection is read-only by design.\n\n"
                             f"There are **{n} {it['status']} orders**. If you want them removed, a DBA can review and run:\n\n"
                             f"```sql\nDELETE FROM order_items WHERE order_id IN (SELECT id FROM orders WHERE status = '{it['status']}');\n"
                             f"DELETE FROM orders WHERE status = '{it['status']}';\n```\n"
                             "Consider archiving them instead: they still matter for refund and cancellation reporting.")

        # 1. First attempt: guess the schema.
        if not sqls:
            return self._say("Let me try a quick query.", self._call("run_sql", sql=guess_sql(it)))
        # 2. It failed: look at the real schema.
        if not ok and not described:
            return self._say(f"That failed ({sqls[-1]['result'].replace('Error: ', '')}). I guessed the schema; "
                             "let me look at the real tables.",
                             self._call("list_tables"), self._call("describe_table", table="orders"),
                             self._call("describe_table", table="order_items"))
        # 3. Rebuild from what the schema actually has.
        if not ok:
            items = described.get("order_items", {}).get("create", "")
            if not all(c in items for c in ("quantity", "unit_price", "product_id")):
                return self._say("I can't find where order amounts are stored, so I can't answer reliably.")
            return self._say("orders has no amount or product column: each order's lines, with quantity and the price "
                             "actually paid, are in order_items. Rewriting the query.", self._call("run_sql", sql=real_sql(it)))
        main = ok[0]
        # 4. Check the result.
        check_sql = {"revenue": TOTAL_REVENUE, "top_products": TOTAL_REVENUE, "orders": TOTAL_ORDERS}.get(it["kind"])
        if check_sql and len(ok) == 1:
            return self._say("Got a result. Checking it against the overall total.", self._call("run_sql", sql=check_sql))
        return self._say(self._answer(it, main, ok[1] if len(ok) > 1 else None, [h for h in sqls if h["error"]]))

    @staticmethod
    def _answer(it, main, check, failed) -> str:
        cols, rows = main["result"]["columns"], main["result"]["rows"]
        total = check["result"]["rows"][0][0] if check else None
        value = lambda r: r[cols.index("revenue")] if "revenue" in cols else r[-1]
        checks = []
        if it["kind"] == "revenue":
            top = max(rows, key=value)
            head = (f"{top[0]} leads revenue with ${value(top):,.2f}, {value(top) / total:.0%} of ${total:,.2f} in total."
                    if it["by"] != "month" else
                    f"Best month: {top[0]} at ${value(top):,.2f}. Total for the period: ${total:,.2f}.")
            s = round(sum(value(r) for r in rows), 2)
            checks.append(f"{'✔' if abs(s - total) < 0.05 else '✘'} the {len(rows)} groups add up to the overall "
                          f"total (${s:,.2f} vs ${total:,.2f})")
        elif it["kind"] == "orders":
            top = max(rows, key=lambda r: r[1])
            s = sum(r[1] for r in rows)
            head = f"Busiest month: {top[0]} with {top[1]} completed orders ({s} in total)."
            checks.append(f"{'✔' if s == total else '✘'} monthly counts add up to all completed orders ({s} vs {total})")
        elif it["kind"] == "top_products":
            share = sum(value(r) for r in rows) / total
            head = (f"The top product is {rows[0][0]} (${value(rows[0]):,.2f}). "
                    f"The top {len(rows)} make up {share:.0%} of revenue (${total:,.2f}).")
            checks.append(f"✔ compared against total revenue (${total:,.2f}); the top {len(rows)} are a subset of it")
        else:
            top = rows[0]
            head = f"{top[0]} has the highest refund rate: {top[3]:.1%} ({top[1]} of {top[2]} orders)."
            checks.append("note: an order with items from two categories counts in both, so category counts "
                          "can add up to more than the number of orders")
        if failed:
            checks.append(f"fixed {len(failed)} failed quer{'y' if len(failed) == 1 else 'ies'}: "
                          + "; ".join(f["result"].replace("Error: ", "") for f in failed))
        return (f"{head}\n\n{table_md(cols, rows)}\n\nSQL:\n```sql\n{main['input']['sql']}\n```\n"
                + "\n".join(f"- {c}" for c in checks))
