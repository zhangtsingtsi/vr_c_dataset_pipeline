import json
from argparse import Namespace
from pathlib import Path
from src.cli import resolve_parts
from src.config import load_config

def test_explicit_parts_only(tmp_path):
    (tmp_path/"manifest.json").write_text(json.dumps({"parts":[{"index":1,"filename":"p1.sql","size_bytes":1}]}))
    parts,_=resolve_parts(tmp_path,"0001");assert len(parts)==1

def test_config_expands_server_root(tmp_path,monkeypatch):
    monkeypatch.setenv("VR_C_ROOT",str(tmp_path))
    cfg=tmp_path/"x.yaml";cfg.write_text('sql_dir: ${VR_C_ROOT}/split_sql\n')
    assert load_config(cfg)["sql_dir"]==str(tmp_path/"split_sql")
