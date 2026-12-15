# AuditStats 2.0 · 可复核的科研统计

run.py 处理单个终点，study.py 编排多个终点并可跨指标校正。把输入、统计计划、逐条去留、估计、图形和重跑工具放在同一目录。适合小到中型的平面观测表、单表 SQLite 和同源镜像核对。多表连接、多层随机效应、复杂抽样等可按 [SKILL.md](SKILL.md) 编排，需另写案例代码；本工具不做实验设计、样本量估算或论文代写。

## 离线运行与依赖

复制整个目录，Agent 读 SKILL.md。脚本以自身位置导入模块，无服务、密钥、网络或作者机器路径依赖。运行环境已有科学 Python 时直接使用。开发实测 CPython 3.12.16、NumPy 2.5.5、SciPy 1.18.1、Matplotlib 3.11.2；另一组已测版本为 NumPy 1.26.4、SciPy 1.12.0、Matplotlib 3.8.4。requirements.txt 的版本范围供兼容安装，复现特定运行以 stats.json 的版本为准。仅盘点与核验使用 Python 标准库。空白环境可在准备阶段执行：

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

## 多终点与跨指标校正

[配对示例](example/paired.csv) 为合成的零件测量。架号 rack 与零件号 part 合起来标识独立零件，stage 是测量阶段。深度和宽度单位均为 mm。宽度 NA 仅影响宽度。两个预定双侧均差均为 post 减 pre。

```sh
python -B study.py example/paired_case.json example/study.json parts
python -B assemble.py parts/case.json example/paired_template.json parts/result.json
python -B check.py parts/case.json parts/result.json
python -B parts/code/study.py parts/case.json parts/replay.json parts-replay
```

**示例验算**：深度计 6 对，差为 1、2、1、0、1、6，均差 11/6 mm，B 架 03 的差值仅在敏感性分析中移除。宽度计 5 对，差为 −1、1、0、−2、1，均差 −0.2 mm。先用原始配对 t 结果，再将两个 p 统一校正。小样本和异常点影响精度，示例只用于检查流程。

- study.json 的 common 是公共计划，analyses 以目录名映射到各自覆盖项，**同名键整个替换**，不递归合并。case_id 来自原 case。相对输入路径基于 study.json。输出至全新目录，保留 code、case.json、study.json、index.json、execution.log 和各项产物。任务输入、字典、授权使用的其它附件须另行保存或定位。
- 预先声明一个跨终点 family，members 为假设名到 `目录#/contrasts/序号`、`目录#/omnibus` 或 `目录#/association` 的映射，序号从 0 起。只用原始 p。方法 holm、bonferroni 控制族错误率，bh 控制适用依赖条件下的 FDR。不要因未显著或运行失败缩小检验族。α 默认 0.05，各成员保持同一水平。需另建族时用 `python -B family.py SPEC.json parts/family.json` 指定完整 spec（含 case_id），每个族放在各自有证据目录的根下，保留每个版本。
- family.md 与 family.csv 并列展示各成员的原始 p、跨终点调整 p、决策和适用区间。family.json 的 results 包括源路径和摘要、实际 m 对应的校正 p、拒绝决策，t 对比和斜率还给出点态及 Bonferroni 区间。即使选择 Holm，后者也只是保守同时区间。仅在可计算全部指定假设时生成本族结果。某一分析失败，仍保留其他可用输出，index 标注 partial，不能把缺项当 p=1 或直接漏报。
- 报告、检查与组装采用同源结果。每次阅读 issues 和 warnings，逐条记录警示、证据定位、处理决定和影响，保留不可判定项。不能用运行状态替代科研结论。

## 调整模型

仅在任务要求协变量或簇相关处理且模型适用时使用。输入为已验证的单终点运行目录，其 clean.csv 先按字典形成完整模型分析集。若协变量缺失，程序拒绝静默删行；应在上游编写带账本的预处理，并保存分析集变化。没有组别问题时可用 describe 生成分析集。供审计的模型说明示例如下，字段均需替换。

