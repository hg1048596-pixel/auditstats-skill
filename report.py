"""Render quantitative evidence from a checked run. Scientific interpretation still needs case context."""

from evidence import save, writecsv


def fmt(v):
    if v is None:
        return "不可估计"
    return f"{v:.6g}"


def ci(bounds):
    return "不可估计" if bounds is None else "[" + ", ".join(map(fmt, bounds)) + "]"


def probability(value, cutoff=None):
    if value is None:
        return "不可估计"
    if cutoff is not None and value != cutoff and fmt(value) == fmt(cutoff):
        return "= " + repr(float(value))
    return "在当前数值精度下返回零，须核查尾概率或退化情形" if value == 0 else "= " + fmt(value)


def safe(s):
    return str(s).replace("|", "\\|").replace("\n", " ").replace("<", "&lt;")


def decision(interval, limit):
    if not limit:
        return "未提供实际重要性阈值，不能单凭 p 值判断应用价值。"
    lo, hi = interval
    t = limit["absolute"]
    if lo > t or hi < -t:
        note = "整个区间都在实际重要性界值以外。"
    elif lo > -t and hi < t:
        note = "区间完全位于界值以内。此处未执行正式等效性检验。"
    else:
        note = "区间触及或跨越实际界值，尚难排除有实际意义的差异。"
    return f"按绝对界值 {fmt(t)}（{limit['source']}），" + note


