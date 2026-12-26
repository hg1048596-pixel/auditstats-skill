"""Optional, verified forest plot for a complete family of commensurate mean differences."""

import math
import os
import sys
from pathlib import Path

from check import parse, require, same
from evidence import save, sha
from report import probability, safe

METHOD = {"holm": "Holm", "bh": "BH", "bonferroni": "Bonferroni"}


def relation(interval, limit):
    """Compare unrounded pointwise limits with the declared band, not with alpha."""
    if limit is None:
        return "unknown"
    a, b = interval
    if a > limit or b < -limit:
        return "outside"
    if a < -limit and b > limit:
        return "both"
    if a < -limit:
        return "lower"
    if b > limit:
        return "upper"
    if a == -limit or b == limit:
        return "touch"
    return "inside"


LABELS = {
    "unknown": ("未设参考带", "No band specified"),
    "outside": ("区间全在带外", "CI outside band"),
    "inside": ("区间全在带内", "CI inside band"),
    "upper": ("区间超出上界", "CI extends above"),
    "lower": ("区间超出下界", "CI extends below"),
    "both": ("区间超出两端", "CI spans both limits"),
    "touch": ("区间触及边界", "CI touches limit"),
}


def extract(root, view):
    from family import evaluate

    case = parse(root / "case.json")
    index = parse(root / "index.json")
    f = parse(root / "family.json")
    plan = parse(root / "family.plan.json")
    require(index["status"] in ("review", "computed"), "Incomplete study")
    require(same(case["case_id"], f["case_id"]) and same(plan, f["spec"]), "Family identity drift")
    require(index["case_sha256"] == sha(root / "case.json"), "Changed case")
    require(index["study_sha256"] == sha(root / "study.json"), "Changed study plan")
    require(index["family"]["sha256"] == sha(root / "family.json"), "Family changed")
    require(
        same({**evaluate(root, plan), "spec": plan}, f), "Family does not match current analyses"
    )
    require(1 <= f["m"] <= 12, "Use case-specific panels for more than twelve comparisons")
    require(isinstance(view, dict) and set(view) <= {"language", "labels"}, "Unknown view setting")
    labels = view.get("labels", {})
    require(isinstance(labels, dict) and set(labels) <= set(f["results"]), "Unknown family label")
    language = view.get("language", "auto")
    require(language in ("auto", "zh", "en"), "language must be auto, zh or en")
    rows = []
    common = None
    for name, e in f["results"].items():
        require(e["estimand"] == "mean_diff", "Do not mix effect metrics on a common mean axis")
        folder = (root / e["source"].partition("#")[0]).resolve()
        require(
            folder.parent == root and folder.name in index["runs"], "Expected declared study run"
        )
        require(index["runs"][folder.name]["manifest"] == sha(folder / "sha256.json"), "Run drift")
        p = parse(folder / "plan.json")
        t = p.get("threshold")
        spec = dict(
            first=e["first"],
            second=e["second"],
            unit=e["unit"],
            paired=p["method"] == "paired",
            threshold=t,
        )
        if common is None:
            common = spec
        require(same(common, spec), "Incompatible direction, unit, pairing or reference band")
        x = e["estimate"]
        l, h = e["pointwise_ci"]
        require(all(math.isfinite(n) for n in (l, x, h)) and l <= x <= h, "Invalid interval")
        label = labels.get(name, name)
        require(
            isinstance(label, str) and label.strip() and label.isprintable(), "Invalid row label"
        )
        rows.append(
            dict(
                name=name,
                label=label.strip(),
                sample=e["sample"],
                source=e["source"],
                estimate=x,
                ci=[l, h],
                p=e["p"],
                adjusted_p=e["adjusted_p"],
                reject=e["reject"],
                relation=relation((l, h), t["absolute"] if t else None),
            )
        )
    from figuredata import label_id

    require(len({label_id(r["label"]) for r in rows}) == len(rows), "Duplicate display labels")
    return dict(
        case_id=f["case_id"],
        status=f["status"],
        alpha=f["alpha"],
        rule=f["reject_if"],
        adjust=METHOD[f["adjust"]],
        level=f["coverage"]["pointwise"],
        rows=rows,
        language=language,
        family_sha256=sha(root / "family.json"),
        **common,
    )


