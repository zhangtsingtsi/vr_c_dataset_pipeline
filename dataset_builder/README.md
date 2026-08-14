# VR_C dataset builder

配置化、流式的 VR_C Egocentric Sensorimotor Interaction Dataset 构建器。原始 CSV 与 SQL 始终只读；Parquet、日志、临时文件和项目 salt 写入独立目录。

支持 Python 3.8–3.12。服务器使用 Python 3.8 时，请安装 `requirements.txt` 中锁定的兼容版本。

## 1. 输入与输出布局

服务器推荐布局：

```text
VR_C_ROOT/
├── split_sql/
│   ├── manifest.json
│   ├── import_order.txt
│   └── ac12..._part_0001.sql ... part_0148.sql
├── DAS_Imexport_..._all_csv/
│   ├── public.tasks.csv
│   └── 其他 CSV
├── vr_c_dataset_pipeline/
│   └── dataset_builder/
├── dataset_outputs/
│   ├── pilot_0001/             # 单片验证结果
│   └── full/                   # 全量结果
└── dataset_work/
    ├── temp/
    ├── private_internal/       # project_salt；禁止提交或公开
    └── full_build.log
```

`configs/server.example.yaml` 使用 `${VR_C_ROOT}`。每次打开新 shell 或提交新作业时都需要设置这个环境变量。

## 2. 安装环境

```bash
cd /public/home/zhangqingqi/project/VR_C/vr_c_dataset_pipeline/dataset_builder

python -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pytest -q
```

如果使用已有 Conda 环境，可以把后续的 `.venv/bin/python` 换成该环境的 `python`。必须确认命令调用的是安装过依赖的同一个解释器：

```bash
python --version
python -c "import pyarrow, yaml, psutil; print(pyarrow.__version__)"
```

## 3. 设置并检查服务器路径

```bash
export VR_C_ROOT=/public/home/zhangqingqi/project/VR_C
mkdir -p "$VR_C_ROOT/dataset_outputs" "$VR_C_ROOT/dataset_work/temp"

test -f "$VR_C_ROOT/split_sql/manifest.json"
test -f "$VR_C_ROOT/split_sql/import_order.txt"
test -f "$VR_C_ROOT/DAS_Imexport_Export_5acfef7bbf4c4b2fa6f07acd5df99d74_all_csv/public.tasks.csv"
```

查看 manifest 声明的分片数量：

```bash
python -c "import json, os; p=os.path.join(os.environ['VR_C_ROOT'],'split_sql','manifest.json'); print(json.load(open(p))['part_count'])"
```

预期结果为 `148`。程序不会通过通配符猜测输入，而是以 `manifest.json` 为准。

## 4. 单分片 dry-run

从 `dataset_builder` 目录执行：

```bash
.venv/bin/python -m src.cli build \
  --config configs/server.example.yaml \
  --output-dir "$VR_C_ROOT/dataset_outputs/pilot_0001" \
  --parts 0001 \
  --dry-run
```

确认输出包含：

```json
"part_count": 1
```

此步骤只解析配置和 manifest，不读取完整 SQL，也不生成数据集。

## 5. 构建并验证单分片

```bash
.venv/bin/python -m src.cli build \
  --config configs/server.example.yaml \
  --output-dir "$VR_C_ROOT/dataset_outputs/pilot_0001" \
  --parts 0001
```

如果同一目录已有成功结果，可用 `--resume` 验证幂等跳过：

```bash
.venv/bin/python -m src.cli build \
  --config configs/server.example.yaml \
  --output-dir "$VR_C_ROOT/dataset_outputs/pilot_0001" \
  --parts 0001 \
  --resume
```

检查单片结果：

```bash
test -f "$VR_C_ROOT/dataset_outputs/pilot_0001/manifest/build_complete.json"
python -m json.tool "$VR_C_ROOT/dataset_outputs/pilot_0001/manifest/build_complete.json"
du -sh "$VR_C_ROOT/dataset_outputs/pilot_0001"
wc -l "$VR_C_ROOT/dataset_outputs/pilot_0001/logs/structured_errors.jsonl"
```

只有单片测试、schema、隐私检查和错误日志均符合预期后，才进入全量构建。

## 6. 全量 dry-run

全量输出必须使用独立的 `dataset_outputs/full`，不能与 pilot 共用目录：

