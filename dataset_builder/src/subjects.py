"""Subject metadata shared by full builds and metadata-only backfills."""

import hashlib
import json
import os
import tempfile
from pathlib import Path

import pyarrow.parquet as pq

from .csv_metadata import _rows
from .parquet_writer import write_rows
from .privacy import Pseudonymizer
from .schemas import SUBJECT


SUBJECT_DOC = """## Subject metadata

`data/subjects.parquet` contains one row per distinct non-null
`episodes.subject_id`. Join using `subject_id`; it uses the same project HMAC
salt as episodes. A source user account is not independently verified to be a
unique participant.

| Field | Meaning |
| --- | --- |
| subject_id | Pseudonymous key matching episodes.subject_id |
| age | Exact integer copied from public.users.csv age, in years; null when absent. No age bins, birthday calculation, or age imputation. The reference date is unverified; this is not necessarily age at each episode. |
| gender | Source gender code: m/f or another source value; null when absent. No inferred coding. |
| metadata_status | complete: age and gender present; partial: source user exists but age or gender is missing; source_missing: no matching source user |

Only subjects referenced by the episodes are included. Invalid non-integer ages
stop the build rather than being silently rounded or discarded. Integer ages
are preserved without clipping; their validity is not clinically verified.
No age_band column is generated. No participant group or diagnosis is inferred.
"""


def load_subjects(csv_dir, subject_ids, pseudo):
    """Use an explicit field allowlist; never publish raw user records."""
    wanted = {s for s in subject_ids if s is not None}
    found = {}
    for raw in _rows(Path(csv_dir) / "public.users.csv", {"id", "age", "gender"}):
        sid = pseudo.make("subject", raw.get("id"))
        if sid not in wanted:
            continue
        if sid in found:
            raise ValueError("duplicate user record for a released subject")
        value = (raw.get("age") or "").strip()
        try:
            age = int(value) if value else None
            if age is not None and not -(2**63) <= age < 2**63:
                raise ValueError("age outside int64 range")
        except ValueError:
            raise ValueError("invalid integer age for " + sid) from None
        gender = (raw.get("gender") or "").strip() or None
        found[sid] = {"subject_id": sid, "age": age, "gender": gender,
                      "metadata_status": "complete" if age is not None and gender is not None else "partial"}
    return [found.get(sid, {"subject_id": sid, "age": None, "gender": None,
                            "metadata_status": "source_missing"}) for sid in sorted(wanted)]


def verify_episode_linkage(csv_dir, episodes, pseudo):
    """Check the original salt and task/user linkage before modifying any output."""
    expected = {}
    for ep in episodes:
        eid = ep["episode_id"]
        if not eid or eid in expected:
            raise ValueError("episode_id must be non-null and unique")
        expected[eid] = ep["subject_id"]
    seen = set()
    for task in _rows(Path(csv_dir) / "public.tasks.csv", {"id", "user_id"}):
        eid = pseudo.make("episode", task.get("id"))
        if eid not in expected:
            continue
        if eid in seen:
            raise ValueError("duplicate source task for a released episode")
        if pseudo.make("subject", task.get("user_id")) != expected[eid]:
            raise ValueError("task/subject linkage differs from existing episodes")
        seen.add(eid)
    if seen != set(expected):
        raise ValueError("cannot match all episodes: check original salt and source tasks CSV")


def sha256_file(path, on_progress=None):
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
            if on_progress is not None:
                on_progress(len(block))
    return digest.hexdigest()


def refresh_manifests(out):
    """Stream hashes, including unchanged payload files, without loading them into RAM."""
    excluded = {"manifest/checksums.sha256", "manifest/release_files.jsonl",
                "manifest/output_files.jsonl", "manifest/build_complete.json"}
    entries = []
    for path in sorted(out.rglob("*")):
        relative = path.relative_to(out).as_posix()
        if path.is_file() and relative not in excluded:
            entries.append({"path": relative, "size_bytes": path.stat().st_size,
                            "sha256": sha256_file(path)})
    (out / "manifest").mkdir(exist_ok=True)
    names = [n for n in ("release_files.jsonl", "output_files.jsonl") if (out / "manifest" / n).exists()]
    for name in names or ["output_files.jsonl"]:
        (out / "manifest" / name).write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    (out / "manifest/checksums.sha256").write_text(
        "".join(e["sha256"] + "  " + e["path"] + "\n" for e in entries), encoding="utf-8")


