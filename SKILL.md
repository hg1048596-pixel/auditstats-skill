---
name: auditstats
description: "分析科研表格与 SQLite 数据。按原题核对字段、清洗和统计设计，计算描述量、组间或配对差异、相关、回归、区间与多重校正，交付可复核的答案、图表和代码。适合需要追溯观测、解释统计结论或核查已有结果的任务。"
---

# AuditStats · 从问题到可复核的统计答案

优先读原始任务、字典和文件，逐问给出科研人员能采用的判断、证据和限制。正式案例不得套用演示数据、同名副本或预作答案。按任务给定路径工作，运行时用真实 case_id 和原 output_contract。没有沙箱路径时替换下列路径。脚本从自身目录导入。

## 1　先确认材料和估计目标

```sh
S=/skills/weekly-skill
W=/app/work
O=/app/output
mkdir -p "$W" "$O"
cd "$W"
export MPLCONFIGDIR="$W/mpl"
cat /input/case.json
find /input -type f | sort
python -B "$S/evidence.py" /input "$W/inventory.json"
cat "$W/inventory.json"
python -B "$S/deliver.py" env
```

独立 shell 需重设变量。读实际 task.md、数据字典、附件和原文。用兼容的现有 Python。依赖不足时先做来源盘点和 SQL 核查。按原题为每一问列出估计对象、纳入条件、独立单位、分母、字段、方向、校正范围、交付键和复算方式。在计算前独立列出要检验的假设及比较数。为每问记录“原字段 → 证据位置 → 算法 → 可作出的判断”，特别标出原始 p、校正 p、阈值和等号规则。不要从观察到的结果倒推计划。

**先交可用答案。** 最终以 `$O/result.json` 和其引用文件为准。优先完成最影响结论的计算和核对，在预算内尽早落盘，再完善说明和图表。能直接使用脚本时，按下文一次写入空的最终目录。若原题要求的统计设计、文件名或契约不适配，直接在工作区写简短案例脚本，按题意将结果、脚本和依据写入最终目录。不要为适配工具改动原题。

- 有数据库就实际查询。保存 DDL、键、存储类型、NULL、题定 SQL 和查询结果。核对连接基数、前导零、复合键和逐行多重集，同源镜像只作核对，不能拼成双倍样本，也不能作为第二次检验加入校正。冲突写明位置、取舍和影响。
- 核对单位、类别、日期、合法范围、哨兵、抽样层级。同配方不同龄期可能有关联且受龄期混杂，不能按配方删记录。植物同值未必同一株。品类编号未必是连续剂量。依实际字典选择源版本。字段不清时追问，或完成可独立判断的部分并列出待确认项。
- 按原研究设计选择目标，核对组内分布、诊断、样本数和独立性。先说明理由再检验。缺失逐终点处理，区分记录和独立个体损失。合法极值保留在主分析，只有证据支持重放才折叠。配对先按完整身份匹配，差值用原始精度。详见[方法卡](METHODS.md)。

## 2　选择最短的可核验流程

|原题要求|执行路径|
|---|---|
|题定字段都能由统计证据导出|按[字段声明](ANSWERS.md)在 study.json 同时写 analyses 和 answers。用 solve 生成最终字段，免手抄。|
|还要交付文件路径、列表、定制论述|把数值、判决和定式结论交给 answers，其余用[混合模板](README.md)加 `deliver.py run`。未映射内容保留待审清单。|
|另需调整模型、特殊检验、指定图或复杂查询|先 `study.py CASE STUDY NEW`。读 index.json 和执行日志。用 adjusted.py 或自编案例程序补齐，检查后用 assemble.py 或专用构建脚本按原契约汇总。保留源码、版本和独立复算。|

把计划存入工作区。来源路径相对计划文件。多终点共享条件放 common，各自数据列必须明确。字段按原题改写。[双终点完整示例](example/roles.json)包含配对、缺失、敏感性、校正与交付。以下仅示意两个独立组中一个预定比较。