def signed(x, digits=2):
    if x == 0:
        return "0"
    if abs(x) < 10**-digits or abs(x) >= 10000:
        return f"{x:+.3g}"
    return f"{x:+.{digits}f}"


def pt(x, alpha):
    if x == 0:
        return "≈ 0*"
    # When rounding hides the side of a threshold, show the inequality.
    if x == alpha:
        return "= " + str(alpha)
    formatted = f"{x:.3g}" if x < 0.001 else f"{x:.4f}"
    if (float(formatted) - alpha) * (x - alpha) <= 0:
        return ("< " if x < alpha else "> ") + str(alpha)
    return "= " + formatted


def brief(d):
    limit = d["threshold"]
    method, alpha, n = d["adjust"], d["alpha"], len(d["rows"])
    direction = safe(d["first"]) + " − " + safe(d["second"])
    level = f"{d['level'] * 100:.8g}%"
    rule = "≤" if d["rule"] == "<=" else "<"
    stat = "配对均差" if d["paired"] else "均差"
    lines = [
        f"# {direction} 的{stat}（{safe(d['unit'])}）",
        "",
        f"共 {n} 项，{method} 校正后 p {rule} {alpha:g} 时拒绝均差为零的假设。"
        f"图示为点态 {level} t 置信区间。按未舍入的数值判断。",
        "",
    ]
    if limit:
        lines += [
            f"均差参考带为 ±{limit['absolute']:g} {safe(d['unit'])}，依据为{safe(limit['source'])}。",
            "",
        ]
    else:
        lines += ["未指定实际意义界值。请结合研究目标判断效应大小。", ""]
    for i, r in enumerate(d["rows"], 1):
        ntext = r["sample"].replace(" pairs", " 对")
        decision = "拒绝" if r["reject"] else "未拒绝"
        est, (lo, hi) = r["estimate"], r["ci"]
        lines += [
            f"- {i}. **{safe(r['label'])}**（{safe(r['name'])}，{ntext}）"
            f"均差 {est:+.6g}，区间 [{lo:+.6g}, {hi:+.6g}]。"
            f"原始 p {probability(r['p'], alpha)}，校正 p {probability(r['adjusted_p'], alpha)}，"
            f"{decision}。{LABELS[r['relation']][0]}。"
        ]
    lines += [
        "",
        "未拒绝不能证明等效。均差置信区间不能说明每一对个体的误差范围。"
        if d["paired"]
        else "未拒绝不能证明等效。均差置信区间不能说明个体取值范围。",
    ]
    if d["status"] == "review":
        lines += ["", "**待复核**　请先按 family.md 逐项检查来源、样本损失和方法警示。"]
    if any(q["alerts"] for q in d.get("layout", {}).values()):
        lines += ["", "**版面待复核**　请查看 overview.json 的 layout 和对应图中的标签。"]
    lines += ["", "[完整假设族和限制](family.md) · [原始精度](family.json)"]
    return "\n".join(lines) + "\n"


