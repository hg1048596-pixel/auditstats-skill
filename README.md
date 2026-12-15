# AuditStats 1.0 · 可复核的科研统计

一次运行分析一个终点和一个预先确定的比较族。把输入、统计计划、逐条去留、估计、图形和重跑工具放在同一目录。适合小到中型的平面观测表、单表 SQLite 和同源镜像核对。多表、多层模型、复杂抽样等可按 [SKILL.md](SKILL.md) 编排，需另写案例代码；本工具不做实验设计、样本量估算或论文代写。

## 离线运行与依赖

复制整个目录，Agent 读 SKILL.md。脚本以自身位置导入模块，无服务、密钥、网络或作者机器路径依赖。运行环境已有科学 Python 时直接使用。开发实测 CPython 3.12.16、NumPy 2.5.5、SciPy 1.18.1、Matplotlib 3.11.2；以下版本范围供兼容安装，复现特定运行以 stats.json 的版本为准。仅盘点与核验使用 Python 标准库。空白环境可在准备阶段执行：

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
```

第三方包来自 PyPI，分别用于数组/分位数、统计分布与检验、离线图形。SQLite 使用 Python sqlite3。正式运行先查环境清单，不依赖在线安装。源码、示例与规则均为本项目编写，正式数据由任务提供。

## 最小可复跑示例（合成，非正式答案）

在本目录运行，输出目录须尚不存在。示例字典：specimen 为唯一试件编号，arm 为独立组 A/B，value 为长度 mm，NA 表示未读数；最后一行已确认是导出重放。比较 B−A 的均值，不把缺失当 0。

```sh
python -B evidence.py example inventory.json
python -B run.py example/plan.json demo
python -B check.py demo
python -B assemble.py example/case.json example/template.json result.json
python -B check.py example/case.json result.json
python -B demo/run.py demo/plan.json replay
python -B demo/check.py replay
python -B selftest.py
```

输入见 [测量表](example/measure.csv) 和 [分析计划](example/plan.json)。**示意输出**：14 条原始记录，1 条重复、1 条缺失，纳入 12，A、B 各 6。A 均值 10.5，B 均值 13.5，两组样本方差均 3.5。均值差 3.00 mm，95% CI [0.59, 5.41] mm，Welch t(10)=2.777，双侧 p=0.01954，Hedges g≈1.480。样本支持 B 组平均长度更大；未给实际重要性阈值，B 组缺失和小样本限制外推。手算 SE=√(7/6)，df=10。将重放行误当独立试件会改变 A 的均值和精度。

## 结果组装

`assemble.py` 接收原 case、按其契约写的模板和目标 result.json。模板与目标结构相同，`{"$from":"demo/stats.json#/contrasts/0/ci"}` 从结果目录内的文件提取完整节点，`#` 后为 JSON Pointer（键中的 / 写 ~1，~ 写 ~0）。非指针内容原样保留。脚本补入 case_id，对 stats.json、profile.json、plan.json 和 sensitivity.json 先验证整个运行目录的摘要和数值恒等式，再核对案例与状态，校验常见契约后原子替换结果，另写 result.sources.json 记录各目标路径、证据路径和哈希。review 仍需人工解释，partial 需按原契约另行编码。示例契约只说明接口，正式案例不得沿用示例字段或结论。

## 计划字典

|键|含义与约束|
|---|---|
|source、y、unit、basis、method、duplicates|必填。文件路径、结局列名、统一单位、可追溯的决策依据、方法、全行重复策略 retain/collapse。source 相对计划位置或绝对路径|
|case_id、table、encoding、delimiter|原案例标识。SQLite 输入必须指明 table；否则读带表头的 UTF-8 CSV（容 BOM），.tsv 默认制表符，可覆盖编码与单字符分隔符|
|group、levels、contrasts|分组列，顺序为**字符串**数组；指定后排除范围外的组并记账。不指定按字符串排序。默认任意两两第一减第二，可用 `[["B","A"]]` 限定；多组 `[]` 只做总体检验|
|key、pair|唯一记录字段数组；非空键有不同内容则全隔离。声明唯一键又要保留相同键的完整重放时，停止推断并要求确认。配对方向只用 levels 指定，paired 必填 pair（匹配 ID 列）、group 和两个 levels，记录键一般包含 ID 与条件。每个 ID 每条件需恰有一条合格观测，否则整对排除|
|missing、unit_column、factors|额外缺失码字符串数组，全表适用，去首尾空白后精确比对；不要把 ID 合法值列入。字段专属哨兵先按字典写转换脚本。混合单位指定单位列及乘法表如 `{"mm":1,"cm":10}`，未知隔离。偏移、对数或复杂换算另写脚本|
|x、x_unit|关联分析的数值预测列与单位。ols/pearson 输出同一简单线性拟合及 Pearson 相关，spearman 输出秩相关|
|alpha、seed、B|默认 0.05、1729、2000。B 为 200–50000 的整数，固定随机数种子；区间类型见 [方法卡](METHODS.md)|
|sensitivity|可选数组 ["iqr","collapse"]，分别排除主分析已标记的 IQR 极值或已保留的完整重放。每次仅改变一个条件，配对整对处理，结果在 sensitivity.json。仅作探索，不自动影响主分析|
|compare|镜像数据库对象，必填 path、table。可给 map（来源列→库列，一一映射）与 numeric（按数值比较的**来源列**数组）。不填 map 默认同名全列。不填 numeric 保持文本表示。规范化只合并空白与 NULL、指定数值列的等值十进制，保留重复次数；仅比较投影范围。源中的哨兵保留原义，不等同于未经确认的空值|