```json
{
  "case_id":"replace-with-actual-id",
  "terms":{"age_days":"days","water":"kg/m3"},
  "cov":"cluster",
  "cluster":["batch"],
  "basis":"按字典的独立批次聚类，预定协变量均作为数值量，解释条件关联"
}
```

```sh
python -B adjusted.py analysis/main model.json adjusted-run
```

terms 按原表列名给出已统一的数值预测量和单位，响应取 clean 的 y。只读未转换的 raw. 预测列，严禁把 ID、分组数字编码当连续自变量。分类哑变量、非线性项、交互或量纲转换需显式创建并说明参照。对簇 ID 使用一列或复合列。classical、HC3 模式须去掉 cluster 字段。输出 adjusted.json、influence.csv、模型计划、脚本、环境、校验摘要。复跑需保留父分析目录，使用其同一版本并核对 source_manifest。按任务另画多元残差、调整效应和影响点图，勿拿未调整图代替。

模型使用含截距的 QR 最小二乘，数值标准化后反变换系数和协方差。报告原始单位斜率、SE、双侧 t、df、p、区间、标准化斜率、VIF、R²、调整 R² 与残差摘要。普通协方差依赖独立同方差；HC3 用残差除以 1−杠杆值后构成稳健协方差，仍要求独立观测。单维聚类按簇合并得分，采用 CR1 系数 G/(G−1) × (n−1)/(n−k) 和 G−1 自由度，G 为独立簇数，k 含截距。稳健 t 为近似推断，少簇尤其谨慎。簇稳健仅改变不确定性，不能消除混杂、选择偏差、非线性或改变各观测等权的估计目标。Cook 距离为普通最小二乘逐条影响诊断，不能据此自动删行。非截距系数作为一族另给 Holm p；原始区间仍是点态。秩亏、近完全拟合和不可辨认的方差应查原因，勿偷偷增删项。

## 结果组装

`assemble.py` 接收原 case、按其契约写的模板和目标 result.json。模板与目标结构相同，`{"$from":"demo/stats.json#/contrasts/0/ci"}` 从结果目录内的文件提取完整节点，`#` 后为 JSON Pointer（键中的 / 写 ~1，~ 写 ~0）。另有两类绑定。`{"$file":"demo/figure.png"}` 检查输出目录内非空文件并返回路径。`{"$text":["差值 ",{"$from":"demo/stats.json#/contrasts/0/mean_diff","digits":4}," mm"]}` 生成动态句子，digits 为浮点有效数字。原值需作数值交付时使用 $from，不要先格式化。其余内容原样保留。脚本补入 case_id，对 stats.json、profile.json、plan.json、findings.json 和 sensitivity.json 先验证整个运行目录的摘要和数值恒等式，再核对案例与状态，校验常见契约后原子替换结果，另写 result.sources.json 记录各目标路径、证据路径和哈希。family.json 首次绑定会重算，需科学 Python。附带来源表时 check.py 还核对结果和已绑定文件的摘要。自编 JSON 或文字的语义、判断与手工路径仍须逐项审核。review 仍需人工解释，partial 需按原契约另行编码。示例契约只说明接口，正式案例不得沿用示例字段或结论。

## 计划字典

