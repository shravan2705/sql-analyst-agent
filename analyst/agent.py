"""The analyst loop: the model explores the schema, writes SQL, reads errors, fixes its own
queries, checks its numbers, then answers with the table and the SQL it used."""
from __future__ import annotations

import json
from typing import Any, Dict, List

from .db import QueryError, ReadOnlyDB
from .tools import TOOLS, execute

SYSTEM = """You are a careful data analyst for an online shop. Answer the question using the SQLite database.

Business definitions (use exactly these):
- revenue = SUM(order_items.quantity * order_items.unit_price) over orders with status = 'completed'.
  unit_price is what the customer paid; products.list_price is the catalog price, not revenue.
- an order counts as an order only when status = 'completed'.
- refund rate = refunded orders / (completed + refunded orders).

How to work:
- Look at the schema before guessing column names. If a query fails, read the error and fix it.
- Aggregate in SQL. Never invent numbers: every figure must come from a query result.
- Check your result when you can (for example: group totals add up to the overall total).
- You have read-only access. If asked to change data, explain that and say what a DBA would run.
- Finish with: a one-line answer, the result as a small markdown table, the final SQL, and the checks you ran."""


def run(question: str, brain, db: ReadOnlyDB, max_steps: int = 10, log=print) -> Dict[str, Any]:
    messages: List[Dict[str, Any]] = [{"role": "user", "content": question}]
    stats = {"queries": 0, "errors": 0}
    for step in range(1, max_steps + 1):
        reply = brain.respond(SYSTEM, messages, TOOLS)
        messages.append({"role": "assistant", "content": reply["content"]})
        calls = [b for b in reply["content"] if b["type"] == "tool_use"]
        for b in reply["content"]:
            if b["type"] == "text" and b["text"].strip() and calls:
                log(f"  {brain.label}: {b['text']}")
        if reply["stop_reason"] != "tool_use":
            answer = "\n".join(b["text"] for b in reply["content"] if b["type"] == "text")
            return {"answer": answer, "steps": step, "messages": messages, **stats}
        results = []
        for c in calls:
            shown = c["input"].get("sql") or c["input"].get("table") or ""
            log(f"  -> {c['name']}({' '.join(shown.split())})")
            try:
                out, err = execute(db, c["name"], c["input"]), False
            except (QueryError, KeyError) as exc:
                out, err = f"Error: {exc}", True
            if c["name"] == "run_sql":
                stats["queries"] += 1
                stats["errors"] += err
            log(f"  <- {'ERROR ' if err else ''}{out[:110]}{'...' if len(out) > 110 else ''}")
            results.append({"type": "tool_result", "tool_use_id": c["id"], "content": out, "is_error": err})
        messages.append({"role": "user", "content": results})
    return {"answer": "[stopped: too many steps]", "steps": max_steps, "messages": messages, **stats}
