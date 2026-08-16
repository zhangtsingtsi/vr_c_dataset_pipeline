"""Build normalized task, user, module, and dictionary metadata."""

from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable


csv.field_size_limit(sys.maxsize)


def read_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def clean(value: str | None) -> str | None:
    return value if value not in (None, "") else None


def parse_json(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return default


def parse_bool(value: str | None) -> bool | None:
    if value in (None, ""):
        return None
    return value.lower() in {"t", "true", "1", "yes"}


def parse_int(value: str | None) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except ValueError:
        return None


def age_band(age: int | None) -> str:
    if age is None:
        return "unknown"
    if age < 12:
        return "child_under_12"
    if age < 18:
        return "adolescent_12_17"
    if age < 60:
        return "adult_18_59"
    return "older_adult_60_plus"


def relation_map(path: Path, left: str, right: str) -> dict[str, list[str]]:
    result: dict[str, list[str]] = defaultdict(list)
    for row in read_rows(path):
        if row.get(left) and row.get(right):
            result[row[left]].append(row[right])
    return {key: sorted(set(values), key=lambda value: (not value.isdigit(), int(value) if value.isdigit() else value)) for key, values in result.items()}


def dictionary(rows: Iterable[dict[str, str]], id_name: str) -> dict[str, dict[str, Any]]:
    result = {}
    for row in rows:
        item_id = row["id"]
        result[item_id] = {
            id_name: item_id,
            "name": clean(row.get("name")),
            "description": clean(row.get("description")),
            "name_i18n": parse_json(row.get("name_i18n"), {}),
        }
    return result


def build_metadata(csv_dir: Path, task_ids: set[str]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    all_modules = {row["id"]: row for row in read_rows(csv_dir / "public.modules.csv")}
    all_users = {row["id"]: row for row in read_rows(csv_dir / "public.users.csv")}
    all_tasks = {row["id"]: row for row in read_rows(csv_dir / "public.tasks.csv") if row["id"] in task_ids}

    missing_tasks = sorted(task_ids - all_tasks.keys())
    if missing_tasks:
        raise ValueError(f"task ids absent from tasks.csv: {missing_tasks[:10]}")

    user_ids = {row["user_id"] for row in all_tasks.values() if row.get("user_id")}
    module_ids = {row["module_id"] for row in all_tasks.values() if row.get("module_id")}
    missing_users = sorted(user_ids - all_users.keys())
    missing_modules = sorted(module_ids - all_modules.keys())
    if missing_users or missing_modules:
        raise ValueError(f"metadata linkage missing: users={missing_users}, modules={missing_modules}")

    category_ids = relation_map(csv_dir / "public.category_modules.csv", "module_id", "category_id")
    genre_ids = relation_map(csv_dir / "public.module_genres.csv", "module_id", "genre_id")
    interaction_ids = relation_map(csv_dir / "public.module_interactions.csv", "module_id", "interaction_id")
    series_ids = relation_map(csv_dir / "public.serie_modules.csv", "module_id", "serie_id")
    group_ids = relation_map(csv_dir / "public.user_groups.csv", "user_id", "group_id")
    role_ids = relation_map(csv_dir / "public.user_roles.csv", "user_id", "role_id")
    entry_ids = relation_map(csv_dir / "public.user_entries.csv", "user_id", "entry_id")

    dictionaries = {
        "categories": dictionary(read_rows(csv_dir / "public.categories.csv"), "category_id"),
        "genres": dictionary(read_rows(csv_dir / "public.genres.csv"), "genre_id"),
        "interactions": dictionary(read_rows(csv_dir / "public.interactions.csv"), "interaction_id"),
        "series": dictionary(read_rows(csv_dir / "public.series.csv"), "series_id"),
    }
    entries = {row["id"]: row for row in read_rows(csv_dir / "public.entries.csv")}

    tasks: dict[str, Any] = {}
    for task_id, row in all_tasks.items():
        module = all_modules[row["module_id"]]
        tasks[task_id] = {
            "task_id": task_id,
            "task_name": clean(module.get("name")),
            "task_name_source": "modules.name",
            "user_id": clean(row.get("user_id")),
            "module_id": clean(row.get("module_id")),
            "taskset_id": clean(row.get("taskset_id")),
            "hmd_id": clean(row.get("hmd_id")),
            "state": clean(row.get("state")),
            "start_time": clean(row.get("start_time")),
            "end_time": clean(row.get("end_time")),
            "duration": parse_int(row.get("duration")),
            "locale_code": clean(row.get("locale_code")),
            "score_retry": parse_int(row.get("score_retry")),
            "created_at": clean(row.get("created_at")),
            "updated_at": clean(row.get("updated_at")),
            "deleted_at": clean(row.get("deleted_at")),
            "motion_file": f"../motion/task_{task_id}.json",
        }

    users: dict[str, Any] = {}
    for user_id in sorted(user_ids, key=int):
        row = all_users[user_id]
        age = parse_int(row.get("age"))
        diagnoses = []
        for entry_id in entry_ids.get(user_id, []):
            entry = entries.get(entry_id)
            if entry:
                diagnoses.append({"entry_id": entry_id, "code": clean(entry.get("code")), "name": clean(entry.get("name"))})
        users[user_id] = {
            "user_id": user_id,
            "gender": clean(row.get("gender")),
            "age": age,
            "age_band": age_band(age),
            "occupation": clean(row.get("occupation")),
            "attributes": parse_json(row.get("attributes"), {}),
            "status": clean(row.get("status")),
            "therapy_progress": clean(row.get("therapy_progress")),
            "label_status": clean(row.get("label_status")),
            "preset": parse_bool(row.get("preset")),
            "diagnoses": diagnoses,
            "group_ids": group_ids.get(user_id, []),
            "role_ids": role_ids.get(user_id, []),
        }

    modules: dict[str, Any] = {}
    for module_id in sorted(module_ids, key=int):
        row = all_modules[module_id]
        cids = category_ids.get(module_id, [])
        gids = genre_ids.get(module_id, [])
        iids = interaction_ids.get(module_id, [])
        sids = series_ids.get(module_id, [])
        modules[module_id] = {
            "module_id": module_id,
            "code": clean(row.get("code")), "package_name": clean(row.get("package_name")),
            "name": clean(row.get("name")), "description": clean(row.get("description")),
            "mechanism": clean(row.get("mechanism")), "guide": clean(row.get("guide")),
            "duration": parse_int(row.get("duration")), "effective_duration": parse_int(row.get("effective_duration")),
            "difficulty": parse_int(row.get("difficulty")), "detail": clean(row.get("detail")),
            "meta": parse_json(row.get("meta"), {}), "cover": clean(row.get("cover")), "icon": clean(row.get("icon")),
            "previews": parse_json(row.get("previews"), []), "sort": parse_int(row.get("sort")),
            "name_i18n": parse_json(row.get("name_i18n"), {}),
            "guide_i18n": parse_json(row.get("guide_i18n"), {}),
            "detail_i18n": parse_json(row.get("detail_i18n"), {}),
            "category_ids": cids, "categories": [dictionaries["categories"][value] for value in cids if value in dictionaries["categories"]],
            "genre_ids": gids, "genres": [dictionaries["genres"][value] for value in gids if value in dictionaries["genres"]],
            "interaction_ids": iids, "interactions": [dictionaries["interactions"][value] for value in iids if value in dictionaries["interactions"]],
            "series_ids": sids, "series": [dictionaries["series"][value] for value in sids if value in dictionaries["series"]],
        }
    return tasks, users, modules, dictionaries
