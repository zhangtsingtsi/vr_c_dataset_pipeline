from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from build_motion_subset import TaskJSONWriter
from sql_insert_reader import iter_sql_statements, parse_data_insert


class SQLReaderTests(unittest.TestCase):
    def test_semicolon_and_doubled_quote_inside_payload(self) -> None:
        sql = ('insert into "public"."data"("id","task_id","transmission_id","type","data") values\n'
               "('1','9','2','behavior','{\"text\":\"it''s; ok\"}');\n"
               'insert into "public"."data"("id","task_id","transmission_id","type","data") values\n'
               "('2','9','3','environment','{}');\n")
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "part.sql"
            path.write_text(sql, encoding="utf-8")
            rows = [parse_data_insert(value) for value in iter_sql_statements(path, chunk_size=13)]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["data"], '{"text":"it\'s; ok"}')
        self.assertEqual(rows[1]["type"], "environment")


class WriterTests(unittest.TestCase):
    def test_one_file_per_task_and_no_duplicate_data_field(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            motion = Path(temp)
            writer = TaskJSONWriter(motion, max_open=1)
            writer.append("10", {"id": "1", "data_json": {"x": 1}})
            writer.append("11", {"id": "2", "data_json": {"x": 2}})
            writer.append("10", {"id": "3", "data_json": {"x": 3}})
            writer.finish()
            task = json.loads((motion / "task_10.json").read_text(encoding="utf-8"))
            self.assertEqual([row["id"] for row in task["records"]], ["1", "3"])
            self.assertTrue(all("data" not in row for row in task["records"]))


if __name__ == "__main__":
    unittest.main()