|键|含义与约束|
|---|---|
|source、y、unit、basis、method、duplicates|必填。文件路径、结局列名、统一单位、可追溯的决策依据、方法、全行重复策略 retain/collapse。source 相对计划位置或绝对路径|
|case_id、table、encoding、delimiter|原案例标识。SQLite 输入必须指明 table；否则读带表头的 UTF-8 CSV（容 BOM），.tsv 默认制表符，可覆盖编码与单字符分隔符|
|group、levels、contrasts|分组列，顺序为**字符串**数组；指定后排除范围外的组并记账。不指定按字符串排序。默认任意两两第一减第二，可用 `[["B","A"]]` 限定；多组 `[]` 只做总体检验|
|key、pair|唯一记录字段数组；非空键有不同内容则全隔离。声明唯一键又要保留相同键的完整重放时，停止推断并要求确认。配对方向只用 levels 指定，paired 必填 pair（ID 列或有序复合列数组）、group 和两个 levels，记录键一般包含 ID 与条件。每个 ID 每条件需恰有一条合格观测，否则整对排除|
|missing、unit_column、factors|额外缺失码字符串数组，全表适用，去首尾空白后精确比对；不要把 ID 合法值列入。优先用 missing_by_field。混合单位指定单位列及乘法表如 `{"mm":1,"cm":10}`，未知隔离。偏移、对数或复杂换算另写脚本|
|where、accept|对象，列名对应允许字符串数组，各条件取交集。where 先限定范围，范围外记 outside_scope；accept 在范围内冲突键隔离后按质量标识筛选，失败记 failed_qc。两者不能互换|
|missing_by_field、bounds、censor_prefixes|例如 {"reading":["-999"]} 仅在 reading 判缺失；x/y 的数值缺失码按十进制等值，ID 按文本。bounds 如 {"reading":[0,null]} 在换算后含边界，null 表示单侧不限；censor_prefixes 如 {"reading":["<"]} 记为删失并隔离，不作替代，删失模型需另算|
|title、labels、threshold|图题、级别到显示标签的映射、均差实际界值对象如 {"absolute":0.5,"source":"题目第2段"}。仅对 t 对比使用同单位正值，不自动作等效性推断。图内深蓝菱形是对比估计，浅色带是给定界值范围，橙色点是 IQR 标记|
|x、x_unit|关联分析的数值预测列与单位。ols/pearson 输出同一简单线性拟合及 Pearson 相关，spearman 输出秩相关|
|alpha、seed、B|默认 0.05、1729、2000。B 为 200–50000 的整数，固定随机数种子；区间类型见 [方法卡](METHODS.md)|
|sensitivity|可选数组 ["iqr","collapse"]，分别排除主分析已标记的 IQR 极值或已保留的完整重放。每次仅改变一个条件，配对整对处理，结果在 sensitivity.json。配对可另选 difference_iqr，按配对差而非两侧边际值标记。仅作探索，不自动影响主分析|
|compare|镜像数据库对象，必填 path、table。可给 map（来源列→库列，一一映射）与 numeric（按数值比较的**来源列**数组）。不填 map 默认同名全列。不填 numeric 保持文本表示。规范化只合并零长度空串与 NULL、指定数值列的等值十进制，保留重复次数；仅比较投影范围。源中的哨兵保留原义，不等同于未经确认的空值|

## 输出、核验与恢复