## 输出、核验与恢复

- `source.*`、可选 `mirror.*` 为输入字节副本。`profile.json` 给出分列缺失、不同值、可解析数值、范围和常见值。`stats.json` 含源哈希、SQL、结构、比较、方法、环境、流向、描述与适用推断、警告。记录号从 1 起，不含表头，按解析后的数据记录或快照查询返回次序计，非物理行号或永久主键。原始字段在 ledger/clean 的 raw. 前缀列；SQLite NULL 与空串需回查快照区分。不要让表格软件自动转换 ID。
- `ledger.csv` 每条一行；reasons 可重叠，first_reason 互斥。`clean.csv` 只保留 used 标真者；y 为统一量纲数值；flag_iqr 只标记。`figure.svg` 可编辑，`figure.png` 用于查看。图中置信区间为点态；小样本和假设不符时需标注。多于 10 个对比或无对比时分组图显示边际均值而非差值。检查字体，缺字时使用有明确定义的短英文轴名并附中文映射。
- audit.sql 与 audit.csv 为对已处理账本的独立 SQLite 汇总，核对逐组计数、均值和极值；source_raw 或 mirror_raw 的 .sql 和 .csv 为真实原库分组、单位、存储类型、计数和数值存储均值；尚含哨兵与疑似重放，不能替代清洗结果。按题意另行执行专门查询。
- `sha256.json` 记录文件摘要。`plan.json` 路径已改为本地快照；目录内代码按示例 replay 命令直接复跑至新目录。运行环境不同、源路径和图形元数据可能变化；比较统计字段和纳入记录，勿用全文件字节相同代替数值核查。检查器比较容差相对 1e−8、绝对 1e−10，题面更严时按题面。
- computed 仅代表计算完成；review 须查 issues/warnings。不适用的统计量用 null 或省略并给理由。partial/failed 返回码 2，检查 error.log 与现有证据。目录已存在时拒绝覆盖。数据库打不开时保留错误并在主源可信时继续；不能证明二者一致。输入须为静态文件；有活动日志时先获取一致备份。内存处理全表，超大数据需改分块和外部聚合，不能默默截断。
- 恢复顺序：核对路径/编码/列 → 字典与版本 → 唯一键与单位 → 组数、样本量与方差 → 软件版本。更正留下新计划、原因、前后结果及主版本索引。使用 `check.py CASE.json RESULT.json` 只做 case_id、常见契约字段和基础类型检查；不能替代正式验证器。

## 可选的开发验证

`python -B validate_optional.py` 只在本地自查时使用，正式运行不要加载。除常规依赖外需 scikit-learn（实测 1.10.0）、statsmodels（实测 0.15.0）；可用 `python -m pip install scikit-learn statsmodels` 安装。用固定种子生成 50 个异方差设计，并对 scikit-learn 随包提供的 Iris、Wine 和 Diabetes 做单列集成检查，不下载数据，不持久化测试结果。数据说明与原出处见各加载器返回对象的 DESCR。不要将这些副本当作正式输入。

## 独立复核 SQL 示例

仅在示例字段适用时使用，标识符要改成实际白名单字段。对原库先盘点 DDL、PRAGMA table_info、重复键与 NULL，保留原查询；再在工作副本将 clean.csv 的 y 以 REAL 导入，独立核算有效 n 与均值。区分 COUNT(*) 和 COUNT(y)。不要让 SQLite AVG 把非法文本当 0。

```sql
SELECT "group", COUNT(*) AS n_rows, COUNT(y) AS n_y, AVG(y) AS avg_y,
       MIN(y) AS lo, MAX(y) AS hi
FROM clean GROUP BY "group" ORDER BY "group";
```

维护：变更字段或规则时同步更新示例、selftest.py、方法卡与版本；提交问题时只附去标识化最小复现、版本、期望值与实际差异。
