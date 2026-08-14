import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import split_postgresql_dump as splitter


HEADER = b'insert into "public"."data"("id","task_id","transmission_id","type","data") values\n'


def insert(identifier=b"1", kind=b"behavior", data=b"{}", multiline=True):
    separator = b"\n" if multiline else b" "
    return (HEADER.rstrip(b"\n") + separator + b"('" + identifier + b"','48265','42898','" +
            kind + b"','" + data + b"');")


def scan_boundaries(data, chunk_size=7):
    scanner = splitter.PostgreSQLStatementScanner()
    positions = []
    offset = 0
    for start in range(0, len(data), chunk_size):
        chunk = data[start:start + chunk_size]
        positions.extend(offset + end for end, _line, _start_line in scanner.feed(chunk))
        offset += len(chunk)
    return positions, scanner.finish()


class ScannerTests(unittest.TestCase):
    def assertStatements(self, data, count):
        positions, finish = scan_boundaries(data)
        self.assertEqual(count, len(positions))
        self.assertFalse(finish["trailing_incomplete"])
        if positions:
            self.assertEqual(data.rfind(b";") + 1, positions[-1])

    def test_01_two_line_insert(self):
        self.assertStatements(insert(), 1)

    def test_02_one_line_insert(self):
        self.assertStatements(insert(multiline=False), 1)

    def test_03_three_line_insert(self):
        self.assertStatements(HEADER + b"('1',\n'2','3','behavior',\n'abc');", 1)

    def test_04_behavior_json(self):
        self.assertStatements(insert(data=b'{"frameId":21448,"text":"a;b"}'), 1)

    def test_05_environment_long_string(self):
        self.assertStatements(insert(kind=b"environment", data=b"k9Zi" * 5000), 1)

    def test_06_semicolon_in_single_quote(self):
        self.assertStatements(b"select 'a;b;c';", 1)

    def test_07_doubled_single_quote(self):
        self.assertStatements(b"select 'John''s; data';", 1)

    def test_08_double_quoted_identifier(self):
        self.assertStatements(b'insert into "strange;table" values (1);', 1)

    def test_09_line_comment(self):
        self.assertStatements(b"-- ignored ;\nselect 1;", 1)

    def test_10_block_comment(self):
        self.assertStatements(b"/* ignored ;\n still ignored */ select 1;", 1)

    def test_11_untagged_dollar_quote(self):
        self.assertStatements(b"select $$a;b$$;", 1)

    def test_12_tagged_dollar_quote(self):
        self.assertStatements(b"select $tag$a;b$tag$;", 1)

    def test_13_continuous_statements(self):
        self.assertStatements(b"select 1;select 2;\nselect 3;", 3)

    def test_14_trailing_newline(self):
        self.assertStatements(b"select 1;\n", 1)

    def test_15_no_trailing_newline(self):
        self.assertStatements(b"select 1;", 1)

    def test_16_missing_semicolon(self):
        positions, finish = scan_boundaries(b"select 1")
        self.assertEqual([], positions)
        self.assertTrue(finish["trailing_incomplete"])

    def test_17_insert_header_only(self):
        positions, finish = scan_boundaries(HEADER.rstrip())
        self.assertEqual([], positions)
        self.assertTrue(finish["trailing_incomplete"])

    def test_18_unclosed_constructs(self):
        cases = [(b"select 'abc", "single-quoted string"),
                 (b"select $x$abc", "dollar-quoted string"),
                 (b"/* abc", "multi-line comment")]
        for data, expected in cases:
            with self.subTest(expected=expected):
                _, finish = scan_boundaries(data)
                self.assertEqual(expected, finish["unclosed_construct"])

    def test_19_empty(self):
        self.assertStatements(b"", 0)

    def test_20_whitespace_only(self):
        self.assertStatements(b" \r\n\t", 0)

    def test_21_comments_only(self):
        self.assertStatements(b"-- hello ;\n/* world ; */", 0)

    def test_22_utf8_chinese(self):
        self.assertStatements(insert(data="中文；数据;仍在字符串中".encode()), 1)

    def test_escape_string_backslash(self):
        self.assertStatements(br"select E'a\';b'; select 2;", 2)

    def test_nested_block_comment(self):
        self.assertStatements(b"/* outer /* inner ; */ outer ; */ select 1;", 1)


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.input_path = self.root / "sample.sql"
        self.output_dir = self.root / "parts"

    def tearDown(self):
        self.temp.cleanup()

    def run_split(self, data, max_size=1024, verify=True):
        self.input_path.write_bytes(data)
        self.output_dir.mkdir()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            manifest, status = splitter.split_sql_file(
                self.input_path, self.output_dir, "sample", max_size, 17, 10**9, verify
            )
        return manifest, status

    def combined(self, manifest):
        result = bytearray()
        for part in manifest["parts"]:
            result.extend((self.output_dir / part["filename"]).read_bytes())
        return bytes(result)

    def test_23_binary_exactness_and_combined_hash(self):
        data = insert(data=b"\xff\xfe;a") + b"\r\n" + insert(b"2")
        manifest, status = self.run_split(data)
        self.assertEqual(0, status)
        self.assertEqual(data, self.combined(manifest))
        self.assertEqual(hashlib.sha256(data).hexdigest(), manifest["combined_parts_sha256"])

    def test_24_part_rotation(self):
        statements = [insert(str(i).encode(), data=b"x" * 120) + b"\n" for i in range(12)]
        manifest, _ = self.run_split(b"".join(statements), max_size=700)
        self.assertGreater(manifest["part_count"], 1)
        self.assertTrue(all(p["size_bytes"] <= 700 for p in manifest["parts"]))

    def test_25_manifest_fields(self):
        manifest, _ = self.run_split(insert())
        self.assertEqual(1, manifest["statement_count"])
        self.assertEqual(1, manifest["part_count"])
        saved = json.loads((self.output_dir / "manifest.json").read_text())
        self.assertTrue(saved["verification_passed"])
        self.assertEqual(0, saved["parts"][0]["start_input_byte"])

    def test_26_import_order(self):
        manifest, _ = self.run_split((insert() + b"\n") * 10, max_size=300)
        order = (self.output_dir / "import_order.txt").read_text().splitlines()
        self.assertEqual([p["filename"] for p in manifest["parts"]], order)

    def test_27_trailing_incomplete_is_preserved_and_warns(self):
        data = insert() + b"\n" + HEADER
        manifest, status = self.run_split(data)
        self.assertEqual(2, status)
        self.assertTrue(manifest["trailing_incomplete_statement"])
        self.assertEqual(data, self.combined(manifest))
        self.assertTrue(manifest["verification_passed"])

    def test_28_oversized_statement_alone(self):
        huge = insert(data=b"A" * 3000)
        data = insert() + b"\n" + huge + b"\n" + insert(b"3")
        manifest, _ = self.run_split(data, max_size=500)
        oversized = [p for p in manifest["parts"] if p["oversized_statement"]]
        self.assertEqual(1, len(oversized))
        self.assertEqual(1, oversized[0]["statement_count"])
        self.assertGreater(oversized[0]["size_bytes"], 500)

    def test_29_existing_output_directory_without_overwrite(self):
        self.input_path.write_bytes(b"select 1;")
        self.output_dir.mkdir()
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            status = splitter.main([str(self.input_path), "--output-dir", str(self.output_dir)])
        self.assertEqual(1, status)
        self.assertIn("--overwrite", stderr.getvalue())

    def test_30_keyboard_interrupt_cleans_active_part(self):
        self.input_path.write_bytes(insert())
        self.output_dir.mkdir()
        original = splitter.PartWriter._copy_spool

        def interrupt(writer, spool):
            original(writer, spool)
            raise KeyboardInterrupt

        with mock.patch.object(splitter.PartWriter, "_copy_spool", interrupt):
            with self.assertRaises(KeyboardInterrupt):
                with contextlib.redirect_stderr(io.StringIO()):
                    splitter.split_sql_file(
                        self.input_path, self.output_dir, "sample", 1024, 17, 10**9, False
                    )
        self.assertEqual([], list(self.output_dir.glob("*.sql.part")))

    def test_31_whitespace_file_preserved_without_empty_part(self):
        data = b" \n\t"
        manifest, status = self.run_split(data)
        self.assertEqual(0, status)
        self.assertEqual(data, self.combined(manifest))
        self.assertEqual(1, manifest["part_count"])

    def test_32_empty_file_has_no_parts(self):
        manifest, status = self.run_split(b"")
        self.assertEqual(0, status)
        self.assertEqual([], manifest["parts"])
        self.assertTrue(manifest["verification_passed"])

    def test_33_no_part_temp_files_after_success(self):
        self.run_split(insert())
        self.assertEqual([], list(self.output_dir.glob("*.part")))


if __name__ == "__main__":
    unittest.main()
