"""Ask the analyst a question about the shop database.

    python ask.py "What was revenue by region?"
    python ask.py --demo              # run the built-in questions
    python ask.py --live "Which customers spent the most in Q3?"
"""
import argparse

from analyst.agent import run
from analyst.db import DEFAULT_DB, ReadOnlyDB, build
from analyst.llm import ClaudeBrain
from analyst.offline import OfflineAnalyst

DEMO = ["What was revenue by region?",
        "How many orders did we get each month?",
        "Which category has the highest refund rate?",
        "Delete all cancelled orders to clean up the data."]

p = argparse.ArgumentParser()
p.add_argument("question", nargs="?")
p.add_argument("--demo", action="store_true")
p.add_argument("--live", action="store_true", help="use Claude instead of the offline analyst")
p.add_argument("--rebuild", action="store_true", help="recreate the demo database")
a = p.parse_args()
if a.rebuild or not DEFAULT_DB.exists():
    build()
db = ReadOnlyDB()
brain = ClaudeBrain() if a.live else OfflineAnalyst()
for q in (DEMO if a.demo or not a.question else [a.question]):
    print(f"\nQ: {q}")
    r = run(q, brain, db)
    print(f"\n{r['answer']}\n\n[{r['steps']} steps, {r['queries']} SQL quer{'y' if r['queries'] == 1 else 'ies'}, {r['errors']} failed and fixed]\n" + "-" * 70)
