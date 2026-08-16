# Task motion JSON subset builder

该工具从指定 SQL 分片读取 `public.data` 表，只保留 `type=behavior` 的运动记录，并按 `task_id` 写成独立 JSON 文件。同时从 CSV 表关联任务、用户、模块、分类、玩法、交互方式、系列和诊断信息。

默认配置使用 `selected_sql_parts.txt` 中的前 10 个连续分片，并输出到：

```text
VR_C/dataset_outputs/motion_dataset_10_parts/
```

运行：

```bash
cd VR_C/vr_c_dataset_pipeline/motion_json_subset_builder
python3 test_motion_subset.py -v
python3 build_motion_subset.py
python3 validate_motion_subset.py
```

若目标目录是本工具生成的旧版本，可用 `--overwrite` 重建。工具只会覆盖带有匹配 `format_id` 的目录，避免误删其他数据。

成功解析的记录只保存 `data_json`，不重复保存原始 `data` 字符串；无法解析的记录会以 `data_raw` 兜底。
