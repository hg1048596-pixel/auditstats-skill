"""Numerical specification, caption and checks for the main figure. No plotting imports."""

from collections import Counter
import re
import struct
import unicodedata
import xml.etree.ElementTree as ET
from evidence import sha


def label_id(v):
    return " ".join(unicodedata.normalize("NFKC", v).split())


def figure_spec(p, r, folder):
    levels = list(r["by_group"])
    group = p.get("group")
    scope = " · ".join(k + "=" + ",".join(v) for k, v in p.get("where", {}).items())
    labels = {k: p.get("labels", {}).get(k, k) for k in levels}
    if not set(p.get("labels", {})) <= set(levels) or len(
        {label_id(v) for v in labels.values()}
    ) != len(levels):
        raise ValueError("Unknown or indistinguishable group label")
    f = r["flow"]
    paired = bool(p.get("pair"))
    title = p.get("title", p["y"] + (" | " + scope if scope else ""))
    groups = []
    for k, d in r["by_group"].items():
        groups.append(
            dict(
                key=k,
                label=labels[k],
                **{
                    j: d.get(j)
                    for j in ("n", "mean", "sd", "q1", "median", "q3", "flagged_records")
                },
            )
        )
    rows = []
    family = bool(p.get("family_member"))
    contrasts = r.get("contrasts", [])
    for i, c in enumerate(contrasts):
        rank = "cliffs_delta" in c
        rows.append(
            dict(
                first=c["first"],
                second=c["second"],
                n1=c["n1"],
                n2=c["n2"],
                metric="cliffs_delta" if rank else "mean_diff",
                estimate=c["cliffs_delta" if rank else "mean_diff"],
                ci=c["delta_boot"]["ci"] if rank else c["ci"],
                ci_method="percentile bootstrap" if rank else "t",
                raw_p=c["p"],
                holm_p=None if family else c["p_holm"],
                pointer=f"stats.json#/contrasts/{i}",
            )
        )
    if not rows and group:
        for k, d in r["by_group"].items():
            ptr = "stats.json#/by_group/" + k.replace("~", "~0").replace("/", "~1")
            if p["method"] in ("mannwhitney", "kruskal"):
                counts = r.get("grade_counts", {}).get(k, [])
                if [v for v, _ in counts] == [0, 1]:
                    from scipy.stats import binomtest

                    events, n = counts[1][1], d["n"]
                    interval = binomtest(events, n).proportion_ci(1 - p["alpha"], method="wilson")
                    rows.append(
                        dict(
                            first=k,
                            metric="proportion_1",
                            estimate=events / n,
                            events=events,
                            n=n,
                            ci=list(map(float, interval)),
                            ci_method="Wilson",
                            pointer="stats.json#/grade_counts/"
                            + k.replace("~", "~0").replace("/", "~1"),
                        )
                    )
                else:
                    rows.append(
                        dict(
                            first=k,
                            metric="median",
                            estimate=d["median"],
                            quartiles=[d["q1"], d["q3"]],
                            ci=None,
                            ci_method=None,
                            pointer=ptr,
                        )
                    )
                continue
            rows.append(
                dict(
                    first=k,
                    metric="mean",
                    estimate=d.get("mean"),
                    ci=d.get("mean_t_ci"),
                    ci_method="marginal t",
                    pointer=ptr,
                )
            )
    if p.get("x"):
        a = r["association"]
        metric, ci, method = {
            "pearson": ("r", "fisher_r_ci", "Fisher z"),
            "ols": ("slope", "slope_ci", "t"),
            "spearman": ("rho", "rho_boot", "percentile bootstrap"),
        }[p["method"]]
        rows.append(
            dict(
                metric=metric,
                estimate=a[metric],
                ci=a[ci]["ci"] if metric == "rho" else a[ci],
                ci_method=method,
                raw_p=a.get("p"),
                pointer="stats.json#/association",
            )
        )
    if not rows:
        rows.append(
            dict(
                metric="mean",
                estimate=r["overall"]["mean"],
                ci=r["overall"]["mean_t_ci"],
                ci_method="t",
                pointer="stats.json#/overall",
            )
        )
    files = ["clean.csv", "ledger.csv"] + (["pairs.csv"] if paired else [])
    return dict(
        version=1,
        case_id=p.get("case_id"),
        title=title,
        method=p["method"],
        source=r["source"]["sha256"],
        evidence={k: sha(folder / k) for k in files},
        raw=f["raw"],
        in_scope=f["in_scope"],
        included=f["included"],
        unit_count=f["included"] // 2 if paired else f["included"],
        counted_as=p.get("observation_unit", "pairs" if paired else "records"),
        paired=paired,
        n_flagged=f["flagged_retained"],
        n_pairs_flagged=f["flagged_difference_pairs"],
        x=p.get("x"),
        x_origin=r.get("x_origin"),
        x_unit=p.get("x_unit"),
        y=p["y"],
        unit=p["unit"],
        group=group,
        labels=labels,
        groups=groups,
        rows=rows,
        alpha=p["alpha"],
        interval_level=1 - p["alpha"],
        reject_if=p["reject_if"],
        threshold=p.get("threshold") if contrasts else None,
        within_tests=len(contrasts),
        p_scope="cross_endpoint_pending" if family else "within_outcome" if contrasts else "raw",
        omnibus={
            k: r["omnibus"][k]
            for k in ("p", "F", "H", "df", "df1", "df2")
            if k in r.get("omnibus", {})
        },
        shown_groups=min(16, len(groups)),
        shown_rows=min(18, len(rows)),
        seed=p["seed"],
    )


