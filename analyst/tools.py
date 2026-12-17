"""The three tools the analyst gets. None of them can change data."""
from __future__ import annotations

import json
from typing import Any, Dict, List

from .db import QueryError, ReadOnlyDB

TOOLS: List[Dict[str, Any]] = [
    {"name": "list_tables", "description": "List the tables in the database.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "describe_table",
     "description": "Show a table's CREATE statement and 3 sample rows. Use it before querying a table you haven't seen.",
     "input_schema": {"type": "object", "properties": {"table": {"type": "string"}}, "required": ["table"]}},
    {"name": "run_sql",
     "description": ("Run ONE read-only SQLite SELECT and get up to 50 rows back. Aggregate in SQL rather than "
                     "pulling raw rows. Writes, PRAGMA and ATTACH are refused."),
     "input_schema": {"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"]}},
]


def execute(db: ReadOnlyDB, name: str, args: Dict[str, Any]) -> str:
    """Run a tool. Errors raise QueryError so the loop can hand them back to the model as is_error."""
    if name == "list_tables":
        return json.dumps(db.tables())
    if name == "describe_table":
        create = db.table_sql(args["table"])
        cols, rows, _ = db.query(f'SELECT * FROM "{args["table"]}" LIMIT 3')
        return json.dumps({"create": " ".join(create.split()), "sample": [dict(zip(cols, r)) for r in rows]})
    if name == "run_sql":
        cols, rows, truncated = db.query(args["sql"])
        return json.dumps({"columns": cols, "rows": rows, "truncated": truncated})
    raise QueryError(f"unknown tool {name}")
