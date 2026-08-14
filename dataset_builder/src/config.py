from pathlib import Path
import os
import yaml


def load_config(path):
    p = Path(path).resolve()
    cfg = yaml.safe_load(p.read_text()) or {}
    base = p.parent
    for key in ("csv_dir", "sql_dir", "output_dir", "temp_dir", "salt_file"):
        if key in cfg:
            value = os.path.expandvars(str(cfg[key]))
            if "$" in value:
                raise ValueError(f"unexpanded environment variable in {key}: {value}")
            cfg[key] = str(Path(value).resolve() if Path(value).is_absolute() else (base / value).resolve())
    return cfg
