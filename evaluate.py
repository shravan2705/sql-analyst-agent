"""Score the analyst against hand-written "gold" SQL.

For each question we run a trusted query ourselves, then check that every label and
number from that result appears in the agent's answer. Wrong joins, a missing
status filter or using list_price instead of unit_price all show up as misses.

    python evaluate.py           # offline analyst
    python evaluate.py --live    # Claude (about 7 questions x a few calls)
"""
import argparse
import sys

from analyst.agent import run
from analyst.db import DEFAULT_DB, ReadOnlyDB, build
from analyst.llm import ClaudeBrain
from analyst.offline import OfflineAnalyst

R = "ROUND(SUM(oi.quantity * oi.unit_price), 2)"
J = "FROM orders o JOIN order_items oi ON oi.order_id = o.id"
CASES = [
    ("What was revenue by region?",
     f"SELECT c.region, {R} {J} JOIN customers c ON c.id = o.customer_id WHERE o.status = 'completed' GROUP BY 1"),
    ("Show revenue by category.",
     f"SELECT p.category, {R} {J} JOIN products p ON p.id = oi.product_id WHERE o.status = 'completed' GROUP BY 1"),
    ("What was our revenue each month?",
     f"SELECT strftime('%Y-%m', o.order_date), {R} {J} WHERE o.status = 'completed' GROUP BY 1"),
    ("How many orders did we get each month?",
     "SELECT strftime('%Y-%m', order_date), COUNT(*) FROM orders WHERE status = 'completed' GROUP BY 1"),
    ("What are the top 5 products by revenue?",
     f"SELECT p.name, {R} AS r {J} JOIN products p ON p.id = oi.product_id WHERE o.status = 'completed' "
     "GROUP BY p.id ORDER BY r DESC LIMIT 5"),
    ("Which category has the highest refund rate?",
     "SELECT p.category, ROUND(1.0 * COUNT(DISTINCT CASE WHEN o.status = 'refunded' THEN o.id END) / "
     f"COUNT(DISTINCT CASE WHEN o.status IN ('completed', 'refunded') THEN o.id END), 3) {J} "
     "JOIN products p ON p.id = oi.product_id GROUP BY 1"),
]


def forms(v):
    if isinstance(v, float) and v < 1:
        return {f"{v:.1%}", f"{v * 100:.1f}%", f"{v:.3f}", f"{v:.2f}"}
    if isinstance(v, float):
        return {f"{v:,.2f}", f"{v:.2f}", f"{v:,.1f}", f"{v:.1f}", f"{v:,.0f}"}
    if isinstance(v, int):
        return {str(v), f"{v:,}"}
    return {str(v)}


def score(answer: str, gold_rows):
    hits = sum(1 for row in gold_rows if all(any(f in answer for f in forms(v)) for v in row))
    return hits, len(gold_rows)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--live", action="store_true")
    a = p.parse_args()
    if not DEFAULT_DB.exists():
        build()
    db = ReadOnlyDB()
    brain = ClaudeBrain() if a.live else OfflineAnalyst()
    passed = 0
    print(f"Analyst: {brain.label}\n")
    print(f"{'question':<46} {'rows found':>10}  {'queries':>7}  {'fixed':>5}  result")
    for q, gold in CASES:
        _, rows, _ = db.query(gold)
        r = run(q, brain, db, log=lambda *x, **k: None)
        hits, n = score(r["answer"], rows)
        ok = hits == n
        passed += ok
        print(f"{q:<46} {f'{hits}/{n}':>10}  {r['queries']:>7}  {r['errors']:>5}  {'PASS' if ok else 'FAIL'}")
    print(f"\n{passed}/{len(CASES)} questions answered with every gold value present")
    return 0 if passed == len(CASES) else 1


if __name__ == "__main__":
    sys.exit(main())
