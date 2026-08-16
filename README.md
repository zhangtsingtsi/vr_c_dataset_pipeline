# VR_C data engineering pipeline

此目录只管理代码、测试、配置模板和文档。原始数据与生成数据不进入 Git。

```text
vr_c_dataset_pipeline/
├── sql_splitter/       # PostgreSQL dump 安全分片工具
├── dataset_builder/    # sensorimotor Parquet 数据集构建器
├── motion_json_subset_builder/ # 按 task_id 生成运动 JSON 小数据集
└── runtime/            # 本地运行状态；被 Git 忽略
```

VR_C 根目录中的数据布局：

```text
VR_C/
├── ac12..._all.sql                 # 原始 SQL，只读
├── split_sql/                      # 148 个 SQL 分片及 manifest
├── DAS_Imexport_..._all_csv/       # 原始 CSV，只读
├── ZIP/                            # 原始压缩备份
├── DATASET_DESCRIPTION*.md         # 原始数据说明
├── RAW_DATA_FIELD_DICTIONARY.md
└── vr_c_dataset_pipeline/          # 建议在此目录初始化 Git
```

建议：

```bash
cd vr_c_dataset_pipeline
git init
git add .
git status
```

分别参阅 `sql_splitter/README.md` 与 `dataset_builder/README.md`。

服务器数据集构建的完整顺序为：安装依赖、设置 `VR_C_ROOT`、单片 dry-run、单片构建验证、全量 dry-run、后台全量构建、校验和与 Parquet 验收。所有命令和中断处理说明见 `dataset_builder/README.md`。
