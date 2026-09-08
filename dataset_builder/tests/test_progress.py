import io

from src.progress import Progress
from src.sql_stream import iter_sql_statements, iter_data_records


def test_log_throttling_and_eta():
    now = [0.0]
    stream = io.StringIO()
    progress = Progress("SQL", 100, "bytes", stream=stream, clock=lambda: now[0])
    now[0] = 10
    progress.update(10)
    assert len(stream.getvalue().splitlines()) == 1
    now[0] = 30
    progress.update(40)
    assert "50.0%" in stream.getvalue()
    assert "ETA 00:00:30" in stream.getvalue()
    progress.update(50)
    progress.close()
    assert "100.0%" in stream.getvalue()
    assert "\r" not in stream.getvalue()


def test_disabled_and_terminal_output():
    stream = io.StringIO()
    progress = Progress("off", 1, enabled=False, stream=stream)
    list(progress.iterate([1]))
    assert stream.getvalue() == ""
    stream.isatty = lambda: True
    progress = Progress("terminal", 1, stream=stream)
    list(progress.iterate([1]))
    assert "\r" in stream.getvalue()
    assert stream.getvalue().endswith("\n")


def test_utf8_progress_matches_file_bytes_and_preserves_records(tmp_path):
    path = tmp_path / "part.sql"
    path.write_text('insert into "public"."data"("id","task_id","transmission_id","type","data") '
                    "values ('1','t','1','mission','中文');\n", encoding="utf-8")
    updates = []
    assert len(list(iter_sql_statements(path, chunk_size=7, on_progress=updates.append))) == 1
    assert sum(updates) == path.stat().st_size
    updates = []
    assert list(iter_data_records(path, on_progress=updates.append)) == list(iter_data_records(path))
    assert sum(updates) == path.stat().st_size
