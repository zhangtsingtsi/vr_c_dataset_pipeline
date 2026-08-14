from pathlib import Path
import pyarrow as pa
import pyarrow.parquet as pq


class BatchWriter:
    def __init__(self, path, schema, batch_size=5000):
        self.path, self.schema, self.batch_size = Path(path), schema, batch_size
        self.rows, self.writer, self.count = [], None, 0

    def append(self, row):
        self.rows.append({f.name: row.get(f.name) for f in self.schema})
        if len(self.rows) >= self.batch_size: self.flush()

    def flush(self):
        if not self.rows: return
        table = pa.Table.from_pylist(self.rows, schema=self.schema)
        if self.writer is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.writer = pq.ParquetWriter(self.path, self.schema, compression="zstd")
        self.writer.write_table(table)
        self.count += len(self.rows); self.rows.clear()

    def close(self):
        self.flush()
        if self.writer: self.writer.close()
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            pq.write_table(pa.Table.from_pylist([], schema=self.schema), self.path, compression="zstd")


def write_rows(path, rows, schema):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_pylist([{f.name: r.get(f.name) for f in schema} for r in rows], schema=schema), path, compression="zstd")