def num(x):
    return "NA" if x is None else f"{x:.4g}"


def slope_unit(s):
    return s["unit"] + "/(" + str(s["x_unit"]) + ")"


def pvalue(x, alpha=None):
    if x is None:
        return "NA"
    if x == 0:
        return "< numerical limit"
    if x == alpha:
        return "= " + str(alpha)
    for n in range(4, 10):
        shown = format(x, f".{n}g")
        if alpha is None or (float(shown) - alpha) * (x - alpha) > 0:
            return "= " + shown
    return ("< " if x < alpha else "> ") + str(alpha)


def caption(s):
    n, groups, rows = s["included"], s["groups"], s["rows"]
    unit = s["unit"]
    pct = f"{100 * s['interval_level']:.6g}%"
    lines = [
        "# " + s["title"],
        "",
        f"{s['method']} · {s['y']} [{unit}] · 范围内 {s['in_scope']} 条，纳入 {n} 条。"
        + (
            f" 共 {s['unit_count']} 个完整配对，以配对为分析单位。"
            if s["paired"]
            else f" 计数口径 {s['counted_as']}。独立性需由研究设计支持。"
        ),
        "",
    ]
    if s["group"]:
        lines.append(
            "各组按计划顺序展示。每点对应一条纳入观测，重叠点可能遮挡。短线表示中位数，粗线覆盖中间 50% 的观测。"
            + (" 同一对象的读数由细线相连。" if s["paired"] else " 垂直抖动仅为分离点位。")
        )
        for g in groups:
            lines.append(
                f"- {g['label']}（原值 {g['key']}）n={g['n']}，中位数 {num(g['median'])}，"
                f"四分位数 [{num(g['q1'])}, {num(g['q3'])}] {unit}。"
            )
        lines.append("")
        if s["n_flagged"]:
            lines.append(f"组内四分位距规则标记 {s['n_flagged']} 条，保留在分析中。")
    if s["x"]:
        lines.append(f"横轴 {s['x']} [{s['x_unit']}]。同坐标的点按频数合并，点面积随频数增加。")
        if s["x_origin"] is not None:
            lines.append(f"横轴已减去 {s['x_origin']}，截距对应原值等于该原点。")
    if s["shown_rows"] < len(rows) or s["shown_groups"] < len(groups):
        lines.append("主图只显示计划中靠前的项目。下方明细与统计文件保留全部项目。")
    if s["threshold"]:
        t = s["threshold"]
        lines.append(
            f"均差参考带 ±{t['absolute']} {unit}。依据 {t['source']}。未检验正式等效性或个体互换性。"
        )
    if rows[0]["metric"] == "median":
        lines += ["", "图 B 显示中位数与上下四分位数，描述样本分布，不提供置信区间。"]
    else:
        lines += ["", f"区间为逐项 {pct} 置信区间。未估得区间时只给点估计和原因定位。"]
    if rows[0]["metric"] == "proportion_1":
        lines += ["图 B 按独立二项观测给出取值为 1 的比例及 Wilson 区间。组间差异须另查总体检验。"]
    for v in rows:
        m = v["metric"]
        label = s["labels"].get(v.get("first"), "")
        if m == "median":
            q1, q3 = v["quartiles"]
            lines.append(
                f"- {label} 中位数 {num(v['estimate'])} {unit}，四分位数 [{num(q1)}, {num(q3)}]。参见 "
                + v["pointer"]
            )
            continue
        if m == "proportion_1":
            label += f" {v['events']}/{v['n']}"
        if "second" in v:
            label += (" vs " if m == "cliffs_delta" else " − ") + s["labels"][v["second"]]
        ui = {"mean": unit, "mean_diff": unit, "slope": slope_unit(s)}.get(m, "无量纲")
        ci = v["ci"]
        interval = f"[{num(ci[0])}, {num(ci[1])}]" if ci else "不可估计，见对应统计字段与警示"
        txt = f"- {label} {m} {num(v['estimate'])} {ui}，{v['ci_method']} 区间 {interval}"
        if "raw_p" in v:
            txt += "，原始 p " + pvalue(v["raw_p"], s["alpha"])
        if v.get("holm_p") is not None and s["within_tests"] > 1:
            txt += "，本终点 Holm p " + pvalue(v["holm_p"], s["alpha"])
        lines.append(txt + "。参见 " + v["pointer"])
    if s["p_scope"] == "cross_endpoint_pending":
        lines += [
            "",
            "本图仅给出原始概率。跨终点判决须核对完整 family.json，未完成校正时不下结论。",
        ]
    if s["omnibus"]:
        lines += ["", "本终点总体检验原始 p " + pvalue(s["omnibus"]["p"], s["alpha"]) + "。"]
    lines += [
        "",
        "[绘图数据](figure.data.json) · [原始行号与清洗依据](ledger.csv) · [估计与限制](stats.json)",
    ]
    return "\n".join(lines) + "\n"


