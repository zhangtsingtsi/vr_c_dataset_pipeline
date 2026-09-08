import csv
import json
from argparse import Namespace

import pyarrow.parquet as pq
import pytest

from src.cli import main
from src.parquet_writer import write_rows
from src.privacy import Pseudonymizer
from src.schemas import EPISODE, SUBJECT
from src.subjects import backfill_subjects, load_subjects, sha256_file, verify_episode_linkage


def csv_file(path, fields, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


@pytest.fixture
def source(tmp_path):
    csv_dir = tmp_path / "csv"
    csv_dir.mkdir()
    csv_file(csv_dir / "public.users.csv", ["id", "age", "gender", "name"], [
        {"id": "1", "age": "27", "gender": "f", "name": "must not appear"},
        {"id": "2", "age": "0", "gender": ""},
        {"id": "3", "age": "", "gender": "m"},
        {"id": "999", "age": "invalid", "gender": "m"}])
    csv_file(csv_dir / "public.tasks.csv", ["id", "user_id"], [{"id": "t1", "user_id": "1"}])
    salt = tmp_path / "salt"
    salt.write_bytes(b"s" * 32)
    return csv_dir, salt, Pseudonymizer.from_file(salt)


def test_exact_age_missing_and_allowlist(source):
    csv_dir, _, pseudo = source
    ids = {pseudo.make("subject", x) for x in ("1", "2", "3", "4")}
    rows = load_subjects(csv_dir, ids | {None}, pseudo)
    by_id = {r["subject_id"]: r for r in rows}
    assert set(by_id) == ids
    assert by_id[pseudo.make("subject", "1")]["age"] == 27
    assert by_id[pseudo.make("subject", "2")]["age"] == 0
    assert by_id[pseudo.make("subject", "2")]["metadata_status"] == "partial"
    assert by_id[pseudo.make("subject", "3")]["age"] is None
    assert by_id[pseudo.make("subject", "4")]["metadata_status"] == "source_missing"
    assert all(set(r) == set(SUBJECT.names) for r in rows)
    assert "must not appear" not in json.dumps(rows)


def test_invalid_age_and_duplicate_rejected(source):
    csv_dir, _, pseudo = source
    with pytest.raises(ValueError, match="invalid integer age"):
        load_subjects(csv_dir, {pseudo.make("subject", "999")}, pseudo)
    csv_file(csv_dir / "public.users.csv", ["id", "age", "gender"], [
        {"id": "1", "age": "27"}, {"id": "1", "age": "28"}])
    with pytest.raises(ValueError, match="duplicate user"):
        load_subjects(csv_dir, {pseudo.make("subject", "1")}, pseudo)


def test_changed_user_linkage_rejected(source):
    csv_dir, _, pseudo = source
    with pytest.raises(ValueError, match="linkage differs"):
        verify_episode_linkage(csv_dir, [{"episode_id": pseudo.make("episode", "t1"),
                                         "subject_id": pseudo.make("subject", "2")}], pseudo)


def test_missing_salt_is_not_created(source, tmp_path):
    csv_dir, _, _ = source
    missing = tmp_path / "missing_salt"
    with pytest.raises(FileNotFoundError):
        backfill_subjects(Namespace(csv_dir=csv_dir, salt_file=missing, output_dir=tmp_path, dry_run=False))
    assert not missing.exists()


def test_backfill_integrity_idempotence_and_wrong_salt(source, tmp_path):
    csv_dir, salt, pseudo = source
    out = tmp_path / "release"
    write_rows(out / "data/episodes.parquet", [{"episode_id": pseudo.make("episode", "t1"),
               "subject_id": pseudo.make("subject", "1")}], EPISODE)
    (out / "README.md").write_text("# Existing release\n")
    (out / "data/unchanged.bin").write_bytes(b"original payload")
    before = {p: sha256_file(p) for p in (out / "data").iterdir()}
    args = Namespace(csv_dir=csv_dir, salt_file=salt, output_dir=out, dry_run=True)
    backfill_subjects(args)
    assert not (out / "data/subjects.parquet").exists()
    wrong = tmp_path / "wrong_salt"
    wrong.write_bytes(b"x" * 32)
    args.salt_file = wrong
    args.dry_run = False
    with pytest.raises(ValueError, match="check original salt"):
        backfill_subjects(args)
    assert not (out / "data/subjects.parquet").exists()
    args.salt_file = salt
    backfill_subjects(args)
    assert pq.read_schema(out / "data/subjects.parquet") == SUBJECT
    assert pq.read_table(out / "data/subjects.parquet")["age"].to_pylist() == [27]
    assert all(sha256_file(p) == h for p, h in before.items())
    first = {p: sha256_file(p) for p in out.rglob("*") if p.is_file()}
    backfill_subjects(args)
    assert first == {p: sha256_file(p) for p in out.rglob("*") if p.is_file()}
    for line in (out / "manifest/output_files.jsonl").read_text().splitlines():
        entry = json.loads(line)
        assert sha256_file(out / entry["path"]) == entry["sha256"]


def test_full_build_emits_subjects(source, tmp_path, capsys):
    csv_dir, salt, _ = source
    csv_file(csv_dir / "public.modules.csv", ["id"], [])
    sql = tmp_path / "sql"
    sql.mkdir()
    part = sql / "part.sql"
    part.write_text('insert into "public"."data"("id","task_id","transmission_id","type","data") '
                    "values ('1','t1','1','[DONE]',NULL);")
    (sql / "manifest.json").write_text(json.dumps({"part_count": 1, "parts": [
        {"index": 1, "filename": "part.sql", "size_bytes": part.stat().st_size, "sha256": sha256_file(part)}]}))
    out = tmp_path / "build"
    config = tmp_path / "config.yaml"
    config.write_text(json.dumps({"csv_dir": str(csv_dir), "sql_dir": str(sql),
                                 "output_dir": str(out), "salt_file": str(salt)}))
    assert main(["build", "--config", str(config), "--all-parts"]) == 0
    assert pq.read_table(out / "data/subjects.parquet")["age"].to_pylist() == [27]
    assert "subjects" in json.loads((out / "data_dictionary.json").read_text())
    assert json.loads((out / "manifest/build_complete.json").read_text())["subject_count"] == 1
    metadata = json.loads((out / "dataset_metadata.json").read_text())
    assert metadata["table_rows"]["subjects"] == 1
    assert metadata["subject_metadata"]["age_bands_defined"] is False
    assert metadata["subject_metadata"]["age_missing"] == 0
    assert (out / "documentation/SUBJECTS.md").is_file()
    entries = [json.loads(line) for line in (out / "manifest/output_files.jsonl").read_text().splitlines()]
    assert "data/subjects.parquet" in {e["path"] for e in entries}
    for entry in entries:
        assert sha256_file(out / entry["path"]) == entry["sha256"]
    captured = capsys.readouterr()
    assert all(label in captured.err for label in ("SQL", "Episodes", "Checksums", "ETA", "Build complete"))
    for line in captured.out.splitlines():
        json.loads(line)


def test_missing_users_fails_before_building_or_overwriting(tmp_path):
    sql = tmp_path / "sql"
    sql.mkdir()
    (sql / "manifest.json").write_text(json.dumps({"parts": []}))
    csv_file(tmp_path / "public.tasks.csv", ["id"], [])
    out = tmp_path / "output"
    out.mkdir()
    existing = out / "keep.txt"
    existing.write_text("existing dataset")
    config = tmp_path / "config.yaml"
    config.write_text(json.dumps({"csv_dir": str(tmp_path), "sql_dir": str(sql), "output_dir": str(out)}))
    with pytest.raises(FileNotFoundError, match="public.users.csv"):
        main(["build", "--config", str(config), "--all-parts", "--overwrite"])
    assert existing.read_text() == "existing dataset"