def render(out, plan, r, sensitivity=None):
    unit = plan["unit"]
    coverage = f"{100 * (1 - r['alpha']):g}%"
    flow = r["flow"]
    lines = [
        f"# {safe(plan.get('title', plan['y']))} · {safe(plan.get('case_id', ''))}",
        "",
        f"**{safe(r['status'])}** · {safe(plan['method'])} · {safe(unit)}",
        "",
        safe(plan["basis"]),
        "",
        "## 数据与分母",
        "",
        f"共读取 {flow['raw']} 条记录，范围内 {flow['in_scope']} 条，最终纳入 {flow['included']} 条。"
        f"组内 IQR 标记 {flow['flagged_retained']} 条，保留在主分析中。",
        "",
    ]
    if "x_origin" in r:
        lines += [
            f"为保护读数与中心化精度，先按十进制从 {safe(plan['x'])} 减去 "
            f"{safe(r['x_origin'])} {safe(plan['x_unit'])}。横轴、x 与 x_summary 均为相对值，"
            "原值保存在账本 raw. 列。平移不改变秩或斜率，若拟合直线，截距对应原始 x 等于该原点时的预测值。",
            "",
        ]
    if flow["first_reason"]:
        lines += (
            ["|互斥首因|行数|", "|---|---:|"]
            + [f"|{safe(k)}|{n}|" for k, n in flow["first_reason"].items()]
            + [""]
        )
    if plan.get("family_member"):
        lines += [
            "**涉及跨终点检验。** 本页为单项估计，不能据此作出族内判断。请查看上级目录的 [研究级汇总](../family.md)；汇总缺失时保留未判定状态。",
            "",
        ]
    if r.get("comparison"):
        c = r["comparison"]
        lines += [
            f"镜像核对范围为{'全列' if c['full_projection'] else '指定投影'}。"
            f"仅主源 {len(c['source_only_records'])} 条，仅镜像 {len(c['db_only_records'])} 条。"
            "映射、查询和差异见 stats.json 的 comparison。",
            "",
        ]
    fields = ["n", "mean", "sd", "median", "q1", "q3", "min", "max", "skew", "excess_kurtosis"]
    groups = list(r["by_group"].items())
    if "differences" in r:
        groups.append(("配对差值", r["differences"]))
        lines += [
            f"分析单位为 {r['differences']['n']} 个完整配对，差值 IQR 标记 {flow['flagged_difference_pairs']} 对。",
            f"两次测量的合并均值为 {fmt(r['overall']['mean'])} {safe(unit)}。"
            f"按每对的平均值计算 {coverage} 区间 {ci(r['overall']['mean_t_ci'])}，与配对差值的区间分开解读。",
            "",
        ]
    if "association" in r and "residuals" in r["association"]:
        groups.append(("回归残差", r["association"]["residuals"]))
    writecsv(
        out / "summary.csv",
        ["row_type", "label", "unit", *fields, "shapiro_W", "shapiro_p"],
        [
            (
                "group" if i < len(r["by_group"]) else "diagnostic",
                label,
                unit,
                *[d.get(k) for k in fields],
                d.get("shapiro", {}).get("W"),
                d.get("shapiro", {}).get("p"),
            )
            for i, (label, d) in enumerate(groups)
        ],
    )
    lines += [
        "|组别或诊断量|n|均值|样本 SD|中位数|Q1|Q3|Shapiro W|p|",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for label, d in groups:
        normal = d.get("shapiro", {})
        vals = [d.get(k) for k in fields[:6]] + [normal.get("W"), normal.get("p")]
        lines.append("|" + safe(label) + "|" + "|".join(map(fmt, vals)) + "|")
    lines += [
        "",
        "Shapiro–Wilk 仅用于诊断。配对分析检查差值，线性模型检查残差。独立性需回查采样设计。",
        "",
    ]
    lev = r.get("brown_forsythe")
    if lev:
        lines += [
            f"中位数中心 Levene F({lev['df1']}, {lev['df2']}) = {fmt(lev['F'])}，p {probability(lev['p'])}。",
            "",
        ]
    cards = []

    def card(ptr, body):
        cards.append(dict(pointer="stats.json#/" + ptr, text=body))
        lines.extend([safe(body), "", f"证据见 `stats.json#/{ptr}`。", ""])

    lines += ["## 估计与精度", ""]
    if "omnibus" in r:
        o = r["omnibus"]
        if "F" in o:
            text = (
                f"{o['test']}，F({o['df1']}, {fmt(o['df2'])}) = {fmt(o['F'])}，p {probability(o['p'], r['alpha'])}。"
                f"描述性 η² = {fmt(o['eta2_descriptive'])}，{coverage} 组内重抽区间 {ci(o['eta2_boot']['ci'])}。"
                "边界附近百分位覆盖不可靠，不能据此判定均值有差异。"
            )
        else:
            text = (
                f"Kruskal–Wallis H({o['df']}) = {fmt(o['H'])}，{o['p_method']} p {probability(o['p'], r['alpha'])}。"
                f"秩 η²_H = {fmt(o['rank_eta2_H'])}，{coverage} 重抽区间 {ci(o['rank_eta2_boot']['ci'])}。"
            )
        card("omnibus", text + "总体检验本身不能定位具体组对。")
    for i, c in enumerate(r.get("contrasts", [])):
        label = f"{c['first']} 对 {c['second']}（n={c['n1']}、{c['n2']}）"
        if "mean_diff" in c:
            std = "dz" if "dz" in c else "hedges_g"
            text = (
                f"{label}，前减后均值差 {fmt(c['mean_diff'])} {unit}，点态 {coverage} CI {ci(c['ci'])} {unit}。"
                f"{c['test']}，t({fmt(c['df'])}) = {fmt(c['t'])}，{std} = {fmt(c[std])}，"
                f"{coverage} 重抽区间 {ci(c[std + '_boot']['ci'])}。"
            )
            practical = (
                "按点态区间评估。" + decision(c["ci"], plan.get("threshold"))
                if plan.get("threshold")
                else decision(c["ci"], None)
            )
        else:
            text = (
                f"{label}，{c['test']} U = {fmt(c['U'])}，Cliff δ = {fmt(c['cliffs_delta'])}，"
                f"{coverage} 重抽区间 {ci(c['delta_boot']['ci'])}。"
            )
            practical = "Cliff δ 是第一组大于第二组的概率减去小于的概率，不能直接读成中位数差。置换检验要求原假设下可交换。"
            if c["delta_boot"]["ci"] is None:
                practical += "有效重抽不足或分位点退化，不能据此声称效应没有不确定性。"
        if plan.get("family_member"):
            text += (
                f"原始 p {probability(c['p'], r['alpha'])}。预定跨终点检验以研究级汇总为准。"
                + practical
            )
        else:
            text += (
                f"原始 p {probability(c['p'], r['alpha'])}，本终点内 Holm p {probability(c['p_holm'], r['alpha'])}。"
                f"按调整后 p {'≤' if plan.get('reject_if', '<=') == '<=' else '＜'} {r['alpha']:g} 的规则，{'拒绝' if c['reject_holm'] else '未拒绝'}原假设。"
                + practical
            )
        card("contrasts/" + str(i), text)
    if r.get("contrasts"):
        lines += [
            "若预定检验族跨终点，最终判断以 family.json 为准。本页的点态区间不代表同时覆盖。",
            "",
        ]
    if "association" in r:
        a = r["association"]
        if "rho" in a:
            text = f"Spearman ρ = {fmt(a['rho'])}，{coverage} 成对重抽区间 {ci(a['rho_boot']['ci'])}，{a['p_method']} 双侧 p {probability(a['p'], r['alpha'])}。"
        else:
            text = (
                f"Pearson r = {fmt(a['r'])}，{coverage} Fisher 区间 {ci(a['fisher_r_ci'])}，R² = {fmt(a['r2'])}。"
                f"简单线性斜率 {fmt(a['slope'])} {unit}/({plan['x_unit']})，{coverage} CI {ci(a['slope_ci'])}，"
                f"t({a['df']}) = {fmt(a['t'])}，p {probability(a['p'], r['alpha'])}。"
            )
        card("association", text + "关联本身不证明因果。")
    if sensitivity:
        lines += ["## 探索性重算", ""]
        for rule, a in sensitivity.items():
            lines += [
                f"**{rule}** · {a['status']}，相对主分析移除 {len(a['dropped_records'])} 条，"
                f"重新纳入 {len(a['restored_records'])} 条。"
            ]
            if rule == "collapse":
                lines += ["从原始记录重做去重和匹配。仅在证据支持导出重放时解释此结果。"]
            if a.get("reason"):
                lines.append(safe(a["reason"]))
            lines.extend("- " + safe(x) for x in a.get("issues", []))
            if a.get("changes"):
                lines += [
                    "- 重算改变了方向或原始检验判断。须说明结果对规则的依赖，不得据此改选主分析。"
                ]
                lines.extend("  - " + safe(x) for x in a["changes"])
            for val in a.get("contrasts", []):
                value = val.get("mean_diff", val.get("cliffs_delta"))
                interval = val.get("ci", val.get("delta_boot", {}).get("ci"))
                lines += [
                    f"- {safe(val['first'])} 对 {safe(val['second'])}，n={val['n1']}、{val['n2']}，估计 {fmt(value)}，点态区间 {ci(interval)}，原始 p {probability(val['p'], r['alpha'])}。"
                ]
            if "omnibus" in a:
                lines += [f"- 总体检验原始 p {probability(a['omnibus']['p'], r['alpha'])}。"]
            if "association" in a:
                v = a["association"]
                if plan["method"] == "pearson":
                    metric, value, interval = "Pearson r", v["r"], v["fisher_r_ci"]
                elif plan["method"] == "spearman":
                    metric, value, interval = "Spearman ρ", v["rho"], v["rho_boot"]["ci"]
                else:
                    metric, value, interval = (
                        f"斜率 {unit}/({plan['x_unit']})",
                        v["slope"],
                        v["slope_ci"],
                    )
                lines += [
                    f"- {safe(metric)} = {fmt(value)}，点态区间 {ci(interval)}，原始 p {probability(v['p'], r['alpha'])}。"
                ]
            lines += [""]
    lines += ["## 复核", ""] + ["- " + safe(x) for x in r["issues"] + r["warnings"]]
    lines += [
        "",
        "[观测与估计](figure.png) · [可编辑矢量图](figure.svg) · [图注](figure.caption.md) · [绘图数据](figure.data.json) · [图形核查](figure.qa.json)",
        "",
        "[账本](ledger.csv) · [分析计划](plan.json) · [完整统计](stats.json)",
    ]
    if (out / "diagnostics.png").exists():
        lines += ["", "[分布诊断](diagnostics.png)"]
    lines += [
        "",
        "依据实际研究设计、数据字典与预定阈值解释。复跑命令为 `python -B run.py plan.json ../new-run`。",
    ]
    (out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf8")
    save(out / "findings.json", dict(case_id=r["case_id"], status=r["status"], cards=cards))