def backfill_subjects(args):
    out = Path(args.output_dir)
    # Deliberately do not use get_salt(): a backfill must never create a new salt.
    pseudo = Pseudonymizer.from_file(args.salt_file)
    episodes = pq.read_table(out / "data/episodes.parquet", columns=["episode_id", "subject_id"]).to_pylist()
    verify_episode_linkage(args.csv_dir, episodes, pseudo)
    rows = load_subjects(args.csv_dir, {e["subject_id"] for e in episodes}, pseudo)
    summary = {"action": "backfill_subjects", "subject_count": len(rows),
               "episode_count": len(episodes),
               "episodes_without_subject_id": sum(e["subject_id"] is None for e in episodes),
               "age_missing": sum(r["age"] is None for r in rows),
               "gender_missing": sum(r["gender"] is None for r in rows),
               "source_missing": sum(r["metadata_status"] == "source_missing" for r in rows),
               "episode_linkage_verified": True, "sql_reprocessed": False}
    if args.dry_run:
        print(json.dumps(summary))
        return 0
    documents = {}
    documents["schema/subjects.schema.json"] = json.dumps({"name": "subjects", "fields": [
        {"name": f.name, "type": str(f.type), "nullable": f.nullable} for f in SUBJECT]}, indent=2)
    dictionary_path = out / "data_dictionary.json"
    dictionary = json.loads(dictionary_path.read_text()) if dictionary_path.exists() else {}
    dictionary["subjects"] = {f.name: str(f.type) for f in SUBJECT}
    documents["data_dictionary.json"] = json.dumps(dictionary, indent=2)
    metadata_path = out / "dataset_metadata.json"
    metadata = json.loads(metadata_path.read_text()) if metadata_path.exists() else {}
    metadata.setdefault("table_rows", {})["subjects"] = len(rows)
    metadata["subject_metadata"] = {"source": "public.users.csv", "age": "exact source integer in years; reference date unverified",
                                    "age_bands_defined": False, "subject_count": len(rows)}
    documents["dataset_metadata.json"] = json.dumps(metadata, ensure_ascii=False, indent=2)
    documents["reports/subject_metadata_backfill.json"] = json.dumps(summary, indent=2)
    documents["documentation/SUBJECTS.md"] = SUBJECT_DOC
    for name in ("README.md", "README_ZH.md", "reports/schema_audit.md"):
        path = out / name
        if path.exists():
            text = path.read_text(encoding="utf-8")
            text = text.replace("Seven Parquet tables", "Eight Parquet tables").replace("All seven required", "All eight required")
            if name.endswith("schema_audit.md") and "- subjects\n" not in text:
                text = text.replace("- episodes\n", "- episodes\n- subjects\n")
            if "<!-- subjects-metadata -->" not in text:
                link = "../documentation/SUBJECTS.md" if name.startswith("reports/") else "documentation/SUBJECTS.md"
                text += "\n<!-- subjects-metadata -->\n\n" + (
                    "已补充 `data/subjects.parquet`：每个 subject 一行，包含原始具体年龄 `age`、来源性别编码 `gender` 和资料状态；不预设年龄段。"
                    if name == "README_ZH.md" else
                    "Added `data/subjects.parquet`: one row per subject, with exact source age, source gender code and metadata status; no predefined age bands.")
                text += " See [subject metadata](" + link + ").\n"
            documents[name] = text
    # Stage and read back all new artifacts before replacing release files.
    with tempfile.TemporaryDirectory(prefix=".subjects-", dir=str(out.parent)) as temporary:
        staging = Path(temporary)
        write_rows(staging / "data/subjects.parquet", rows, SUBJECT)
        if pq.read_table(staging / "data/subjects.parquet").to_pylist() != rows:
            raise ValueError("subject Parquet round-trip validation failed")
        for name, content in documents.items():
            target = staging / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content + ("" if content.endswith("\n") else "\n"), encoding="utf-8")
        for path in staging.rglob("*"):
            if path.is_file():
                target = out / path.relative_to(staging)
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(str(path), str(target))
    refresh_manifests(out)
    print(json.dumps(summary))
    return 0
