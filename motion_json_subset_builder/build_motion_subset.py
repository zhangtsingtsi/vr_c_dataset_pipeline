#!/usr/bin/env python3
"""Generate a task-oriented JSON motion subset from selected SQL parts."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from collections import Counter, OrderedDict, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TextIO

from metadata_builder import build_metadata
from sql_insert_reader import iter_sql_statements, parse_data_insert


FORMAT_ID = "vr_c_task_motion_json_v2"
DEFAULT_ROOT = Path(__file__).resolve().parents[2]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


class TaskJSONWriter:
    """Append compact records to task JSON files while limiting open handles."""

    def __init__(self, motion_dir: Path, max_open: int = 64) -> None:
        self.motion_dir = motion_dir
        self.max_open = max_open
        self.handles: OrderedDict[str, TextIO] = OrderedDict()
        self.started: set[str] = set()
        self.counts: Counter[str] = Counter()

    def _open(self, task_id: str) -> TextIO:
        if task_id in self.handles:
            return self.handles.pop(task_id)
        if len(self.handles) >= self.max_open:
            _, oldest = self.handles.popitem(last=False)
            oldest.close()
        path = self.motion_dir / f"task_{task_id}.json.part"
        if task_id not in self.started:
            handle = path.open("w", encoding="utf-8")
            handle.write('{"task_id":' + json.dumps(task_id) + ',"records":[')
            self.started.add(task_id)
        else:
            handle = path.open("a", encoding="utf-8")
        return handle

    def append(self, task_id: str, record: dict[str, Any]) -> None:
        handle = self._open(task_id)
        if self.counts[task_id]:
            handle.write(",")
        handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
        self.counts[task_id] += 1
        self.handles[task_id] = handle

    def finish(self) -> None:
        for handle in self.handles.values():
            handle.close()
        self.handles.clear()
        for task_id in self.started:
            partial = self.motion_dir / f"task_{task_id}.json.part"
            with partial.open("a", encoding="utf-8") as handle:
                handle.write("]}\n")
            partial.replace(self.motion_dir / f"task_{task_id}.json")


def prepare_output(output: Path, overwrite: bool) -> None:
    if output.exists():
        marker = output / "manifest.json"
        if not overwrite:
            raise FileExistsError(f"output already exists: {output}; use --overwrite for a generated dataset")
        if not marker.exists() or json.loads(marker.read_text(encoding="utf-8")).get("format_id") != FORMAT_ID:
            raise ValueError(f"refusing to overwrite unrecognized directory: {output}")
        shutil.rmtree(output)
    (output / "motion").mkdir(parents=True)
    (output / "metadata").mkdir()


def read_selected_parts(list_path: Path, sql_dir: Path) -> list[Path]:
    names = [line.strip() for line in list_path.read_text(encoding="utf-8").splitlines() if line.strip() and not line.startswith("#")]
    paths = [sql_dir / name for name in names]
    missing = [str(path) for path in paths if not path.is_file()]
    if missing:
        raise FileNotFoundError(f"missing SQL parts: {missing}")
    return paths


def build_readme(manifest: dict[str, Any]) -> str:
    counts = manifest["record_counts"]
    return f"""# motion_dataset_10_parts

这是从连续 SQL 分片 `part_0001` 至 `part_0010` 原样转换得到的任务级运动数据小集。

## 数据范围

- SQL 输入记录：{counts['input_total']:,}
- 保留的 `behavior` 运动记录：{counts['kept_behavior']:,}
- 任务数：{manifest['metadata']['tasks']}
- 用户数：{manifest['metadata']['users']}
- 模块数：{manifest['metadata']['modules']}
- 忽略类型：`environment`、`mission`、`[DONE]`

## 目录

- `motion/task_<task_id>.json`：每个任务一个文件，保存该任务在所选分片中的全部 `behavior` 记录。
- `metadata/tasks.json`：任务信息及其用户、模块和运动文件引用。
- `metadata/users.json`：去除直接身份字段后的用户信息。
- `metadata/modules.json`：模块描述、分类、交互方式等信息。
- `metadata/dictionaries.json`：分类、玩法、交互方式、系列字典。
- `manifest.json`：输入、计数、文件大小与 SHA-256 清单。

## 运动记录格式

每条记录保留 SQL 中的 `id`、`task_id`、`transmission_id`、`type`，并把原始 `data` JSON 字符串解析为 `data_json`。由于二者表达同一内容，成功解析后不再重复保存 `data` 字符串；同时保留 `data_raw_sha256` 以便与源 SQL 核对。若极少数 payload 无法解析，才使用 `data_raw` 兜底，避免数据静默丢失。

本数据集没有做特征提取、平滑、插值、重采样或坐标变换。

## 边界说明

SQL 分片边界不是任务边界。某个任务可能在 `part_0001` 之前已经开始，或在 `part_0010` 之后仍有记录。因此这是“前 10 个 SQL 分片所覆盖的运动记录子集”，不能默认每个任务都是完整全过程。

