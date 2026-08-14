import pyarrow.parquet as pq
from src.parquet_writer import write_rows
from src.schemas import BODY

def test_explicit_schema_for_empty_and_rows(tmp_path):
    a=tmp_path/"a.parquet";b=tmp_path/"b.parquet";write_rows(a,[],BODY);write_rows(b,[{"episode_id":"e"}],BODY)
    assert pq.read_schema(a)==BODY==pq.read_schema(b)

