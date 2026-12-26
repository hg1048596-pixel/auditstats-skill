# 从预先声明的问题生成答案

在读原始题目时就写下每个关键字段代表什么。若原始问题有歧义，保留待确认项，先完成其余部分。不要从计算结果或变量名推断研究问题。下例可在 Skill 根目录离线执行，输入为 [合成任务](example/roles_case.json)、[预定计划](example/roles.json) 和 [配对读数](example/paired.csv)。

```sh
python -B deliver.py solve example/roles_case.json example/roles.json parts-answer
python -B parts-answer/code/deliver.py replay parts-answer parts-rebuilt
```

示例应有深度 6 对、宽度 5 对。两个维度分别计算 post 减 pre，最终同时对两项做 Holm 校正。深度有一个需核实的变化，不能静默删除。应查阅 result.json、result.sources.json、family.md 和各目录的 report.md。保留人工确认的设计限制。

## 写一条声明

solve 和 run 自动生成 READ_FIRST.txt，集中显示任务问题、复核原因、分组纳入数与原始数、实际分析范围和字段来源。check 从证据重新生成并逐字核对。即便题目只接受数字，也先读这份说明，按原要求交付 result.json，不向答卷添加额外字段。

分组字段 group 和取哪些组 levels 是两个条件。分组分析请按要求在 population 中列出所有 levels，顺序与计划一致。若分组名单实际排除了记录而声明未明确名单，审核会标明排除的条数。检查是指定子集还是全体，不能用子集的均值回答总体问题。

从原始问题独立抄录人群限制。例 `"population":{"where":{"site":["North","East"]},"group":"arm","accept":{}}`。分析计划也要明示相应条件。两边不符则停止交付，筛选条件的允许值不区分顺序。若计划中存在 where 或 accept 而问题未独立声明该项，保留答案并标为待复核。空对象表示该项没有过滤。还可核对 levels、pair、key、x_unit、observation_unit、duplicates。result.sources.json 中 population 给出实际口径，population_checks 仅列出已独立声明并匹配的项目。不能将核对结果当作原题理解正确的证明。

在 study.json 顶层新增 `answers` 数组。每个元素对准一个估计目标。下面仅示意第一项，另一项仍须在 `analyses` 和 `family.members` 声明，详见可运行示例。

```json
{
  "run":"depth", "y":"depth", "method":"paired", "unit":"mm",
  "contrast":["post","pre"], "scope":"family", "alpha":0.05,
  "adjust":"holm", "m":2, "basis":"题目第 1 问，深度配对变化，事后减事前，两个终点统一校正",
  "fields":{"/depth/n_pairs":"pairs","/depth/change":"estimate",
    "/depth/p_holm":"p_adjusted","/depth/reject":"reject","/depth/summary":"summary"}
}
```

- `basis` 写原题位置和依据。`run` 指向 analyses 的键。独立填入原始字段名 `y`、分析方法 `method`、响应单位 `unit`。程序核对声明与运行证据。还要从原题复查题意、分析人群、缺失规则和抽样单位。若一开始声明与题意同时写错，程序无法替代阅读原文。
- `contrast` 按第一组减第二组填两个原始组名，避免用数组位置猜方向。相关与回归改填 `x`，总体检验改填 `"omnibus":true`。描述统计用 `"scope":"descriptive"`，可加 `group` 指定组名，默认总体。
- 推断写 `alpha` 和 `scope`。跨终点用 `family` 并填 `adjust`、`m`，可再指定 `member` 核实假设名。终点内组对用 `within`，填 `"adjust":"holm"` 和比较数 `m`。单项未校正用 `raw`。已有跨指标成员须用 family，原始 p 可另报。严格小于阈值时另填 `"reject_if":"<"`，并与分析和校正计划保持一致。
- `fields` 左边是原答卷 JSON Pointer，斜杠和波浪字符分别转义成 `~1`、`~0`。右边填下表中适用的角色。可重复使用某一角色，不能重复写同一位置。对象路径可自动生成。含数组时先在模板中按原契约给出数组和元素结构，使用 `deliver.py run`。