```json
{
  "common":{"source":"/input/data.csv","method":"welch","unit":"mm",
    "group":"arm","levels":["B","A"],"duplicates":"retain",
    "basis":"字典第 2 节，两组独立试件，B 减 A"},
  "analyses":{"main":{"y":"length","missing_by_field":{"length":["NA"]},"sensitivity":["iqr"]}},
  "answers":[{"run":"main","method":"welch","y":"length","unit":"mm",
    "contrast":["B","A"],"population":{"group":"arm","levels":["B","A"],"where":{},"accept":{}},
    "scope":"raw","alpha":0.05,"basis":"任务第 1 问，长度均差与点态区间",
    "fields":{"/n_B":"n:B","/delta":"estimate","/ci":"pointwise_ci","/p":"p","/interpretation":"summary"}}]
}
```

```sh
D="$W/delivery"
python -B "$S/deliver.py" solve /input/case.json "$W/study.json" "$D" --publish "$O"
cat "$O/READ_FIRST.txt" "$O/result.json"
python -B "$S/deliver.py" check "$O" --strict
```

工作目录 D 须全新，交付目录 O 须为空。用 `p` 和 `reject` 取同一范围的判决，需同时展示两种值时分别用 `p_raw`、`p_adjusted`。先看[字段例子](ANSWERS.md)。独立指标有一项无法估计时，按明确可空契约保留其余结果。执行返回 2 时先查最终目录是否有 partial.json、result.json，再查工作区 index.json，勿将失败项当成零。若原题只允许数字，明确列出缺项与原因，不虚填。

混合模板的执行命令为 `python -B "$S/deliver.py" run /input/case.json "$W/study.json" "$W/template.json" "$D" --publish "$O"`。题面有 SQLite 镜像时按[手册](README.md)在计划写 compare，另执行题定查询。自定义输出保留逐字段断言。

|目标|方法及核对重点|
|---|---|
|分布与数据质量|describe，可分组，核对有效 n、SD、分位数、偏态和形状。均值区间指定 alpha。|
|两组、多组均值|welch、welch_anova。有共同方差依据才用 pooled、anova。总体检验与预定组对分开，报告标准化效应量及精度。|
|配对变化|paired 加 pair、group 和有序 levels。按完整对解释，检查差值分布、Q-Q 图、丢对和去重后的重新匹配。|
|秩、关联和调整|mannwhitney、kruskal、spearman、pearson、ols。关联要 x、x_unit，不设 group。秩效应不直接解释成中位数差。若有 x_origin，注明截距对应的原始位置。协变量或聚类依赖见[调整模型](README.md)。|

## 3　检查读者将看到的结论

自编代码也须按实际数据生成方向、区间与结论。用独立算法复算关键量，别把本次观察到的符号、样本量、显著性或文件哈希写成统计程序的通过条件。可在副本上改变行序或一组测量值，确认结果和解释同步更新。保留原始运行与复跑命令，明确执行目录。交付前还原真实输入。

1. 用原题逐问反查答案。核对原始记录、分子分母、方向、单位、自由度、检验量、效应量和区间。按原始材料独立复算至少一个主估计和判决。多终点从 family.json 取全族 adjusted_p 和 reject，不能用单终点 p_holm。确认 α、严格小于或小于等于、比较数和检验族。判决先于舍入。点态、Bonferroni 同时区间和 Holm 判断分开解释。
2. 对照 ledger、报告和 family.md。检查诊断、单点影响和敏感性分析。注明哪些记录、分母或校正判决改变。不能因备选分析更显著而换主结果。按[图形检查](FIGURES.md)打开实际 PNG，核实单位、图注、方向、区间类型、组名、颜色和 figure.qa.json，题定编辑件附渲染预览。
3. `--strict` 返回 4 表示需要复核，查看 assessment.unverified 和 warnings。对照[问题与结论模板](REPORT.md)逐条说明证据和处理结果。未拒绝不能推出等效，统计证据不能代替实际意义或因果设计。抽样、随机化、效能及阈值只作有依据的判断。无法充分估计时写可支持范围、原因和下一项最有用的核查。partial/failed 查日志，保留可用部分，不能删掉失败的假设来缩小检验族。
4. 脚本交付可用 `python -B "$O/code/deliver.py" replay "$O" "$W/rebuilt"` 在新目录重算。自编流程可用 `python -B "$S/check.py" /input/case.json "$O/result.json"` 做基本字段核验，再用独立计算逐项检查。最后只从最终目录重读答案与引用，逐问核实字段、精度、单位和图表。保留复跑命令、依赖版本、输入快照、日志及变更依据。如有旧版先备份，避免覆盖其他文件。