def font(d):
    from matplotlib import font_manager as fm
    from matplotlib.ft2font import FT2Font

    test = "配对均差区间置信未拒绝越出内上下界触及参考带点态与个体实效等证明复核结论原假设"
    fields = [str(d[k]) for k in ("first", "second", "unit")]
    labels = [r["label"] for r in d["rows"]]
    if d["language"] != "en":
        wanted = test + "".join(fields + labels)
        preferred = (
            "Noto Sans CJK SC",
            "Source Han Sans SC",
            "Heiti SC",
            "WenQuanYi Zen Hei",
            "Microsoft YaHei",
            "SimHei",
            "Arial Unicode MS",
            "PingFang SC",
            "Hiragino Sans GB",
        )
        fonts = sorted(
            fm.fontManager.ttflist,
            key=lambda f: (
                preferred.index(f.name) if f.name in preferred else len(preferred),
                f.name,
            ),
        )
        seen = set()
        for entry in fonts:
            if entry.fname in seen or entry.style != "normal":
                continue
            seen.add(entry.fname)
            try:
                match = FT2Font(entry.fname)
                if all(ch.isspace() or match.get_char_index(ord(ch)) for ch in set(wanted)):
                    return fm.FontProperties(fname=entry.fname), True, labels
            except (OSError, ValueError, RuntimeError):
                pass
        require(d["language"] != "zh", "Requested CJK font unavailable; use auto or English names")
    basic = fm.FontProperties(family="DejaVu Sans")
    match = FT2Font(fm.findfont(basic))

    def fits(text):
        return all(ch.isspace() or match.get_char_index(ord(ch)) for ch in text)

    require(all(fits(x) for x in fields), "Choose renderable group names and units for the figure")
    if not all(fits(x) for x in labels):
        labels = [r["name"] for r in d["rows"]]
    if not all(fits(x) for x in labels):
        labels = [f"#{i + 1}" for i in range(len(labels))]
    return basic, False, labels


