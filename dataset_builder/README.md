# VR_C dataset builder

配置化、流式的 VR_C Egocentric Sensorimotor Interaction Dataset 构建器。原始 CSV 与 SQL 只读；构建产物、临时文件和项目 salt 均写到配置指定位置。

支持 Python 3.8–3.12；服务器当前的 Python 3.8 使用 `requirements.txt` 中锁定的兼容依赖。

## 安装与测试

从 `vr_c_dataset_pipeline/dataset_builder` 目录执行：

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest -q
```

## 本地单分片验证

```bash
.venv/bin/python -m src.cli build \
  --config configs/local_pilot.yaml \
  --parts 0001 \
  --dry-run
```

去掉 `--dry-run` 才会实际构建。不要在本机使用 `--all-parts`。

## 服务器运行

先设置服务器数据根目录；`sql_dir` 必须直接包含 `manifest.json`：

```bash
export VR_C_ROOT=/public/home/zhangqingqi/project/VR_C
test -f "$VR_C_ROOT/split_sql/manifest.json"
```

```bash
python -m src.cli build --config configs/server.example.yaml --parts 0001 --dry-run
python -m src.cli build --config configs/server.example.yaml --parts 0001
```

单片验证完成后，才执行：

```bash
python -m src.cli build --config configs/server.example.yaml --all-parts --resume
```