def svg_text(path):
    data = path.read_bytes()
    if b"<!ENTITY" in data.upper():
        raise ValueError("Unexpected entity in plot")
    root = ET.fromstring(data)
    if root.tag.split("}")[-1] != "svg":
        raise ValueError("Expected an SVG root")
    for el in root.iter():
        tag = el.tag.split("}")[-1]
        if tag in ("script", "foreignObject", "image", "animate", "set"):
            raise ValueError("Unexpected content in generated SVG")
        style = el.get("style", "") + ";" + (el.text or "" if tag == "style" else "")
        if (
            re.search(
                r"(?:^|[;{\s])(?:display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?:\.0+)?(?![.\d]))",
                style,
                re.I,
            )
            or el.get("opacity") in ("0", "0.0")
            or el.get("display") == "none"
        ):
            raise ValueError("Invisible SVG marks or labels")
    return ["".join(n.itertext()).strip() for n in root.iter() if n.tag.split("}")[-1] == "text"]


def file_metrics(folder):
    png = folder / "figure.png"
    with png.open("rb") as f:
        head = f.read(24)
    if head[:8] != b"\x89PNG\r\n\x1a\n" or head[12:16] != b"IHDR":
        raise ValueError("Invalid figure PNG")
    text = svg_text(folder / "figure.svg")
    if not text:
        raise ValueError("Missing text in vector output")
    return dict(
        size_px=list(struct.unpack(">II", head[16:])),
        svg_text=text,
        files={
            k: sha(folder / k)
            for k in ("figure.png", "figure.svg", "figure.data.json", "figure.caption.md")
        },
    )


def verify_figure(folder, p, r, manifest, parse, same):
    expected = {
        "figure.data.json",
        "figure.qa.json",
        "figure.png",
        "figure.svg",
        "figure.caption.md",
    }
    if not expected <= set(manifest):
        raise ValueError("Missing figure evidence")
    s = figure_spec(p, r, folder)
    qa = parse(folder / "figure.qa.json")
    if not same(s, parse(folder / "figure.data.json")):
        raise ValueError("Figure no longer matches statistics")
    if caption(s) != (folder / "figure.caption.md").read_text(encoding="utf8"):
        raise ValueError("Caption changed")
    actual = file_metrics(folder)
    if any(actual[k] != qa.get(k) for k in actual):
        raise ValueError("Changed figure, text or plot data")
    if not same(actual["size_px"], qa["canvas_px"]):
        raise ValueError("Unexpected PNG dimensions")
    boxes = qa["boxes_px_bottom_left"]
    if not boxes or any(len(b) != 5 or b[1] >= b[3] or b[2] >= b[4] for b in boxes):
        raise ValueError("Invalid rendered label extents")
    if Counter(t[0].strip() for t in boxes) != Counter(actual["svg_text"]):
        raise ValueError("Raster and vector labels disagree")
    if s["group"] and qa["extent_checks"] != ["observations", "effects"]:
        raise ValueError("Missing estimates or data extent checks")
    if qa["status"] != ("review" if qa["alerts"] else "checked"):
        raise ValueError("QA status mismatch")
    if qa["alerts"] and not any(k.startswith("Figure review:") for k in r["issues"]):
        raise ValueError("Figure review flag missing")