用户 ID 是内部数据库 ID，虽然直接身份字段已删除，但本数据集不应被视为完全匿名的公开数据。
"""


def make_manifest(output: Path, parts: list[Path], type_counts: Counter[str], writer: TaskJSONWriter,
                  sources_by_task: dict[str, set[str]], transmissions: dict[str, list[int]], fallback_count: int,
                  metadata_counts: dict[str, int]) -> dict[str, Any]:
    motion_files = []
    for task_id in sorted(writer.counts, key=int):
        path = output / "motion" / f"task_{task_id}.json"
        values = transmissions[task_id]
        motion_files.append({
            "task_id": task_id, "path": f"motion/{path.name}", "record_count": writer.counts[task_id],
            "source_sql_files": sorted(sources_by_task[task_id]),
            "min_transmission_id": min(values) if values else None, "max_transmission_id": max(values) if values else None,
            "size_bytes": path.stat().st_size, "sha256": sha256_file(path),
        })
    public_files = []
    for path in sorted(output.rglob("*")):
        if not path.is_file() or path.name == "manifest.json" or "motion" in path.relative_to(output).parts or any(part.startswith(".") for part in path.relative_to(output).parts):
            continue
        public_files.append({"path": str(path.relative_to(output)), "size_bytes": path.stat().st_size, "sha256": sha256_file(path)})
    return {
        "format_id": FORMAT_ID, "dataset_name": "motion_dataset_10_parts",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "selection": "ten consecutive SQL parts: part_0001 through part_0010",
        "input_sql_parts": [{"name": path.name, "size_bytes": path.stat().st_size, "sha256": sha256_file(path)} for path in parts],
        "record_counts": {"input_total": sum(type_counts.values()), "by_type": dict(sorted(type_counts.items())),
                          "kept_behavior": type_counts.get("behavior", 0),
                          "ignored": sum(value for key, value in type_counts.items() if key != "behavior"),
                          "json_parse_fallbacks": fallback_count},
        "metadata": metadata_counts, "motion_files": motion_files, "public_files": public_files,
        "notes": ["Only behavior records are retained.", "Parsed records omit the duplicate raw data string.",
                  "SQL split boundaries do not guarantee complete task boundaries."],
    }


def build(args: argparse.Namespace) -> None:
    root = args.root.resolve()
    output = args.output.resolve()
    parts = read_selected_parts(args.parts_file.resolve(), root / "split_sql")
    prepare_output(output, args.overwrite)

    writer = TaskJSONWriter(output / "motion", args.max_open_files)
    type_counts: Counter[str] = Counter()
    sources_by_task: dict[str, set[str]] = defaultdict(set)
    transmissions: dict[str, list[int]] = defaultdict(list)
    fallback_count = 0
    try:
        for part in parts:
            statement_index = 0
            for statement in iter_sql_statements(part):
                parsed = parse_data_insert(statement)
                if parsed is None:
                    continue
                statement_index += 1
                record_type = parsed["type"]
                type_counts[record_type] += 1
                if record_type != "behavior":
                    continue
                payload = parsed.pop("data")
                record: dict[str, Any] = {
                    **parsed, "data_json": None, "data_format": "parsed_json",
                    "data_raw_sha256": hashlib.sha256(payload.encode("utf-8")).hexdigest(),
                    "source_sql_file": part.name, "source_statement_index": statement_index,
                }
                try:
                    record["data_json"] = json.loads(payload)
                except json.JSONDecodeError:
                    record["data_format"] = "raw_string"
                    record["data_raw"] = payload
                    fallback_count += 1
                task_id = parsed["task_id"]
                writer.append(task_id, record)
                sources_by_task[task_id].add(part.name)
                if parsed["transmission_id"].isdigit():
                    transmissions[task_id].append(int(parsed["transmission_id"]))
        writer.finish()
    except Exception:
        for handle in writer.handles.values():
            handle.close()
        raise

    tasks, users, modules, dictionaries = build_metadata(root / "DAS_Imexport_Export_5acfef7bbf4c4b2fa6f07acd5df99d74_all_csv", set(writer.counts))
    write_json(output / "metadata" / "tasks.json", tasks)
    write_json(output / "metadata" / "users.json", users)
    write_json(output / "metadata" / "modules.json", modules)
    write_json(output / "metadata" / "dictionaries.json", dictionaries)
    metadata_counts = {"tasks": len(tasks), "users": len(users), "modules": len(modules)}
    manifest = make_manifest(output, parts, type_counts, writer, sources_by_task, transmissions, fallback_count, metadata_counts)
    (output / "README.md").write_text(build_readme(manifest), encoding="utf-8")
    manifest = make_manifest(output, parts, type_counts, writer, sources_by_task, transmissions, fallback_count, metadata_counts)
    write_json(output / "manifest.json", manifest)
    print(json.dumps({"output": str(output), "record_counts": manifest["record_counts"], "metadata": metadata_counts}, ensure_ascii=False, indent=2))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--output", type=Path, default=DEFAULT_ROOT / "dataset_outputs" / "motion_dataset_10_parts")
    parser.add_argument("--parts-file", type=Path, default=Path(__file__).with_name("selected_sql_parts.txt"))
    parser.add_argument("--max-open-files", type=int, default=64)
    parser.add_argument("--overwrite", action="store_true")
    return parser.parse_args()


if __name__ == "__main__":
    build(parse_args())
