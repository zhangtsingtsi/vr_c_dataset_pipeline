#!/usr/bin/env python3
"""Safely split a PostgreSQL SQL dump only at statement boundaries.

The implementation is byte-oriented: SQL bytes are never decoded and re-encoded.
Only short previews used by ``--inspect-only`` are decoded for display.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
from typing import BinaryIO, Dict, Iterable, List, Optional, Tuple


MIB = 1024 * 1024
GIB = 1024 * MIB
DEFAULT_INPUT = "ac12ca9e80fa482d899e6117712471a6_all.sql"


class PostgreSQLStatementScanner:
    """Incremental, byte-level PostgreSQL statement boundary scanner."""

    NORMAL = "normal"
    NORMAL_DASH = "normal_dash"
    NORMAL_SLASH = "normal_slash"
    SINGLE = "single"
    SINGLE_QUOTE = "single_quote"
    SINGLE_ESCAPE = "single_escape"
    DOUBLE = "double"
    DOUBLE_QUOTE = "double_quote"
    LINE_COMMENT = "line_comment"
    BLOCK_COMMENT = "block_comment"
    DOLLAR_CANDIDATE = "dollar_candidate"
    DOLLAR = "dollar"

    def __init__(self) -> None:
        self.state = self.NORMAL
        self.line = 1
        self.region_start_line = 1
        self.region_has_sql = False
        self.block_depth = 0
        self.block_previous: Optional[int] = None
        self.dollar_candidate = bytearray()
        self.dollar_delimiter = b""
        self.dollar_match = 0
        self.dollar_prefix: List[int] = []
        self.single_backslash_escapes = False
        self.normal_history = bytearray()

    def _remember_normal(self, byte: int) -> None:
        self.normal_history.append(byte)
        if len(self.normal_history) > 3:
            del self.normal_history[:-3]

    def _is_escape_string_prefix(self) -> bool:
        if not self.normal_history or self.normal_history[-1] not in (ord("e"), ord("E")):
            return False
        return len(self.normal_history) == 1 or not (
            chr(self.normal_history[-2]).isalnum() or self.normal_history[-2] in (ord("_"), ord("$"))
        )

    @staticmethod
    def _prefix_table(pattern: bytes) -> List[int]:
        table = [0] * len(pattern)
        length = 0
        for i in range(1, len(pattern)):
            while length and pattern[i] != pattern[length]:
                length = table[length - 1]
            if pattern[i] == pattern[length]:
                length += 1
                table[i] = length
        return table

    def _process_normal_byte(self, byte: int) -> bool:
        """Process a byte in normal SQL state. Return True at a semicolon."""
        if byte == ord("-"):
            self.state = self.NORMAL_DASH
        elif byte == ord("/"):
            self.state = self.NORMAL_SLASH
        elif byte == ord("'"):
            self.single_backslash_escapes = self._is_escape_string_prefix()
            self.region_has_sql = True
            self.state = self.SINGLE
        elif byte == ord('"'):
            self.region_has_sql = True
            self.state = self.DOUBLE
        elif byte == ord("$"):
            self.state = self.DOLLAR_CANDIDATE
            self.dollar_candidate = bytearray(b"$")
        elif byte == ord(";"):
            self.region_has_sql = True
            self.normal_history.clear()
            return True
        else:
            if byte not in b" \t\r\n\v\f":
                self.region_has_sql = True
            self._remember_normal(byte)
        return False

    def feed(self, data: bytes) -> List[Tuple[int, int, int]]:
        """Return ``(end_offset_in_chunk, end_line, start_line)`` boundaries."""
        boundaries: List[Tuple[int, int, int]] = []
        for index, byte in enumerate(data):
            boundary = False
            reprocess = True
            while reprocess:
                reprocess = False
                if self.state == self.NORMAL:
                    boundary = self._process_normal_byte(byte)
                elif self.state == self.NORMAL_DASH:
                    if byte == ord("-"):
                        self.state = self.LINE_COMMENT
                        self.normal_history.clear()
                    else:
                        self.region_has_sql = True
                        self._remember_normal(ord("-"))
                        self.state = self.NORMAL
                        reprocess = True
                elif self.state == self.NORMAL_SLASH:
                    if byte == ord("*"):
                        self.state = self.BLOCK_COMMENT
                        self.block_depth = 1
                        self.block_previous = None
                        self.normal_history.clear()
                    else:
                        self.region_has_sql = True
                        self._remember_normal(ord("/"))
                        self.state = self.NORMAL
                        reprocess = True
                elif self.state == self.SINGLE:
                    if byte == ord("'"):
                        self.state = self.SINGLE_QUOTE
                    elif byte == ord("\\") and self.single_backslash_escapes:
                        self.state = self.SINGLE_ESCAPE
                elif self.state == self.SINGLE_ESCAPE:
                    self.state = self.SINGLE
                elif self.state == self.SINGLE_QUOTE:
                    if byte == ord("'"):
                        self.state = self.SINGLE
                    else:
                        self.state = self.NORMAL
                        reprocess = True
                elif self.state == self.DOUBLE:
                    if byte == ord('"'):
                        self.state = self.DOUBLE_QUOTE
                elif self.state == self.DOUBLE_QUOTE:
                    if byte == ord('"'):
                        self.state = self.DOUBLE
                    else:
                        self.state = self.NORMAL
                        reprocess = True
                elif self.state == self.LINE_COMMENT:
                    if byte in (10, 13):
                        self.state = self.NORMAL
                        self.normal_history.clear()
                elif self.state == self.BLOCK_COMMENT:
                    previous = self.block_previous
                    if previous == ord("/") and byte == ord("*"):
                        self.block_depth += 1
                        self.block_previous = None
                    elif previous == ord("*") and byte == ord("/"):
                        self.block_depth -= 1
                        self.block_previous = None
                        if self.block_depth == 0:
                            self.state = self.NORMAL
                            self.normal_history.clear()
                    else:
                        self.block_previous = byte if byte in (ord("/"), ord("*")) else None
                elif self.state == self.DOLLAR_CANDIDATE:
                    if byte == ord("$"):
                        self.dollar_candidate.append(byte)
                        self.dollar_delimiter = bytes(self.dollar_candidate)
                        self.dollar_prefix = self._prefix_table(self.dollar_delimiter)
                        self.dollar_match = 0
                        self.region_has_sql = True
                        self.state = self.DOLLAR
                    elif ((65 <= byte <= 90) or (97 <= byte <= 122) or byte == 95 or
                          (len(self.dollar_candidate) > 1 and 48 <= byte <= 57)):
                        self.dollar_candidate.append(byte)
                    else:
                        self.region_has_sql = True
                        for remembered in self.dollar_candidate:
                            self._remember_normal(remembered)
                        self.dollar_candidate.clear()
                        self.state = self.NORMAL
                        reprocess = True
                elif self.state == self.DOLLAR:
                    delimiter = self.dollar_delimiter
                    while self.dollar_match and byte != delimiter[self.dollar_match]:
                        self.dollar_match = self.dollar_prefix[self.dollar_match - 1]
                    if byte == delimiter[self.dollar_match]:
                        self.dollar_match += 1
                        if self.dollar_match == len(delimiter):
                            self.state = self.NORMAL
                            self.dollar_match = 0
                            self.normal_history.clear()

            if byte == 10:
                self.line += 1
            if boundary:
                boundaries.append((index + 1, self.line, self.region_start_line))
                self.region_start_line = self.line
                self.region_has_sql = False
                self.normal_history.clear()
        return boundaries

    def finish(self) -> Dict[str, object]:
        if self.state == self.NORMAL_DASH:
            self.region_has_sql = True
            self.state = self.NORMAL
        elif self.state == self.NORMAL_SLASH:
            self.region_has_sql = True
            self.state = self.NORMAL
        elif self.state == self.DOLLAR_CANDIDATE:
            self.region_has_sql = True
            self.state = self.NORMAL
        elif self.state in (self.SINGLE_QUOTE, self.DOUBLE_QUOTE):
            self.state = self.NORMAL

        unclosed = None
        if self.state in (self.SINGLE, self.SINGLE_ESCAPE):
            unclosed = "single-quoted string"
        elif self.state == self.DOUBLE:
            unclosed = "double-quoted identifier"
        elif self.state == self.DOLLAR:
            unclosed = "dollar-quoted string"
        elif self.state == self.BLOCK_COMMENT:
            unclosed = "multi-line comment"
        return {
            "trailing_incomplete": bool(self.region_has_sql or unclosed),
            "unclosed_construct": unclosed,
            "start_line": self.region_start_line,
        }


class StatementSpool:
    def __init__(self, max_memory: int = 8 * MIB) -> None:
        self.max_memory = max_memory
        self.file: BinaryIO = tempfile.SpooledTemporaryFile(max_size=max_memory, mode="w+b")
        self.size = 0

    def write(self, data: bytes) -> None:
        self.file.write(data)
        self.size += len(data)

    def rewind(self) -> None:
        self.file.seek(0)

    def reset(self) -> None:
        self.file.close()
        self.file = tempfile.SpooledTemporaryFile(max_size=self.max_memory, mode="w+b")
        self.size = 0

    def close(self) -> None:
        self.file.close()

    def preview(self, limit: int) -> bytes:
        position = self.file.tell()
        self.file.seek(0)
        data = self.file.read(limit)
        self.file.seek(position)
        return data


class PartWriter:
    def __init__(self, output_dir: Path, prefix: str, max_size: int, copy_buffer: int) -> None:
        self.output_dir = output_dir
        self.prefix = prefix
        self.max_size = max_size
        self.copy_buffer = copy_buffer
        self.parts: List[Dict[str, object]] = []
        self.current_file: Optional[BinaryIO] = None
        self.current_temp: Optional[Path] = None
        self.current_final: Optional[Path] = None
        self.current_meta: Optional[Dict[str, object]] = None

    def _open(self, start_byte: int, start_line: int) -> None:
        index = len(self.parts) + 1
        filename = f"{self.prefix}_part_{index:04d}.sql"
        self.current_final = self.output_dir / filename
        self.current_temp = self.output_dir / f"{filename}.part"
        self.current_file = open(self.current_temp, "xb")
        self.current_meta = {
            "index": index,
            "filename": filename,
            "size_bytes": 0,
            "start_input_byte": start_byte,
            "end_input_byte": start_byte,
            "start_line": start_line,
            "end_line": start_line,
            "statement_count": 0,
            "oversized_statement": False,
            "sha256": None,
        }

    @property
    def current_size(self) -> int:
        return int(self.current_meta["size_bytes"]) if self.current_meta else 0

    @property
    def current_name(self) -> str:
        return str(self.current_meta["filename"]) if self.current_meta else "(not created)"

    def _copy_spool(self, spool: StatementSpool) -> None:
        assert self.current_file is not None and self.current_meta is not None
        spool.rewind()
        while True:
            chunk = spool.file.read(self.copy_buffer)
            if not chunk:
                break
            self.current_file.write(chunk)
        self.current_meta["size_bytes"] = self.current_size + spool.size

    def append_statement(
        self, spool: StatementSpool, start_byte: int, end_byte: int,
        start_line: int, end_line: int,
    ) -> bool:
        oversized = spool.size > self.max_size
        if self.current_file is not None and self.current_size + spool.size > self.max_size:
            self.finalize_current()
        if self.current_file is None:
            self._open(start_byte, start_line)
        self._copy_spool(spool)
        assert self.current_meta is not None
        self.current_meta["end_input_byte"] = end_byte
        self.current_meta["end_line"] = end_line
        self.current_meta["statement_count"] = int(self.current_meta["statement_count"]) + 1
        if oversized:
            self.current_meta["oversized_statement"] = True
        return oversized

    def append_remainder(
        self, spool: StatementSpool, start_byte: int, end_byte: int,
        start_line: int, end_line: int,
    ) -> None:
        if not spool.size:
            return
        if self.current_file is None:
            self._open(start_byte, start_line)
        self._copy_spool(spool)
        assert self.current_meta is not None
        self.current_meta["end_input_byte"] = end_byte
        self.current_meta["end_line"] = end_line

    def finalize_current(self) -> None:
        if self.current_file is None:
            return
        assert self.current_temp is not None and self.current_final is not None
        assert self.current_meta is not None
        self.current_file.flush()
        os.fsync(self.current_file.fileno())
        self.current_file.close()
        os.replace(self.current_temp, self.current_final)
        self.parts.append(self.current_meta)
        self.current_file = None
        self.current_temp = None
        self.current_final = None
        self.current_meta = None

    def abort(self) -> None:
        if self.current_file is not None:
            try:
                self.current_file.close()
            except OSError:
                pass
        if self.current_temp is not None:
            try:
                self.current_temp.unlink()
            except FileNotFoundError:
                pass
        self.current_file = None


def format_bytes(size: float) -> str:
    units = ("bytes", "KiB", "MiB", "GiB", "TiB")
    value = float(size)
    for unit in units:
        if abs(value) < 1024.0 or unit == units[-1]:
            return f"{value:.2f} {unit}" if unit != "bytes" else f"{int(value)} bytes"
        value /= 1024.0
    return f"{size} bytes"


def format_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input_file", nargs="?", default=DEFAULT_INPUT)
    parser.add_argument("--output-dir")
    parser.add_argument("--max-size-mib", type=float, default=80.0)
    parser.add_argument("--prefix")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--progress-mib", type=float, default=256.0)
    parser.add_argument("--buffer-size-mib", type=float, default=4.0)
    parser.add_argument("--force-low-space", action="store_true")
    parser.add_argument("--inspect-only", action="store_true")
    args = parser.parse_args(argv)
    for name in ("max_size_mib", "progress_mib", "buffer_size_mib"):
        if getattr(args, name) <= 0:
            parser.error(f"--{name.replace('_', '-')} must be greater than zero")
    return args


def _default_prefix(input_path: Path) -> str:
    return input_path.name[:-4] if input_path.name.lower().endswith(".sql") else input_path.stem


def validate_input(input_path: Path) -> None:
    if not input_path.exists():
        raise ValueError(f"Input file does not exist: {input_path}")
    if not input_path.is_file():
        raise ValueError(f"Input is not a regular file: {input_path}")
    if not os.access(input_path, os.R_OK):
        raise ValueError(f"Input file is not readable: {input_path}")


def prepare_output_dir(output_dir: Path, input_path: Path, prefix: str, overwrite: bool) -> None:
    if output_dir.resolve() == input_path.resolve():
        raise ValueError("Input and output paths must not be the same")
    if output_dir.exists() and not output_dir.is_dir():
        raise ValueError(f"Output path exists but is not a directory: {output_dir}")
    if output_dir.exists() and not overwrite:
        raise ValueError(f"Output directory already exists; use --overwrite: {output_dir}")
    output_dir.mkdir(parents=True, exist_ok=True)
    if overwrite:
        patterns = (f"{prefix}_part_*.sql", f"{prefix}_part_*.sql.part")
        for pattern in patterns:
            for path in output_dir.glob(pattern):
                if path.is_file():
                    path.unlink()
        for name in ("manifest.json", "manifest.json.part", "import_order.txt", "import_order.txt.part"):
            path = output_dir / name
            if path.exists() and path.is_file():
                path.unlink()
    try:
        probe = tempfile.NamedTemporaryFile(dir=output_dir, prefix=".write_test_", delete=True)
        probe.close()
    except OSError as exc:
        raise ValueError(f"Output directory is not writable: {output_dir}: {exc}") from exc


def check_free_space(output_dir: Path, input_size: int, force: bool) -> None:
    free = shutil.disk_usage(output_dir).free
    recommended = input_size + GIB
    if free < recommended:
        message = (f"Insufficient free space: {format_bytes(free)} available; "
                   f"at least {format_bytes(recommended)} recommended")
        if not force:
            raise ValueError(message + "; use --force-low-space to continue")
        print("WARNING: " + message, file=sys.stderr)


def _progress(
    input_path: Path, total: int, processed: int, line: int, statements: int,
    writer: Optional[PartWriter], started: float,
) -> None:
    elapsed = max(time.monotonic() - started, 1e-9)
    speed = processed / elapsed
    percent = (processed / total * 100.0) if total else 100.0
    eta = (total - processed) / speed if speed else 0
    parts = len(writer.parts) + (1 if writer and writer.current_file else 0) if writer else 0
    print(
        f"\nInput: {input_path}\n"
        f"Processed: {format_bytes(processed)} / {format_bytes(total)}\n"
        f"Progress: {percent:.2f}%\n"
        f"Line: {line:,}\nStatements: {statements:,}\nParts: {parts:,}\n"
        f"Current part: {writer.current_name if writer else '(inspect only)'}\n"
        f"Current part size: {format_bytes(writer.current_size if writer else 0)}\n"
        f"Speed: {format_bytes(speed)}/s\nElapsed: {format_duration(elapsed)}\nETA: {format_duration(eta)}",
        file=sys.stderr,
    )


def _stream_statements(
    input_path: Path, buffer_size: int, progress_bytes: int,
    on_statement, writer: Optional[PartWriter] = None,
) -> Tuple[int, int, StatementSpool, PostgreSQLStatementScanner]:
    scanner = PostgreSQLStatementScanner()
    spool = StatementSpool()
    processed = 0
    statement_start_byte = 0
    statement_count = 0
    next_progress = progress_bytes
    started = time.monotonic()
    try:
        with open(input_path, "rb", buffering=buffer_size) as source:
            while True:
                chunk = source.read(buffer_size)
                if not chunk:
                    break
                cursor = 0
                boundaries = scanner.feed(chunk)
                for end, end_line, start_line in boundaries:
                    spool.write(chunk[cursor:end])
                    absolute_end = processed + end
                    statement_count += 1
                    on_statement(spool, statement_start_byte, absolute_end, start_line, end_line)
                    spool.reset()
                    statement_start_byte = absolute_end
                    cursor = end
                spool.write(chunk[cursor:])
                processed += len(chunk)
                if processed >= next_progress:
                    _progress(input_path, input_path.stat().st_size, processed, scanner.line,
                              statement_count, writer, started)
                    while next_progress <= processed:
                        next_progress += progress_bytes
        _progress(input_path, input_path.stat().st_size, processed, scanner.line,
                  statement_count, writer, started)
        return processed, statement_count, spool, scanner
    except KeyboardInterrupt:
        completed_parts = len(writer.parts) if writer else 0
        print(
            "\nInterrupt snapshot:\n"
            f"Processed bytes: {processed:,}\n"
            f"Line: {scanner.line:,}\n"
            f"Statements: {statement_count:,}\n"
            f"Completed parts: {completed_parts:,}",
            file=sys.stderr,
        )
        spool.close()
        raise
    except BaseException:
        spool.close()
        raise


def _statement_facts(sample: bytes) -> Tuple[str, Optional[bool], Optional[str]]:
    stripped = re.sub(br"\A(?:\s|--[^\r\n]*(?:\r?\n|\Z)|/\*.*?\*/)*", b"", sample, flags=re.S)
    match = re.match(br"([A-Za-z]+)", stripped)
    statement_type = match.group(1).decode("ascii", "replace").upper() if match else "UNKNOWN"
    is_target = None
    observed_type = None
    if statement_type == "INSERT":
        target = re.search(br"insert\s+into\s+\"public\"\.\"data\"", stripped, flags=re.I)
        is_target = bool(target)
        value = re.search(
            br"values\s*\(\s*'(?:[^']|'')*'\s*,\s*'(?:[^']|'')*'\s*,\s*"
            br"'(?:[^']|'')*'\s*,\s*'((?:[^']|'')*)'",
            stripped, flags=re.I | re.S,
        )
        if value:
            observed_type = value.group(1).replace(b"''", b"'").decode("utf-8", "replace")
    return statement_type, is_target, observed_type


def inspect_sql_file(input_path: Path, buffer_size: int, progress_bytes: int) -> Dict[str, object]:
    previews: List[Tuple[int, bytes, int, str]] = []
    type_counts: Dict[str, int] = {}
    observed_values = set()
    insert_count = 0
    all_target = True
    total_statement_bytes = 0
    maximum = 0

    def observe(spool: StatementSpool, _start: int, _end: int, _sl: int, _el: int) -> None:
        nonlocal insert_count, all_target, total_statement_bytes, maximum
        sample = spool.preview(64 * 1024)
        statement_type, is_target, observed_type = _statement_facts(sample)
        type_counts[statement_type] = type_counts.get(statement_type, 0) + 1
        if statement_type == "INSERT":
            insert_count += 1
            all_target = all_target and bool(is_target)
        if observed_type is not None:
            observed_values.add(observed_type)
        total_statement_bytes += spool.size
        maximum = max(maximum, spool.size)
        if len(previews) < 5:
            previews.append((len(previews) + 1, sample[:200], spool.size, statement_type))

    processed, count, spool, scanner = _stream_statements(
        input_path, buffer_size, progress_bytes, observe, None
    )
    finish = scanner.finish()
    try:
        print(f"\nTotal file size: {processed:,} bytes ({format_bytes(processed)})")
        print("Statement previews (maximum 200 bytes each):")
        for index, preview, size, statement_type in previews:
            display = preview.decode("utf-8", "backslashreplace")
            suffix = "... [truncated]" if size > 200 else ""
            print(f"[{index}] {statement_type}, {size:,} bytes: {display}{suffix}")
        print(f"Statement types: {json.dumps(type_counts, ensure_ascii=False, sort_keys=True)}")
        print(f"INSERT statements: {insert_count:,}")
        print(f'All INSERT targets are "public"."data": {all_target if insert_count else "N/A"}')
        print(f"Observed type values: {', '.join(sorted(observed_values)) or '(none)'}")
        print(f"Maximum statement size: {maximum:,} bytes")
        print(f"Average statement size: {(total_statement_bytes / count if count else 0):.2f} bytes")
        print(f"Unclosed construct: {finish['unclosed_construct'] or 'none'}")
        print(f"Trailing incomplete statement: {finish['trailing_incomplete']}")
        return {"size": processed, "statement_count": count, "insert_count": insert_count,
                "trailing_incomplete": finish["trailing_incomplete"],
                "unclosed_construct": finish["unclosed_construct"]}
    finally:
        spool.close()


def write_import_order(output_dir: Path, parts: Iterable[Dict[str, object]]) -> None:
    temporary = output_dir / "import_order.txt.part"
    final = output_dir / "import_order.txt"
    with open(temporary, "w", encoding="utf-8", newline="\n") as handle:
        for part in parts:
            handle.write(str(part["filename"]) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, final)


def write_manifest(output_dir: Path, manifest: Dict[str, object]) -> None:
    temporary = output_dir / "manifest.json.part"
    final = output_dir / "manifest.json"
    with open(temporary, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(manifest, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, final)


def calculate_sha256(path: Path, buffer_size: int) -> str:
    digest = hashlib.sha256()
    with open(path, "rb", buffering=buffer_size) as handle:
        while True:
            chunk = handle.read(buffer_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _part_ends_at_boundary(path: Path, buffer_size: int) -> bool:
    scanner = PostgreSQLStatementScanner()
    position = 0
    last_boundary = -1
    with open(path, "rb", buffering=buffer_size) as handle:
        while True:
            chunk = handle.read(buffer_size)
            if not chunk:
                break
            for end, _line, _start_line in scanner.feed(chunk):
                last_boundary = position + end
            position += len(chunk)
    return last_boundary == position


def verify_parts(
    input_path: Path, output_dir: Path, parts: List[Dict[str, object]], buffer_size: int,
) -> Dict[str, object]:
    errors: List[str] = []
    input_size = input_path.stat().st_size
    logical_size = 0
    combined = hashlib.sha256()
    for index, part in enumerate(parts):
        path = output_dir / str(part["filename"])
        size = path.stat().st_size
        logical_size += size
        if size == 0:
            errors.append(f"Empty part: {path.name}")
        digest = hashlib.sha256()
        with open(path, "rb", buffering=buffer_size) as handle:
            while True:
                chunk = handle.read(buffer_size)
                if not chunk:
                    break
                digest.update(chunk)
                combined.update(chunk)
        part["sha256"] = digest.hexdigest()
        if index < len(parts) - 1 and not _part_ends_at_boundary(path, buffer_size):
            errors.append(f"Non-final part does not end at a SQL boundary: {path.name}")
    leftovers = sorted(output_dir.glob("*.part"))
    if leftovers:
        errors.append("Temporary .part files remain: " + ", ".join(path.name for path in leftovers))
    input_hash = calculate_sha256(input_path, buffer_size)
    combined_hash = combined.hexdigest()
    if logical_size != input_size:
        errors.append(f"Size mismatch: input={input_size}, parts={logical_size}")
    if input_hash != combined_hash:
        errors.append(f"SHA-256 mismatch: input={input_hash}, parts={combined_hash}")
    result = {
        "passed": not errors,
        "errors": errors,
        "input_size": input_size,
        "parts_size": logical_size,
        "input_sha256": input_hash,
        "combined_sha256": combined_hash,
    }
    print("\nVerification passed" if not errors else "\nVerification failed")
    print(f"Input size: {input_size:,} bytes")
    print(f"Parts logical size: {logical_size:,} bytes")
    print(f"Input SHA-256:\n{input_hash}")
    print(f"Combined parts SHA-256:\n{combined_hash}")
    for error in errors:
        print("ERROR: " + error, file=sys.stderr)
    return result


def split_sql_file(
    input_path: Path, output_dir: Path, prefix: str, max_size: int,
    buffer_size: int, progress_bytes: int, verify: bool,
) -> Tuple[Dict[str, object], int]:
    writer = PartWriter(output_dir, prefix, max_size, buffer_size)
    warnings: List[str] = []

    def emit(spool: StatementSpool, start: int, end: int, start_line: int, end_line: int) -> None:
        if writer.append_statement(spool, start, end, start_line, end_line):
            warning = (f"Statement at byte {start:,} is {spool.size:,} bytes and exceeds "
                       f"the {max_size:,}-byte part limit; kept intact in its own part")
            warnings.append(warning)
            print("WARNING: " + warning, file=sys.stderr)

    spool: Optional[StatementSpool] = None
    try:
        processed, statement_count, spool, scanner = _stream_statements(
            input_path, buffer_size, progress_bytes, emit, writer
        )
        finish = scanner.finish()
        trailing_start = processed - spool.size
        writer.append_remainder(spool, trailing_start, processed,
                                int(finish["start_line"]), scanner.line)
        writer.finalize_current()
        spool.close()
        spool = None
    except BaseException:
        writer.abort()
        if spool is not None:
            spool.close()
        raise

    trailing_incomplete = bool(finish["trailing_incomplete"])
    if trailing_incomplete:
        warning = (f"Trailing incomplete SQL content starts at byte {trailing_start:,}, "
                   f"line {finish['start_line']}; bytes were preserved without repair")
        warnings.append(warning)
        print("WARNING: " + warning, file=sys.stderr)
    if finish["unclosed_construct"]:
        warning = f"Unclosed {finish['unclosed_construct']} at end of input"
        warnings.append(warning)
        print("WARNING: " + warning, file=sys.stderr)

    manifest: Dict[str, object] = {
        "source_file": str(input_path.resolve()),
        "source_size_bytes": input_path.stat().st_size,
        "source_sha256": None,
        "max_size_mib": max_size / MIB,
        "created_at": dt.datetime.now(dt.timezone.utc).astimezone().isoformat(),
        "statement_count": statement_count,
        "part_count": len(writer.parts),
        "trailing_incomplete_statement": trailing_incomplete,
        "trailing_incomplete_start_line": int(finish["start_line"]) if trailing_incomplete else None,
        "trailing_incomplete_start_byte": trailing_start if trailing_incomplete else None,
        "unclosed_construct": finish["unclosed_construct"],
        "warnings": warnings,
        "parts": writer.parts,
    }
    write_import_order(output_dir, writer.parts)
    verification = None
    if verify:
        verification = verify_parts(input_path, output_dir, writer.parts, buffer_size)
        manifest["source_sha256"] = verification["input_sha256"]
        manifest["combined_parts_sha256"] = verification["combined_sha256"]
        manifest["verification_passed"] = verification["passed"]
        manifest["verification_errors"] = verification["errors"]
    write_manifest(output_dir, manifest)
    print(f"Statements: {statement_count:,}\nParts: {len(writer.parts):,}")
    if verification is not None and not verification["passed"]:
        return manifest, 1
    return manifest, 2 if trailing_incomplete else 0


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    input_path = Path(args.input_file).expanduser()
    try:
        validate_input(input_path)
        buffer_size = max(1, int(args.buffer_size_mib * MIB))
        progress_bytes = max(1, int(args.progress_mib * MIB))
        if args.inspect_only:
            result = inspect_sql_file(input_path, buffer_size, progress_bytes)
            return 2 if result["trailing_incomplete"] else 0

        prefix = args.prefix or _default_prefix(input_path)
        if not prefix or Path(prefix).name != prefix:
            raise ValueError("--prefix must be a non-empty filename prefix, not a path")
        output_dir = (Path(args.output_dir).expanduser() if args.output_dir else
                      input_path.with_name(f"{_default_prefix(input_path)}_parts"))
        if output_dir.resolve() == input_path.parent.resolve() and output_dir.name == input_path.name:
            raise ValueError("Input and output paths must not be the same")
        if output_dir.exists():
            if not output_dir.is_dir():
                raise ValueError(f"Output path exists but is not a directory: {output_dir}")
            if not args.overwrite:
                raise ValueError(f"Output directory already exists; use --overwrite: {output_dir}")
            space_location = output_dir
        else:
            space_location = output_dir.parent
            while not space_location.exists() and space_location != space_location.parent:
                space_location = space_location.parent
        check_free_space(space_location, input_path.stat().st_size, args.force_low_space)
        prepare_output_dir(output_dir, input_path, prefix, args.overwrite)
        _, status = split_sql_file(
            input_path, output_dir, prefix, max(1, int(args.max_size_mib * MIB)),
            buffer_size, progress_bytes, args.verify,
        )
        return status
    except KeyboardInterrupt:
        print("\nInterrupted by user; active .sql.part and statement spool were cleaned.", file=sys.stderr)
        return 130
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
