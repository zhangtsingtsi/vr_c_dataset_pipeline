import csv
from src.csv_metadata import load_task_metadata

def test_large_multiline_csv_json(tmp_path):
    p=tmp_path/"public.tasks.csv"
    with p.open("w",newline="") as f:
        w=csv.DictWriter(f,fieldnames=["id","taskset_id","state","module_id","hmd_id","user_id","start_time","end_time","duration","extra"]);w.writeheader();w.writerow({"id":"1","extra":"{\n\"long\":\""+"x"*200000+"\"}"})
    assert load_task_metadata(tmp_path,{"1"})["1"]["id"]=="1"
