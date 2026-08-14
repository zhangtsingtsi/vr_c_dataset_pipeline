# PostgreSQL 大型 SQL 文件安全拆分工具

`split_postgresql_dump.py` 用于把大型 PostgreSQL SQL 文件按完整语句边界拆成适合 VS Code 打开的较小文件。脚本只使用 Python 标准库，兼容 macOS Python 3.10 及以上版本。

## 为什么不能使用 `split -b`

`split -b 80m` 或一次读取固定 80 MiB 会在任意字节处切开文件，可能破坏 INSERT、JSON、Base64、字符串或多字节 UTF-8 数据。此工具以二进制方式流式扫描 SQL，只有在字符串、双引号、美元引用和注释之外遇到分号时，才确认一条语句结束。原始字节不会被解码后重写、格式化或改变换行。

扫描器处理单引号及 `''` 转义、`E'...'` 反斜杠转义、双引号、`--` 注释、可嵌套 `/* ... */` 注释、`$$...$$` 和 `$tag$...$tag$`。当前语句存入 8 MiB 内存阈值的 `SpooledTemporaryFile`；超出后自动转到磁盘，因此单条异常超长语句不会造成内存暴涨。

## 推荐流程

先检查文件结构，不生成拆分文件：

```bash
python3 sql_splitter/split_postgresql_dump.py \
  ac12ca9e80fa482d899e6117712471a6_all.sql \
  --inspect-only
```

检查会完整流式读取文件，展示最多五条语句、每条最多 200 字节的预览，并报告语句类型、INSERT 数量、目标表、观察到的 `type` 值、最大/平均语句大小以及末尾是否不完整。很长的 environment 数据不会完整输出。

正式拆分并校验：

```bash
python3 sql_splitter/split_postgresql_dump.py \
  ac12ca9e80fa482d899e6117712471a6_all.sql \
  --output-dir ./split_sql \
  --max-size-mib 80 \
  --verify
```

最简命令为：

```bash
python3 sql_splitter/split_postgresql_dump.py ac12ca9e80fa482d899e6117712471a6_all.sql
```

默认输出目录为 `<输入文件名去后缀>_parts`，默认前缀为输入文件名去掉 `.sql`，默认 part 目标上限为 80 MiB。

## 命令行参数

```text
input_file             输入 SQL 文件；省略时使用题定文件名
--output-dir DIR       输出目录
--max-size-mib N       part 目标上限，默认 80 MiB
--prefix PREFIX        输出文件名前缀
--overwrite            清理同前缀的旧 part、manifest 和 import_order 后重新生成
--verify               拆分后做大小、SHA-256、空文件、边界和临时文件检查
--progress-mib N       每处理 N MiB 输出进度，默认 256
--buffer-size-mib N    读取与复制缓冲区，默认 4
--force-low-space      可用空间低于建议值时仍继续
--inspect-only         只检查，不拆分
```

脚本启动时检查输出磁盘空间。建议至少保留“输入文件大小 + 1 GiB”；不足时默认停止。`--force-low-space` 仅绕过预检查，写满磁盘时仍会安全报错。

## 输出文件

```text
<prefix>_part_0001.sql
<prefix>_part_0002.sql
...
manifest.json
import_order.txt
```

写入中的文件使用 `.sql.part` 后缀；正常完成并 `fsync` 后才原子重命名为 `.sql`。普通 part 不超过目标大小。若单条语句自身超过上限，它会单独保留在一个 oversized part 中，绝不从中间切开；终端和 manifest 都会记录警告。

`manifest.json` 记录源路径、大小、时间、语句数、各 part 的输入字节/行号范围和 oversized 状态。使用 `--verify` 时还记录源文件、各 part、组合 part 的 SHA-256 和验证结果。可用以下方式查看：

```bash
python3 -m json.tool ./ac12ca9e80fa482d899e6117712471a6_all_parts/manifest.json
less ./ac12ca9e80fa482d899e6117712471a6_all_parts/ac12ca9e80fa482d899e6117712471a6_all_part_0001.sql
```

## 校验含义

`--verify` 分别流式计算原文件 SHA-256 和按文件名/manifest 顺序连接所有 part 后的 SHA-256，同时比较总字节数、检查空 part、遗留 `.part` 文件和所有非最后 part 的 SQL 边界。成功表示按顺序连接输出能逐字节还原输入。

若末尾有未完成的 INSERT、未闭合字符串、美元引用或多行注释，脚本仍把剩余字节原样写进最后一个 part，让大小和 SHA-256 校验通过；manifest 的 `trailing_incomplete_statement`、起始行、起始字节和 `unclosed_construct` 会指出问题，程序返回状态码 2。不要把“字节校验通过”理解为这段 SQL 可以执行。

判断末尾是否不完整，可先运行 `--inspect-only`，或查看：

```bash
python3 -m json.tool ./sql_parts/manifest.json | less
```

重点检查 `trailing_incomplete_statement`、`trailing_incomplete_start_line` 和 `unclosed_construct`。

## 按顺序导入 PostgreSQL

```bash
while IFS= read -r file; do
  psql \
    -U username \
    -d database_name \
    -v ON_ERROR_STOP=1 \
    -f "./sql_parts/$file" || exit 1
done < ./sql_parts/import_order.txt
```

输出保持原 SQL 顺序。若原文件只有 INSERT，而目标库没有 `"public"."data"` 表，必须先恢复表结构；若已有相同主键，重新导入可能冲突。导入前还应确认数据库编码、用户权限和可用空间。`-v ON_ERROR_STOP=1` 会在首个 SQL 错误处停止。

## 中断、重试与安全删除

按 Ctrl+C 时，已经完成的 `.sql` 文件会保留，当前未完成的 `.sql.part` 和语句临时文件会清理，进程以非零状态退出。当前版本不从中断点续传；确认磁盘空间后，使用同一个输出目录加 `--overwrite` 从头安全重建：

```bash
python3 sql_splitter/split_postgresql_dump.py input.sql --output-dir ./sql_parts --overwrite --verify
```

`--overwrite` 只删除该前缀的 `*_part_*.sql`/`.sql.part` 和本工具的两个元数据文件，不会删除输出目录中的其他文件。若要手工删除，请先核对绝对路径和 manifest，再删除明确的输出目录；不要对不确定路径执行递归删除。

## 已知限制

- 这是轻量级边界扫描器，不是完整 PostgreSQL 语法解析器；它面向普通 dump/INSERT 文件。
- 反斜杠字符串转义仅按明确的 PostgreSQL `E'...'` 形式识别；普通字符串按标准 PostgreSQL `standard_conforming_strings` 语义处理。
- `--inspect-only` 的表名和 `type` 字段统计使用前 64 KiB 的轻量模式识别；这不影响拆分正确性。非常规 INSERT 列顺序可能使 `type` 显示为未观察到。
- 每个 part 都是原始字节片段，不会自动添加事务、建表语句或会话设置。
- 只有完整分号结束的 SQL 才可视为可独立执行；最后一个 part 可能按安全策略包含被明确标记的原始不完整尾部。

## 开发验证

```bash
PYTHONPATH=sql_splitter python3 -m unittest discover -s sql_splitter/tests -v
python3 -m py_compile sql_splitter/split_postgresql_dump.py
python3 -m py_compile sql_splitter/tests/test_split_postgresql_dump.py
```
