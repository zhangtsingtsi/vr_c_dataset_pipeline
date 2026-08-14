import csv
import sys
from pathlib import Path

# reports.result/answers can contain multi-megabyte JSON fields.
try:
    csv.field_size_limit(sys.maxsize)
except OverflowError:
    csv.field_size_limit(2**31 - 1)


def _rows(path, needed=None):
    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            yield {k: row.get(k) for k in needed} if needed else row


def load_task_metadata(csv_dir, task_ids):
    fields = {"id", "taskset_id", "state", "module_id", "hmd_id", "user_id", "start_time", "end_time", "duration"}
    return {r["id"]: r for r in _rows(Path(csv_dir) / "public.tasks.csv", fields) if r["id"] in task_ids}


def load_reports(csv_dir, task_ids):
    fields = {"task_id", "score", "result", "status"}
    out = {}
    path = Path(csv_dir) / "public.reports.csv"
    if path.exists():
        for r in _rows(path, fields):
            if r["task_id"] in task_ids:
                out.setdefault(r["task_id"], []).append(r)
    return out


def load_catalogs(csv_dir, module_ids, pseudo):
    modules = []
    path = Path(csv_dir) / "public.modules.csv"
    for r in _rows(path, {"id", "code", "package_name", "difficulty", "duration", "effective_duration"}):
        if r["id"] in module_ids:
            modules.append({"module_id": pseudo.make("module", r["id"]), "module_code": r["code"],
                            "package_name": r["package_name"], "difficulty_raw": r["difficulty"],
                            "planned_duration_raw": r["duration"], "effective_duration_raw": r["effective_duration"]})
    return modules