|要填什么|可用角色及口径|
|---|---|
|分析证据|source 指到文件和 JSON 节点，analysis_status 为单项计算状态，raw_rows 为读取行，included 为纳入记录行。审阅总状态另看 delivery.json。|
|分母与单位|n:组名 直接取指定组的有效样本量，n1、n2 分别按对比顺序，pairs 为完整对数。描述、回归和总体检验可用 n。unit 是原响应单位，effect_unit 是估计单位，1 表示无量纲。|
|描述|n、mean、sd、min、max、q1、median、q3、iqr、mean_t_ci。均值区间同时声明 alpha，原计划和字段声明必须一致。|
|推断|estimate、pointwise_ci、p_raw、p_adjusted、reject、summary。p_adjusted 只在校正时存在。bonferroni_ci 适用于提供该同时区间的终点内或跨指标 t 估计。summary 为中文定式结论，包含方向、区间、判决和适用限制。|
|方法细节|按估计类型选 first、second、test、df、df1、df2、t、se、U、H、F、mean_diff、hedges_g、dz、cliffs_delta、r、r2、rho、slope、intercept、fisher_r_ci、slope_ci、eta2_descriptive、rank_eta2_H。重抽区间可用 hedges_g_boot_ci、dz_boot_ci、delta_boot_ci、rho_boot_ci、eta2_boot_ci、rank_eta2_boot_ci。|

## 将概率和判决交给同一个估计目标

例如要求“两个指标一起做 Holm 校正，另列原始概率”，可在同一声明中写 `"scope":"family","adjust":"holm","m":2,"fields":{"/raw_p":"p_raw","/p_holm":"p","/reject":"reject"}`。角色 `p` 在 raw 范围取原始概率，在 within 或 family 范围取校正概率。两种值都要时也可显式使用 p_raw 与 p_adjusted。可按契约选 alpha、reject_if、scope，校正时可另选 adjust、m。原始值、判决及其实际范围写入 result.sources.json 的 assessment.fields 中各项的 inference。

核验按选定比较从完整检验族重算概率和判决，与声明和实际答卷核对。校验器会读取 case.json 的问题文字和字段说明，检查明确的校正要求、阈值、比较数及方法。字段名只是线索。多问的不同阈值、只在附件出现的规则或无法分辨的自由文本，需要对照原文。待核不能作为无误结论。核对统计数值时保留未舍入精度。

同一批观测的不同来源先按 compare 核验列映射，再比较纳入记录的多重集、各配对的实际组成、指标及分组方向。若原始列已更名，要明确 map 并保留主键。切勿将同一效应在两个镜像中的结果各加一次。源关系不明、别名缺失、编码不一致或不同批次恰好完全相同时，先按字典查样本身份和来源。禁止仅凭 p 值相同删除独立指标。

## 组装和人工复核

- `solve` 仅需原题、计划和全新目录。混合模板用 `deliver.py run CASE STUDY TEMPLATE NEW`。省略已声明的字段，程序会填入证据。已填值与角色冲突、引用错终点、自由改写受控 summary 均会停止。定式结论需翻译或自由表述时，用独立未映射字段或按题要求写专用代码，复核后保存记录。不能把手写文字当作机器已经验证的语义。
- 结果旁的 `result.sources.json` 列出 assessment.fields、unverified、warnings。未映射字段、自由文字、分析复核项和无声明的旧模板会令交付进入 review。`deliver.py check NEW --strict` 在待复核时返回 4，保留全部结果。`check.py --strict CASE RESULT` 只审核答卷与相关证据。默认命令支持保留 review 供继续处理。两种模式都需自行核实未支持的契约条件和科学解释。
- 在 `family.md` 查看每种敏感性规则下全部假设的调整判决。逐个规则应用于声明该规则的终点，其他终点不变。若一个成员无法估计，不再计算该规则下的备选校正。区分没有样本改变、可比但方向或判决改变、无法估计。报告样本变化和具体原因。不能因发现不显著就调整主分析。

## 同一假设只计一次

按源快照、原始变量、实际行、配对组成和检验目标识别别名。相关的两种轴顺序、同一对比的两个方向、两组总体 F 与同组均差不能在同一检验族中重复计数。简单回归的斜率与反向回归的斜率是不同估计量，双侧零线性关联检验只计一次。需要两条斜率时分别保存估计，判决回到预定的同一项。不能凭两个 p 值相等认定重复。不同导出版本和重命名的原始列仍需依据字典和主键核对。
