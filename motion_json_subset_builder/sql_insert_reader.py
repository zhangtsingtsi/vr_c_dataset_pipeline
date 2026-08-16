"""Streaming reader for PostgreSQL INSERT statements from the data table."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Iterator


DATA_INSERT_RE = re.compile(
    r'^insert\s+into\s+"public"\."data"\s*'
    r'\(\s*"id"\s*,\s*"task_id"\s*,\s*"transmission_id"\s*,\s*"type"\s*,\s*"data"\s*\)\s*'
    r"values\s*\(\s*'((?:''|[^'])*)'\s*,\s*'((?:''|[^'])*)'\s*,\s*"
    r"'((?:''|[^'])*)'\s*,\s*'((?:''|[^'])*)'\s*,\s*'((?:''|[^'])*)'\s*\)\s*;\s*$",
    re.IGNORECASE | re.DOTALL,
)


def iter_sql_statements(path: Path, chunk_size: int = 1 << 20) -> Iterator[str]:
    """Yield semicolon-terminated SQL statements without splitting quoted strings."""
    buffer: list[str] = []
    in_single = False
    in_double = False
    pending_quote = False

    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            index = 0
            while index < len(chunk):
                char = chunk[index]
                buffer.append(char)
                if in_single:
                    if char == "'":
                        next_char = chunk[index + 1] if index + 1 < len(chunk) else None
                        if next_char == "'":
                            buffer.append(next_char)
                            index += 1
                        elif next_char is None:
                            pending_quote = True
                        else:
                            in_single = False
                elif in_double:
                    if char == '"':
                        next_char = chunk[index + 1] if index + 1 < len(chunk) else None
                        if next_char == '"':
                            buffer.append(next_char)
                            index += 1
                        else:
                            in_double = False
                elif char == "'":
                    in_single = True
                elif char == '"':
                    in_double = True
                elif char == ";":
                    statement = "".join(buffer).strip()
                    if statement:
                        yield statement
                    buffer.clear()
                index += 1

            if pending_quote:
                next_char = handle.read(1)
                if next_char == "'":
                    buffer.append(next_char)
                else:
                    in_single = False
                    if next_char:
                        buffer.append(next_char)
                        if next_char == ";":
                            statement = "".join(buffer).strip()
                            if statement:
                                yield statement
                            buffer.clear()
                pending_quote = False

    remainder = "".join(buffer).strip()
    if remainder:
        yield remainder


def parse_data_insert(statement: str) -> dict[str, str] | None:
    """Parse one public.data INSERT statement; return None for other SQL."""
    match = DATA_INSERT_RE.match(statement)
    if not match:
        return None
    values = [value.replace("''", "'") for value in match.groups()]
    return dict(zip(("id", "task_id", "transmission_id", "type", "data"), values))