def draw(d, path, compact):
    import matplotlib as mpl

    mpl.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.font_manager import FontProperties
    from matplotlib.ticker import MaxNLocator

    fp, zh, labels = font(d)
    num = FontProperties(family="DejaVu Sans")

    def tr(cn, en):
        return cn if zh else en

    ink, muted = "#152E40", "#415F70"
    teal, amber, blue = "#067061", "#AD4819", "#235C8A"
    n = len(labels)
    limit = (d["threshold"] or {}).get("absolute")
    alpha, method = d["alpha"], d["adjust"]
    tag = "≤" if d["rule"] == "<=" else "<"
    pct = f"{100 * d['level']:.6g}%"
    direction = f"{d['first']} − {d['second']}"
    unit = d["unit"]
    objs = d["rows"]
    vals = [v for r in objs for v in r["ci"]] + [0.0]
    if limit:
        vals += [-limit, limit]
    span = max(vals) - min(vals)
    require(
        math.isfinite(span) and span > 0, "Rescale constant or extreme intervals before plotting"
    )
    pad = 0.095 * span
    xmin, xmax = min(vals) - pad, max(vals) + pad
    require(math.isfinite(xmax - xmin), "Rescale axis before plotting")
    width, header, row, footer = (396, 129, 130, 107) if compact else (805, 134, 112, 112)
    height = header + row * n + footer
    fig = plt.figure(figsize=(width / 72, height / 72), dpi=160, facecolor="#FFFFFF")

    # Use point coordinates. Reject overlong labels instead of clipping or silently dropping text.
    def txt(x, y, s, size, color=ink, face=None, maxw=None, bold=False, align="left"):
        obj = fig.text(
            x / width,
            1 - y / height,
            s,
            ha=align,
            va="center",
            color=color,
            fontproperties=face or fp,
            fontsize=size,
            fontweight="bold" if bold else "normal",
            parse_math=False,
        )
        maxw = maxw or (width - x - 14)
        w = obj.get_window_extent(fig.canvas.get_renderer()).width * 72 / fig.dpi
        if w > maxw:
            newsize = size * maxw / w
            require(newsize >= 9, "Shorten figure group/unit/row labels or rescale: " + s)
            obj.set_fontsize(newsize)
        return obj

    affected = [
        i for i, a in enumerate(objs) if a["relation"] not in ("inside", "touch", "unknown")
    ]
    rejects = sum(r["reject"] for r in objs)
    touches = sum(r["relation"] == "touch" for r in objs)
    if limit and len(affected) == 1:
        j = affected[0]
        rel = LABELS[objs[j]["relation"]]
        headline = tr(f"{labels[j]}的{rel[0]}", f"{labels[j]}   ·   {rel[1]}")
    elif limit and affected:
        headline = tr(
            f"{n} 项中有 {len(affected)} 项区间超出参考带",
            f"{len(affected)} of {n} intervals extend beyond the band",
        )
    elif limit and touches:
        headline = tr(f"{touches} 项区间触及参考带边界", f"{touches} intervals touch a band limit")
    elif limit:
        headline = tr("各项均差区间均在参考带内", "All intervals lie inside the band")
    else:
        headline = tr(
            f"{method} 校正后，{n} 项中有 {rejects} 项拒绝零假设",
            f"{rejects} of {n} nulls rejected after {method} adjustment",
        )
    left, top = (18, 21) if compact else (29, 24)
    kind = (
        tr("配对均差", "Paired mean difference") if d["paired"] else tr("均差", "Mean difference")
    )
    headertext = tr(f"{direction}  {kind}（{unit}）", f"{kind}   {direction}   ({unit})")
    txt(left, top, headertext, 12 if compact else 14, muted, maxw=width - (130 if compact else 180))
    if d["status"] == "review":
        txt(width - left, top, tr("待复核", "Review needed"), 11.5, muted, maxw=96, align="right")
    txt(left, 53 if compact else 59, headline, 21 if compact else 25, ink, bold=True)
    desc = tr(
        f"圆点为均差，横线为点态 {pct} t 置信区间",
        f"Dot = mean difference     Line = pointwise {pct} t interval",
    )
    txt(left, 81 if compact else 91, desc, 11.5 if compact else 13, muted)
    if limit:
        text = tr(f"平均差参考带  ±{limit:g} {unit}", f"Mean reference band   ±{limit:g} {unit}")
    else:
        text = tr("虚线为零均差", "Dotted line = zero difference")
    x0, x1 = (19, width - 19) if compact else (164, 563)
    if compact:
        txt(left, 109, text, 11.5, teal if limit else muted)
    else:
        txt((x0 + x1) / 2, 119, text, 11.5, teal if limit else muted, maxw=x1 - x0, align="center")
        txt(left, 119, tr("指标与样本量", "Measure and n"), 11.5, muted, maxw=123)
        txt(x1 + 25, 119, tr("区间与校正判决", "Interval and adjusted test"), 11.5, muted)

    def axis(y0, h, ticks):
        a = fig.add_axes([x0 / width, 1 - (y0 + h) / height, (x1 - x0) / width, h / height])
        a.set_xlim(xmin, xmax)
        a.set_ylim(0, h)
        a.set_yticks([])
        a.set_facecolor("#F8FAFB")
        if limit:
            a.axvspan(-limit, limit, facecolor="#DFF1EB")
            for b in (-limit, limit):
                a.axvline(b, color="#5C9A91", lw=1.0, linestyle="--")
        a.axvline(0, color="#536878", ls=":", lw=1.25)
        for spine in a.spines.values():
            spine.set_visible(False)
        if ticks:
            loc = MaxNLocator(nbins=5 if compact else 6, steps=[1, 2, 2.5, 5, 10])
            marks = [x for x in loc.tick_values(xmin, xmax) if xmin <= x <= xmax]
            a.set_xticks(marks, [f"{x:+.4g}" if x else "0" for x in marks])
            a.tick_params(axis="x", length=0, pad=7, labelsize=10 if compact else 11, colors=muted)
        else:
            a.set_xticks([])
        return a

    if not compact:
        a = axis(header, row * n, True)
    for i, (name, r) in enumerate(zip(labels, objs)):
        low, high = r["ci"]
        mid = r["estimate"]
        rel = r["relation"]
        color = teal if rel == "inside" else blue if rel == "unknown" else amber
        ytop = header + i * row
        if compact:
            a = axis(ytop + 29, 52, i == n - 1)
            y = 26
        else:
            y = row * (n - i - 0.5)
        a.hlines(y, low, high, linewidth=3.0, color=color, zorder=3)
        a.vlines([low, high], y - 7, y + 7, linewidth=1.7, color=color, zorder=3)
        a.scatter([mid], [y], color=color, s=118, edgecolor="white", linewidth=1.3, zorder=4)
        sample = r["sample"].replace(" pairs", tr(" 对", " pairs"))
        decision = tr("拒绝", "reject") if r["reject"] else tr("未拒绝", "do not reject")
        note = LABELS[rel][0 if zh else 1]
        p = f"{method} p {pt(r['adjusted_p'], alpha)}"
        value = f"{signed(mid)}  [{signed(low)}, {signed(high)}]"
        if compact:
            txt(left, ytop + 11, name, 15, ink, maxw=116, bold=True)
            txt(144, ytop + 11, f"n = {sample}", 11, muted, maxw=86)
            txt(width - left, ytop + 11, note, 12, color, maxw=145, align="right")
            liney = ytop + (113 if i == n - 1 else 99)
            txt(left, liney, value, 11.4, ink, num, maxw=167, bold=True)
            txt(width - left, liney, f"{p}  ·  {decision}", 11, muted, maxw=182, align="right")
        else:
            cy = ytop + row / 2
            txt(left, cy - 12, name, 17, ink, maxw=x0 - left - 14, bold=True)
            txt(left, cy + 14, f"n = {sample}", 12, muted, maxw=x0 - left - 14)
            txt(x1 + 25, cy - 24, note, 14, color, bold=True)
            txt(x1 + 25, cy, value, 13, ink, num, bold=True)
            txt(x1 + 25, cy + 24, f"{p}   ·   {decision}", 11.5, muted)
    base = height - footer
    testnote = tr(
        f"{method} 校正后 p {tag} {alpha:g} 时拒绝均差为零的假设",
        f"Reject zero mean difference when {method} p {tag} {alpha:g}",
    )
    boundary = tr(
        "未拒绝不代表等效，均差区间不能保证个体可互换。",
        "Non-rejection does not establish equivalence or individual agreement.",
    )
    if not d["paired"]:
        boundary = tr(
            "未拒绝不代表等效。均差区间不表示个体取值范围。",
            "Non-rejection does not establish equivalence or an individual range.",
        )
    txt(left, base + (21 if compact else 47), testnote, 11 if compact else 12, muted)
    txt(left, base + (48 if compact else 75), boundary, 11.8 if compact else 13, ink)
    if any(not r["adjusted_p"] for r in objs):
        txt(
            left,
            height - 14,
            tr("* 数值下溢或退化，需复核。", "* Check possible underflow or degeneracy."),
            10,
            amber,
        )
    from figures import Board

    pixels, alerts, count = Board.inspect_other(fig)
    with mpl.rc_context({"svg.fonttype": "none", "svg.hashsalt": "auditstats-overview-v2"}):
        fig.savefig(path, dpi=160, facecolor="white")
        fig.savefig(path.with_suffix(".svg"), metadata={"Date": None, "Title": headertext})
    d.setdefault("layout", {})[path.stem] = dict(
        size_px=pixels,
        alerts=alerts,
        labels_checked=count,
        png_sha256=sha(path),
        svg_sha256=sha(path.with_suffix(".svg")),
    )
    if alerts:
        d["status"] = "review"
    plt.close(fig)
    return "zh" if zh else "en"


def render(root, view):
    import warnings

    root = Path(root).resolve()
    for name in (
        "overview.png",
        "overview.svg",
        "overview-mobile.png",
        "overview-mobile.svg",
        "overview.json",
        "brief.md",
    ):
        require(
            not (root / name).exists() and not (root / name).is_symlink(),
            "Choose a clean study run; this would overwrite " + name,
        )
    d = extract(root, view)
    os.environ.setdefault("MPLCONFIGDIR", str(root.parent / ".mplcache"))
    with warnings.catch_warnings():
        warnings.filterwarnings("error", message="Glyph .*missing from font.*")
        d["rendered_language"] = draw(d, root / "overview.png", False)
        draw(d, root / "overview-mobile.png", True)
    save(root / "overview.json", d)
    (root / "brief.md").write_text(brief(d), encoding="utf8")
    print("Overview:", d["rendered_language"], d["status"])


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        raise SystemExit("overview.py STUDY_OUTPUT [VIEW.json]")
    render(sys.argv[1], parse(sys.argv[2]) if len(sys.argv) == 3 else {})
