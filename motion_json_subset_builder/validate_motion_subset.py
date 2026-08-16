#!/usr/bin/env python3
"""Validate the generated subset against its manifest, metadata, and source SQL."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

from build_motion_subset import DEFAULT_ROOT, FORMAT_ID, sha256_file
from sql_insert_reader import iter_sql_statements, parse_data_insert


SENSITIVE_USER_KEYS = {
    "name", "username", "password", "birthday", "phone", "identity_number",
    "wechat_open_id", "wechat_union_id", "wechat_session_key", "avatar_url",
    "avatar_asset_id", "admission_number", "bed_number", "ward", "remarks", "history",
}


def canonical_hash(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def validate(root: Path, dataset: Path) -> dict[str, Any]:
    manifest = json.loads((dataset / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["format_id"] == FORMAT_ID
    tasks = json.loads((dataset / "metadata/tasks.json").read_text(encoding="utf-8"))
    users = json.loads((dataset / "metadata/users.json").read_text(encoding="utf-8"))
    modules = json.loads((dataset / "metadata/modules.json").read_text(encoding="utf-8"))

    expected: dict[str, tuple[str, str, str, str]] = {}
    output_records = 0
    fallback_count = 0
    for item in manifest["motion_files"]:
        path = dataset / item["path"]
        assert sha256_file(path) == item["sha256"]
        doc = json.loads(path.read_text(encoding="utf-8"))
        assert doc["task_id"] == item["task_id"]
        assert len(doc["records"]) == item["record_count"]
        for record in doc["records"]:
            assert "data" not in record
            assert record["id"] not in expected
            if record["data_format"] == "parsed_json":
                assert "data_raw" not in record
                parsed_hash = canonical_hash(record["data_json"])
            else:
                fallback_count += 1
                assert record["data_json"] is None and "data_raw" in record
                parsed_hash = ""
            expected[record["id"]] = (
                record["task_id"], record["transmission_id"], record["data_raw_sha256"], parsed_hash
            )
            output_records += 1

    assert set(tasks) == {item["task_id"] for item in manifest["motion_files"]}
    assert {item["user_id"] for item in tasks.values()} == set(users)
    assert {item["module_id"] for item in tasks.values()} == set(modules)
    assert all(not (set(item) & SENSITIVE_USER_KEYS) for item in users.values())

    source_counts: Counter[str] = Counter()
    matched = 0
    for part_info in manifest["input_sql_parts"]:
        part = root / "split_sql" / part_info["name"]
        assert sha256_file(part) == part_info["sha256"]
        for statement in iter_sql_statements(part):
            record = parse_data_insert(statement)
            if record is None:
                continue
            source_counts[record["type"]] += 1
            if record["type"] != "behavior":
                continue
            expected_item = expected.get(record["id"])
            assert expected_item is not None
            raw_hash = hashlib.sha256(record["data"].encode("utf-8")).hexdigest()
            parsed_hash = canonical_hash(json.loads(record["data"]))
            assert expected_item == (record["task_id"], record["transmission_id"], raw_hash, parsed_hash)
            matched += 1

    assert dict(sorted(source_counts.items())) == manifest["record_counts"]["by_type"]
    assert matched == output_records == len(expected) == manifest["record_counts"]["kept_behavior"]
    assert fallback_count == manifest["record_counts"]["json_parse_fallbacks"]
    for item in manifest["public_files"]:
        assert sha256_file(dataset / item["path"]) == item["sha256"]

    return {
        "source_records": sum(source_counts.values()), "source_type_counts": dict(sorted(source_counts.items())),
        "motion_records_matched": matched, "unique_record_ids": len(expected),
        "task_files_verified": len(manifest["motion_files"]), "tasks": len(tasks), "users": len(users),
        "modules": len(modules), "json_parse_fallbacks": fallback_count,
        "sensitive_user_fields_found": 0,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_ROOT / "dataset_outputs/motion_dataset_10_parts")
    args = parser.parse_args()
    print(json.dumps(validate(args.root.resolve(), args.dataset.resolve()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
