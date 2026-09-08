"""Streaming PostgreSQL INSERT parser that handles quotes, escapes and large payloads."""
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Optional, Union

INSERT_RE = re.compile(
    r'^\s*insert\s+into\s+"public"\."data"\s*\([^)]*\)\s*values\s*', re.I | re.S
)


@dataclass
class DataRecord:
    record_id: str
    task_id: str
    transmission_id: str
    record_type: str
    data: Optional[str]


def iter_sql_statements(path: Union[str, Path], chunk_size: int = 1024 * 1024, on_progress=None):
    """Yield semicolon-terminated statements without splitting inside SQL strings."""
    buf, quoted, pos = [], False, 0
    with open(path, "r", encoding="utf-8", errors="strict", newline="") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            i = 0
            while i < len(chunk):
                ch = chunk[i]
                buf.append(ch)
                if ch == "'":
                    # PostgreSQL represents a quote inside a literal as ''.
                    if quoted and i + 1 < len(chunk) and chunk[i + 1] == "'":
                        buf.append("'")
                        i += 1
                    else:
                        quoted = not quoted
                if ch == ";" and not quoted:
                    yield "".join(buf)
                    buf.clear()
                i += 1
            if on_progress is not None:
                on_progress(len(chunk.encode("utf-8")))
    if any(c.strip() for c in buf):
        raise ValueError(f"unterminated SQL statement at byte/character offset near {pos}")


def _parse_values(text: str):
    m = INSERT_RE.match(text)
    if not m:
        raise ValueError("not a public.data INSERT")
    s, i, values = text[m.end():].lstrip(), 0, []
    if not s.startswith("("):
        raise ValueError("VALUES tuple does not begin with '('")
    i = 1
    while len(values) < 5:
        while i < len(s) and s[i].isspace(): i += 1
        if i >= len(s): raise ValueError("truncated VALUES tuple")
        if s[i:i+4].upper() == "NULL":
            value, i = None, i + 4
        elif s[i] == "'":
            i += 1
            out = []
            while i < len(s):
                if s[i] == "'":
                    if i + 1 < len(s) and s[i+1] == "'":
                        out.append("'"); i += 2; continue
                    i += 1; break
                if s[i] == "\\" and i + 1 < len(s):
                    # Accept legacy backslash escaping without interpreting JSON escapes.
                    if s[i+1] == "'": out.append("'"); i += 2; continue
                out.append(s[i]); i += 1
            else: raise ValueError("unterminated SQL string")
            value = "".join(out)
        else:
            start = i
            while i < len(s) and s[i] not in ",)": i += 1
            value = s[start:i].strip()
        values.append(value)
        while i < len(s) and s[i].isspace(): i += 1
        if len(values) < 5:
            if i >= len(s) or s[i] != ",": raise ValueError("missing VALUES separator")
            i += 1
    return values


def parse_data_insert(statement: str) -> DataRecord:
    v = _parse_values(statement)
    return DataRecord(*v)


def iter_data_records(path: Union[str, Path], on_progress=None):
    for statement in iter_sql_statements(path, on_progress=on_progress):
        if INSERT_RE.match(statement):
            yield parse_data_insert(statement)