```bash
.venv/bin/python -m src.cli build \
  --config configs/server.example.yaml \
  --all-parts \
  --dry-run
```

确认输出包含：

```json
"part_count": 148
```

如果之前误把单片结果写入 `dataset_outputs/full`，先进行可恢复的改名：

```bash
mv "$VR_C_ROOT/dataset_outputs/full" \
   "$VR_C_ROOT/dataset_outputs/pilot_0001"
```

不要让带有单片 `build_complete.json` 的目录成为全量输出目录，否则 `--resume` 会把它视为已完成。

## 7. 后台运行全部 SQL 分片

普通服务器可用 `nohup`；集群环境优先使用 Slurm/PBS 等作业调度器。

```bash
nohup .venv/bin/python -m src.cli build \
  --config configs/server.example.yaml \
  --all-parts \
  --resume \
  > "$VR_C_ROOT/dataset_work/full_build.log" 2>&1 &
```

记录 shell 返回的进程号，并查看运行状态：

```bash
ps -ef | grep "src.cli build"
tail -f "$VR_C_ROOT/dataset_work/full_build.log"
du -sh "$VR_C_ROOT/dataset_outputs/full" 2>/dev/null
df -h "$VR_C_ROOT"
```

当前版本按 manifest 顺序单进程流式处理 148 个分片。`workers` 配置项已保留，但尚未启用并行执行；不要根据 `workers: 8` 假设已有八进程。

## 8. 全量完成验证

只有出现以下文件才表示构建完整结束：

```bash
test -f "$VR_C_ROOT/dataset_outputs/full/manifest/build_complete.json"
```

查看摘要和错误：

```bash
python -m json.tool "$VR_C_ROOT/dataset_outputs/full/manifest/build_complete.json"
wc -l "$VR_C_ROOT/dataset_outputs/full/logs/structured_errors.jsonl"
du -sh "$VR_C_ROOT/dataset_outputs/full"
```

验证输出校验和：

```bash
(cd "$VR_C_ROOT/dataset_outputs/full" && \
  sha256sum -c manifest/checksums.sha256)
```

快速检查 Parquet 行数：

```bash
.venv/bin/python - <<'PY'
from pathlib import Path
import os
import pyarrow.parquet as pq

data = Path(os.environ["VR_C_ROOT"]) / "dataset_outputs/full/data"
for path in sorted(data.glob("*.parquet")):
    print(path.name, pq.ParquetFile(path).metadata.num_rows)
PY
```

重点核对：SQL 类型计数守恒、episode 数量、完整/边界状态、behavior/mission/environment 覆盖率、CSV 连接率、A/B/C/D 分布、错误数量和隐私报告。

## 9. 中断与 resume 限制

当前 `--resume` 是完成级保护：

- 若 `build_complete.json` 已存在，重复运行会安全跳过，避免重复写入。
- 若程序在全量构建中途退出，当前版本不能从具体分片断点继续。
- 中断后的非空 `dataset_outputs/full` 会阻止直接重跑，以免混合新旧结果。

保留中断结果用于排错，然后重新开始：

```bash
mv "$VR_C_ROOT/dataset_outputs/full" \
   "$VR_C_ROOT/dataset_outputs/full_interrupted"

.venv/bin/python -m src.cli build \
  --config configs/server.example.yaml \
  --all-parts
```

`--overwrite` 会删除配置指定的现有输出后重建，只有确认目标路径准确且旧结果不再需要时才能使用。正式长任务建议在稳定的调度作业中一次完成；逐分片 checkpoint/resume 和真正的多进程处理仍是下一阶段改进项。

## 10. Salt 与隐私

首次运行会在以下位置生成项目 salt：

```text
${VR_C_ROOT}/dataset_work/private_internal/project_salt
```

不要将它加入 Git、日志或公开数据集。同一个 salt 保证多次构建得到稳定的 `subject_<hash>`、`episode_<hash>`、`device_<hash>` 和 `taskset_<hash>`。丢失或更换 salt 后，新的伪匿名 ID 将无法与旧版本对应。

## 11. 本地开发

本地只允许显式选择少量分片：

```bash
.venv/bin/python -m src.cli build \
  --config configs/local_pilot.yaml \
  --parts 0001 \
  --dry-run
```

不要在本机使用 `--all-parts`。
