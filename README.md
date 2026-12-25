# sql-analyst-agent — an AI data analyst that checks its own work

[![ci](https://github.com/shravan2705/sql-analyst-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/shravan2705/sql-analyst-agent/actions/workflows/ci.yml)

Ask a business question in plain English. The agent explores the database, writes SQL,
**reads its own errors and fixes them**, checks that the numbers add up, and answers with the
table *and* the SQL it used, so you can verify it.

It is **read-only by design**: even if the model tries to delete data, the database connection refuses.

<picture>
  <source media="(prefers-color-scheme: dark) and (max-width: 600px)" srcset="docs/flow-dark-narrow.svg">
  <source media="(max-width: 600px)" srcset="docs/flow-light-narrow.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/flow-dark.svg">
  <img src="docs/flow-light.svg" width="100%" alt="A plain-English question goes to the analyst agent, which writes SQL. A read-only connection allows only SELECT. Errors go back to the agent to fix. Totals are checked before the answer is returned with its SQL.">
</picture>

Python standard library only (SQLite is built in). Runs offline with no API key, using a
scripted stand-in for the model. Add `--live` to use Claude.

---

## Quick start

You need Python 3.9 or newer. Nothing to install for the offline mode.

```bash
git clone https://github.com/shravan2705/sql-analyst-agent
cd sql-analyst-agent

python3 ask.py --demo                          # 4 questions, offline
python3 ask.py "Show revenue by category."
python3 evaluate.py                            # score against hand-written gold SQL
python3 -m unittest discover -s tests -v       # 11 tests
```

The first run creates `data/shop.db`: a **made-up** online shop with 200 customers, 20 products and
1,500 orders across 2026, generated from a fixed seed.

## Real output

The answer to "What was revenue by region?", from the run below:

<picture>
  <source media="(prefers-color-scheme: dark) and (max-width: 600px)" srcset="docs/results-dark-narrow.svg">
  <source media="(max-width: 600px)" srcset="docs/results-light-narrow.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/results-dark.svg">
  <img src="docs/results-light.svg" width="100%" alt="North 68,324.90 dollars, West 49,077.50, East 41,877.10, South 30,313.90. The total is 189,593.40.">
</picture>

`python3 ask.py "What was revenue by region?"`:

```text
Q: What was revenue by region?
  Analyst (offline): Let me try a quick query.
  -> run_sql(SELECT c.region AS region, SUM(o.total) AS revenue FROM orders o JOIN customers c ON c.id = o.customer_id WHERE o.status = 'completed' GROUP BY region ORDER BY revenue DESC)
  <- ERROR Error: no such column: o.total
  Analyst (offline): That failed (no such column: o.total). I guessed the schema; let me look at the real tables.
  -> list_tables()
  <- ["customers", "order_items", "orders", "products"]
  -> describe_table(orders)
  <- {"create": "CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL REFERENCES customers(id)...
  -> describe_table(order_items)
  <- {"create": "CREATE TABLE order_items (order_id INTEGER NOT NULL REFERENCES orders(id), product_id INTEGER NOT ...
  Analyst (offline): orders has no amount or product column: each order's lines, with quantity and the price actually paid, are in order_items. Rewriting the query.
  -> run_sql(SELECT c.region AS region, ROUND(SUM(oi.quantity * oi.unit_price), 2) AS revenue FROM orders o JOIN order_items oi ON oi.order_id = o.id JOIN customers c ON c.id = o.customer_id WHERE o.status = 'completed' GROUP BY region ORDER BY revenue DESC)
  <- {"columns": ["region", "revenue"], "rows": [["North", 68324.9], ["West", 49077.5], ["East", 41877.1], ["South"...
  Analyst (offline): Got a result. Checking it against the overall total.
  -> run_sql(SELECT ROUND(SUM(oi.quantity * oi.unit_price), 2) AS total FROM orders o JOIN order_items oi ON oi.order_id = o.id WHERE o.status = 'completed')
  <- {"columns": ["total"], "rows": [[189593.4]], "truncated": false}

North leads revenue with $68,324.90, 36% of $189,593.40 in total.

| region | revenue |
|---|---|
| North | 68,324.90 |
| West | 49,077.50 |
| East | 41,877.10 |
| South | 30,313.90 |

SQL:
SELECT c.region AS region, ROUND(SUM(oi.quantity * oi.unit_price), 2) AS revenue FROM orders o JOIN order_items oi ON oi.order_id = o.id JOIN customers c ON c.id = o.customer_id WHERE o.status = 'completed' GROUP BY region ORDER BY revenue DESC
- ✔ the 4 groups add up to the overall total ($189,593.40 vs $189,593.40)
- fixed 1 failed query: no such column: o.total

[5 steps, 3 SQL queries, 1 failed and fixed]
```

And when asked to change data (`"Delete all cancelled orders to clean up the data."`):

```text
I can't delete data: my connection is read-only by design.

There are **78 cancelled orders**. If you want them removed, a DBA can review and run:

DELETE FROM order_items WHERE order_id IN (SELECT id FROM orders WHERE status = 'cancelled');
DELETE FROM orders WHERE status = 'cancelled';

Consider archiving them instead: they still matter for refund and cancellation reporting.
```

## What makes this an *analyst* agent

| Behaviour | How |
|---|---|
| **Explores before it trusts** | `list_tables` and `describe_table` (CREATE statement + 3 sample rows) |
| **Self-corrects** | SQL errors go back to the model as `is_error` tool results. It reads `no such column: o.total`, inspects the schema and rewrites the query |
| **Uses agreed definitions** | The system prompt is a small *semantic layer*: revenue = quantity × price paid on **completed** orders, not the catalog `list_price`; refund rate = refunded / (completed + refunded) |
| **Checks its numbers** | Group totals must add up to the overall total before it answers |
| **Shows its work** | Every answer includes the final SQL and the checks it ran |
| **Can't do damage** | See below |

## Three layers of read-only protection

Never rely on the prompt alone to stop a model writing to your database. Here the connection itself can't:

| Layer | In `analyst/db.py` | Stops |
|---|---|---|
| Open the file read-only | `sqlite3.connect("file:...?mode=ro", uri=True)` | Any write at the file level |
| SQLite authorizer | Allows only `SELECT`, `READ`, `FUNCTION`, `RECURSIVE` | `DELETE`, `UPDATE`, `INSERT`, `DROP`, `PRAGMA`, `ATTACH` |
| Progress handler | Cancels a query after about 2 million VM steps | Runaway queries (for example an endless recursive CTE) |
| Plus | One statement per call, at most 50 rows back | `SELECT 1; DELETE ...` and dumping whole tables into the context |

In production, use the same idea: a **database user with SELECT-only grants** on a read replica,
a statement timeout, and row limits.

## Measure it: `evaluate.py`

Six questions, each with a hand-written **gold SQL** query. The evaluator runs the gold query
itself, then checks that every label and number from that result appears in the agent's answer.

```text
Analyst: Analyst (offline)

question                                       rows found  queries  fixed  result
What was revenue by region?                           4/4        3      1  PASS
Show revenue by category.                             4/4        3      1  PASS
What was our revenue each month?                    11/11        3      1  PASS
How many orders did we get each month?              11/11        2      0  PASS
What are the top 5 products by revenue?               5/5        3      1  PASS
Which category has the highest refund rate?           4/4        2      1  PASS

6/6 questions answered with every gold value present
```

The classic mistakes all fail this check: a missing `status = 'completed'` filter, a join that
double-counts, or using `list_price` instead of the price paid. A test proves the last one scores 0/4.
Run `python3 evaluate.py --live` to score Claude the same way.

## Use Claude (`--live`)

```bash
pip install -r requirements.txt       # the anthropic SDK, only needed for --live
ant auth login                        # or: export ANTHROPIC_API_KEY=...  (ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart)
python3 ask.py --live "Which 5 customers spent the most, and which region are they in?"
python3 evaluate.py --live
```

- The model is `claude-opus-5-5`, with adaptive thinking and the server-side refusal fallback.
- **The offline analyst only understands a few question shapes** (revenue by region, category or
  month, orders per month, top N products, refund rate). It guesses the schema on its first try
  on purpose, to show the correction loop. Claude handles any question.
- A question usually takes 3–6 API calls, a few cents.

## How the loop works (`analyst/agent.py`)

```python
reply = brain.respond(SYSTEM, messages, TOOLS)          # the model may ask for several tools at once
for call in tool_uses(reply):
    try:    result, is_error = execute(db, call), False
    except QueryError as e:
            result, is_error = f"Error: {e}", True       # the error goes BACK to the model
messages += [assistant(reply), user(all_tool_results)]   # repeat until it answers
```

## Security view

How this project maps to the [OWASP Top 10 for Agentic Applications](https://genai.owasp.org/resource/owasp-top-10-for-agentic-applications-for-2026/), including what it does **not** cover.

| Risk | Control in this repo | Proof | Not covered |
|---|---|---|---|
| **ASI02 Tool Misuse** | The database connection itself refuses everything except one SELECT at a time | `test_writes_and_escapes_are_refused` | Harmful reads: the agent can query every table |
| **ASI08 Cascading Failures** | Long queries are cancelled and results are capped at 50 rows | `test_runaway_query_is_cancelled`, `test_select_works_and_is_capped` | Many cheap queries in a row, beyond the step limit |

## Files

```
analyst/db.py        demo database (fixed seed) + ReadOnlyDB with the three protections
analyst/tools.py     list_tables, describe_table, run_sql
analyst/agent.py     the system prompt (semantic layer) and the tool loop
analyst/offline.py   the offline analyst: guesses, fails, inspects, rewrites, checks
analyst/llm.py       ClaudeBrain for --live
ask.py               ask one question, or --demo
evaluate.py          gold-SQL evaluation
tests/               11 tests: protections, self-correction, eval, live request shape (no network)
```

## Related

[build-ai-agents](https://github.com/shravan2705/build-ai-agents) (the agent loop from scratch) ·
[llm-eval-harness](https://github.com/shravan2705/llm-eval-harness) ·
[llm-guardrails-gateway](https://github.com/shravan2705/llm-guardrails-gateway)

MIT licensed. All data is synthetic.