- `source.*`、可选 `mirror.*` 为输入字节副本。`profile.json` 给出分列缺失、不同值、可解析数值、范围和常见值。`stats.json` 含源哈希、SQL、结构、比较、方法、环境、流向、描述与适用推断、警告。记录号从 1 起，不含表头，按解析后的数据记录或快照查询返回次序计，非物理行号或永久主键。镜像表支持时另给实际 rowid，缺少 rowid 时用查询顺序及返回示例定位。原始字段在 ledger/clean 的 raw. 前缀列；SQLite NULL 与空串需回查快照区分。不要让表格软件自动转换 ID。
- `ledger.csv` 每条一行；reasons 可重叠，first_reason 互斥。`clean.csv` 只保留 used 标真者；y 为统一量纲数值；flag_iqr 只标记。`figure.svg` 可编辑，`figure.png` 用于查看。图中置信区间为点态；小样本和假设不符时需标注。多于 10 个对比或无对比时分组图显示边际均值而非差值。检查字体，缺字时使用有明确定义的短英文轴名并附中文映射。
- summary.csv、report.md 和 findings.json 提供概要、带定位的文字与可绑定的统计结论。配对另有 pairs.csv，每行保留两个源序号。diagnostics.png 和 SVG 用于检查组内、差值或残差分布，常量、小样本、过多组等情形需自行补图或记录不可用原因。
- audit.sql 与 audit.csv 为对已处理账本的独立 SQLite 汇总，核对逐组计数、均值和极值；source_raw 或 mirror_raw 的 .sql 和 .csv 为真实原库分组、单位、存储类型、计数和数值存储均值；尚含哨兵与疑似重放，不能替代清洗结果。后缀 _counts 的 SQL 和 CSV 单列原始行数、非 NULL 数与非空白数。按题意另行执行专门查询。
- `sha256.json` 记录文件摘要。`plan.json` 路径已改为本地快照；目录内代码按示例 replay 命令直接复跑至新目录。运行环境不同、源路径和图形元数据可能变化；比较统计字段和纳入记录，勿用全文件字节相同代替数值核查。检查器比较容差相对 1e−8、绝对 1e−10，题面更严时按题面。
- computed 仅代表计算完成；review 须查 issues/warnings。不适用的统计量用 null 或省略并给理由。partial/failed 返回码 2，检查 error.log 与现有证据。目录已存在时拒绝覆盖。数据库打不开时保留错误并在主源可信时继续；不能证明二者一致。输入须为静态文件；有活动日志时先获取一致备份。内存处理全表，超大数据需改分块和外部聚合，不能默默截断。
- 恢复顺序：核对路径/编码/列 → 字典与版本 → 唯一键与单位 → 组数、样本量与方差 → 软件版本。更正留下新计划、原因、前后结果及主版本索引。使用 `check.py CASE.json RESULT.json` 只做 case_id、常见契约字段和基础类型检查；不能替代正式验证器。

## 可选的开发验证

`python -B validate_optional.py` 只在本地自查时使用，正式运行不要加载。除常规依赖外需 scikit-learn（实测 1.10.0）、statsmodels（实测 0.15.0）；可用 `python -m pip install scikit-learn statsmodels` 安装。用固定种子生成 50 个异方差设计，另将 40 组设计在经典、HC3、聚类三种协方差下合计 120 次拟合与 statsmodels 核对（系数、SE、t、p、CI 和 Cook 距离），核对 40 个 BH 检验族，并对 scikit-learn 随包提供的 Iris、Wine 和 Diabetes 做单列集成检查，不下载数据，不持久化测试结果。数据说明与原出处见各加载器返回对象的 DESCR。不要将这些副本当作正式输入。

使用同一组可选依赖运行 `python -B compare_optional.py local-control`，会在新目录生成一个受控导出扰动、保留两种流程和独立参考的数值输出。普通流程只执行全行去重、数字解析、行数对照和线性拟合；增强流程同时按字典识别哨兵并核对多重集。输入与变量完全相同。数据来自 sklearn 自带 Diabetes，固定选择第一个输入列和目标列，只用于测试导出规则。原始序号从 0 开始，每 17 条将响应改为 -999，每 13 条追加一次重放；倒序镜像的第二条改成第一条内容。参考结果从扰动前按预定损失位置直接构造。此实验衡量特定规则的增量，不代表基础 Agent 表现，也不用于领域推断。

## 独立复核 SQL 示例

仅在示例字段适用时使用，标识符要改成实际白名单字段。对原库先盘点 DDL、PRAGMA table_info、重复键与 NULL，保留原查询；再在工作副本将 clean.csv 的 y 以 REAL 导入，独立核算有效 n 与均值。区分 COUNT(*) 和 COUNT(y)。不要让 SQLite AVG 把非法文本当 0。

```sql
SELECT "group", COUNT(*) AS n_rows, COUNT(y) AS n_y, AVG(y) AS avg_y,
       MIN(y) AS lo, MAX(y) AS hi
FROM clean GROUP BY "group" ORDER BY "group";
```

维护：变更字段或规则时同步更新示例、selftest.py、方法卡与版本；提交问题时只附去标识化最小复现、版本、期望值与实际差异。
