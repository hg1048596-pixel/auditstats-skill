"""Estimation plots and design-aware diagnostics built only from the included rows."""

import math
import warnings
from functools import lru_cache

import matplotlib as mpl

mpl.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib import font_manager
from matplotlib.ft2font import FT2Font
from matplotlib.ticker import FuncFormatter, MaxNLocator
from matplotlib.text import Text
from matplotlib.lines import Line2D

from evidence import save
from figuredata import caption, figure_spec, file_metrics, num, pvalue, slope_unit, label_id

INK, MUTED, BLUE, TEAL, RUST = "#142E41", "#425D6B", "#225E99", "#006B67", "#9F3E18"
RULE, GRID = "#C4D1D8", "#E1E8EC"
METHODS = {
    "paired": ("配对 t 检验", "Paired t"),
    "welch": ("Welch t 检验", "Welch t"),
    "pooled": ("等方差 t 检验", "Pooled t"),
    "anova": ("单因素方差分析", "One-way ANOVA"),
    "welch_anova": ("Welch 方差分析", "Welch ANOVA"),
    "kruskal": ("Kruskal-Wallis 检验", "Kruskal-Wallis"),
    "mannwhitney": ("Mann-Whitney 检验", "Mann-Whitney"),
    "ols": ("一元线性回归", "Simple OLS"),
    "spearman": ("Spearman 秩相关", "Spearman rank correlation"),
    "pearson": ("Pearson 相关", "Pearson correlation"),
    "describe": ("描述统计", "Descriptive statistics"),
}


@lru_cache(maxsize=12)
def font_choice(chars):
    """Confirm coverage locally. Do not download fonts in a study run."""
    base = FT2Font(font_manager.findfont("DejaVu Sans"))
    missing = {ord(c) for c in chars if not c.isspace() and not base.get_char_index(ord(c))}
    if not missing:
        return None
    prefer = (
        "Noto Sans CJK SC",
        "Source Han Sans SC",
        "Heiti SC",
        "Microsoft YaHei",
        "Hiragino Sans GB",
        "WenQuanYi Zen Hei",
        "Arial Unicode MS",
        "PingFang SC",
        "SimHei",
    )
    names = {f.name for f in font_manager.fontManager.ttflist if f.style == "normal"}
    for name in sorted(names, key=lambda k: (prefer.index(k) if k in prefer else len(prefer), k)):
        try:
            match = FT2Font(font_manager.findfont(font_manager.FontProperties(family=[name])))
            if all(match.get_char_index(c) for c in missing):
                return name
        except (OSError, RuntimeError, ValueError):
            pass
    return ""


def configure(p, s):
    labels = "".join(
        str(a or "")
        for a in [
            s["title"],
            s["x"],
            s["x_unit"],
            s["y"],
            s["unit"],
            s["counted_as"],
            *s["labels"].values(),
        ]
    )
    lang = p.get("figure_language", "auto")
    zh = lang == "zh" or (
        lang == "auto" and any("\u4e00" <= c <= "\u9fff" for c in labels + p["basis"])
    )
    want = labels + ("原始观测组间均值区间配对估计检验实际意义" if zh else "")
    family = font_choice("".join(sorted(set(want))))
    if family == "" and zh:
        zh = False
        family = font_choice("".join(sorted(set(labels))))
    font = ["DejaVu Sans"] + ([family] if family else [])
    mpl.rcParams.update(
        {
            "font.family": font,
            "font.size": 10,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.unicode_minus": False,
            "axes.grid": False,
            "text.parse_math": False,
            "svg.fonttype": "none",
            "svg.hashsalt": "auditstats-render-v2",
            "axes.formatter.useoffset": False,
            "savefig.facecolor": "white",
            "text.usetex": False,
        }
    )
    return zh, family


def clean_label(v):
    return " ".join(str(v).split())


def ticks(a, lo, hi, k=5, axis="x"):
    # Display tiny intervals and wide offsets without an undocumented origin change.
    grid = a.xaxis if axis == "x" else a.yaxis
    span = hi - lo
    maxabs = max(abs(lo), abs(hi))
    digits = 4 if not span else max(4, min(15, 3 + int(math.log10(max(1, maxabs / abs(span))))))
    grid.set_major_locator(MaxNLocator(nbins=k, steps=[1, 2, 2.5, 5, 10], min_n_ticks=2))
    grid.set_major_formatter(FuncFormatter(lambda x, _: f"{x:.{digits}g}" if x else "0"))
    grid.get_offset_text().set_visible(False)


def limits(values, pad=0.09):
    lo, hi = min(values), max(values)
    gap = (hi - lo) * pad if hi > lo else (abs(lo) * 0.09 or 1)
    return lo - gap, hi + gap


class Board:
    """Layout in physical points, with one coordinate system for the labels and the data."""

    def __init__(self, h, zh):
        self.w, self.h, self.zh = 672, h, zh
        self.fig = plt.figure(figsize=(self.w / 72, h / 72), dpi=216, facecolor="white")
        self.alerts = []
        self.boxes = []
        self.checks = []
        self.named = []
        self.renamed = []

    def tr(self, a, b):
        return a if self.zh else b

    def label(
        self, x, y, text, size=10, color=INK, heavy=False, anchor="left", width=None, minimum=8.6
    ):
        string = clean_label(text)
        obj = self.fig.text(
            x / self.w,
            1 - y / self.h,
            string,
            ha=anchor,
            va="center",
            fontsize=size,
            fontweight="bold" if heavy else "normal",
            color=color,
            parse_math=False,
        )
        self.named.append(obj)
        renderer = self.fig.canvas.get_renderer()
        actual = lambda: obj.get_window_extent(renderer).width * 72 / self.fig.dpi
        maxw = width if width is not None else self.w - x - 13
        if actual() > maxw:
            obj.set_fontsize(max(minimum, size * maxw / actual() * 0.98))
            if actual() > maxw + 0.15:
                self.alerts.append(
                    "Long label abbreviated; provide a shorter label: " + string[:60]
                )
                n = max(1, int(len(string) * maxw / actual()) - 2)
                obj.set_text(string[:n] + "…")
                while actual() > maxw and n > 1:
                    n -= 1
                    obj.set_text(string[:n] + "…")
        return obj

    def rule(self, y, left=19, right=653):
        self.fig.add_artist(
            Line2D(
                [left / self.w, right / self.w],
                [1 - y / self.h] * 2,
                transform=self.fig.transFigure,
                color=RULE,
                lw=0.65,
            )
        )

    def axes(self, x, y, width, height, strip=False):
        a = self.fig.add_axes(
            [x / self.w, 1 - (y + height) / self.h, width / self.w, height / self.h]
        )
        a.tick_params(colors=MUTED, labelsize=9, length=2.8, width=0.65, pad=4)
        for spine in a.spines.values():
            spine.set_color(RULE)
        a.set_axisbelow(True)
        if strip:
            a.set_yticks([])
            a.spines["left"].set_visible(False)
            a.xaxis.grid(visible=True, color=GRID, linewidth=0.62)
        else:
            a.yaxis.grid(visible=True, color=GRID, linewidth=0.62)
        return a

    def header(self, p, s):
        tr = self.tr
        count = s["included"]
        raw = s["in_scope"]
        a = tr(f"范围内纳入 {count}/{raw} 条", f"Retained {count}/{raw} in scope")
        if s["paired"]:
            a += tr(f"   ·   {s['unit_count']} 对", f"   ·   {s['unit_count']} pairs")
        if "observation_unit" in p:
            a += "   ·   " + p["observation_unit"]
        method = tr(*METHODS[s["method"]])
        if s["omnibus"]:
            o = s["omnibus"]
            name = "F" if "F" in o else "H"
            method += (
                "   "
                + name
                + " = "
                + num(o[name])
                + "   "
                + tr("原始 p ", "raw p ")
                + pvalue(o["p"], s["alpha"])
            )
        self.label(
            19, 21, s["title"], 17.5, INK, True, width=505 if self.needs_review else 628, minimum=12
        )
        if self.needs_review:
            self.label(653, 21, tr("待复核", "Review needed"), 10.2, RUST, True, "right", 114)
        self.label(19, 45, method, 10.2, MUTED, width=392)
        self.label(653, 45, a, 10.2, MUTED, False, "right", 232)
        self.rule(59)

    @classmethod
    def inspect_other(cls, fig):
        board = cls.__new__(cls)
        board.fig, board.alerts, board.boxes, board.checks = fig, [], [], []
        pixels = board.inspect()
        return pixels, board.alerts, len(board.boxes)

    def inspect(self):
        fig = self.fig
        fig.canvas.draw()
        w, h = fig.canvas.get_width_height()
        render = fig.canvas.get_renderer()
        seen = []
        # Locators create one extra tick beyond the axis at either end. Matplotlib
        # skips these during paint although Text.get_visible() can remain true.
        hidden = set()
        for ax in fig.axes:
            for axis in (ax.xaxis, ax.yaxis):
                lo, hi = sorted(axis.get_view_interval())
                tol = (hi - lo) * 1e-10
                for tick in axis.get_major_ticks() + axis.get_minor_ticks():
                    if not lo - tol <= tick.get_loc() <= hi + tol:
                        hidden.update((tick.label1, tick.label2))
        for t in fig.findobj(Text):
            if t in hidden or not t.get_visible() or not t.get_text().strip():
                continue
            bounds = t.get_window_extent(render)
            if bounds.width < 0.1 or bounds.height < 0.1:
                continue
            x, y, X, Y = bounds.extents
            if min(x, y, w - X, h - Y) < -1:
                self.alerts.append("Canvas overflow: " + t.get_text()[:65])
            for other, text in seen:
                if (
                    min(X, other.x1) - max(x, other.x0) > 1.8
                    and min(Y, other.y1) - max(y, other.y0) > 2
                ):
                    self.alerts.append("Check overlap: " + text[:35] + " / " + t.get_text()[:35])
            seen.append((bounds, t.get_text()))
            self.boxes.append([t.get_text(), *[round(float(c), 1) for c in bounds.extents]])
        for name, a, vals in self.checks:
            lo, hi = a.get_xlim()
            if not all(lo <= v <= hi for v in vals):
                self.alerts.append("Clipped mark: " + name)
        return [w, h]


def centered(board, x, y, value, width=104, emph=False, color=INK, size=10):
    return board.label(x, y, value, size, color, emph, "center", width)


def interval_text(row):
    ci = row.get("quartiles", row["ci"])
    return "[" + ", ".join(map(num, ci)) + "]" if ci is not None else None


def raw_panel(b, s, used, top, step):
    tr = b.tr
    gl = s["groups"][: s["shown_groups"]]
    h = step * len(gl)
    paired = s["paired"]
    ax = b.axes(140, top, 255, h, True)
    values = [float(e["y"]) for e in used]
    lo, hi = limits(values, 0.07)
    ax.set_xlim(lo, hi)
    ticks(ax, lo, hi)
    ax.set_ylim(len(gl) - 0.5, -0.5)
    b.label(19, top - 15, tr("A   原始观测", "A   Observations"), 11.4, BLUE, True, width=116)
    b.label(140, top - 15, f"{s['y']}  [{s['unit']}]", 10.2, MUTED, width=247)
    ordered = s["method"] in ("kruskal", "mannwhitney")
    headers = (
        [(445, "Q1", "Q1"), (531, "中位数", "Median"), (617, "Q3", "Q3")]
        if ordered
        else [(445, "均值", "Mean"), (531, "中位数", "Median"), (617, "标准差", "SD")]
    )
    for x, cn, en in headers:
        centered(b, x, top - 15, tr(cn, en), 76, False, MUTED, 9.6)
    rng = np.random.default_rng(s["seed"])
    links = {}
    for j, g in enumerate(gl):
        key = g["key"]
        data = [e for e in used if e["group"] == key]
        y = top + (j + 0.5) * step
        b.label(20, y - 5, g["label"], 10.6, INK, True, width=112)
        b.label(20, y + 7, "n=" + str(len(data)), 9, MUTED, width=112)
        for x, k in zip(
            (445, 531, 617), ("q1", "median", "q3") if ordered else ("mean", "median", "sd")
        ):
            centered(b, x, y, num(g[k]), 77, k == ("median" if ordered else "mean"))
        if not data:
            continue
        a = np.array([e["y"] for e in data], float)
        offset = np.zeros(len(a)) if paired else rng.uniform(-0.205, 0.205, len(a))
        yy = j - 0.085 + offset
        if paired:
            for xx, e in zip(a, data):
                links.setdefault(e["pair"], []).append((xx, j - 0.085))
        flags = np.array([e["flag_iqr"] for e in data], bool)
        size = 22 if len(a) <= 40 else 11 if len(a) < 200 else 5
        ax.scatter(
            a[~flags],
            yy[~flags],
            s=size,
            color=BLUE,
            alpha=0.71 if len(a) < 70 else 0.34,
            edgecolors="none",
            zorder=3,
        )
        if any(flags):
            ax.scatter(
                a[flags], yy[flags], s=max(22, size + 4), color=RUST, marker="x", lw=1.2, zorder=5
            )
        ax.plot(
            [g["q1"], g["q3"]], [j + 0.249] * 2, color=INK, lw=3, solid_capstyle="butt", zorder=5
        )
        ax.plot([g["median"]], [j + 0.249], "|", ms=7, mew=1.6, color=INK, zorder=6)
    for xy in links.values():
        if len(xy) == 2:
            ax.plot(*zip(*xy), color="#708697", lw=0.64, alpha=0.44, zorder=1)
    b.checks.append(("observations", ax, values))
    note = tr("短竖线为中位数，粗线为四分位距。", "Tick = median, thick line = middle 50%.")
    if paired:
        note += tr("  细线连接同一对象。", "  Lines join matched observations.")
    if s["n_flagged"]:
        n = s["n_flagged"]
        note += tr(f"  × 为 {n} 条保留的组内异常标记。", f"  × marks retained IQR flags (n={n}).")
    b.label(20, top + h + 30, note, 9.3, MUTED, width=631)


def effect_panel(b, s, top, step):
    tr = b.tr
    rows = s["rows"][: s["shown_rows"]]
    method = rows[0]["metric"]
    rank = method == "cliffs_delta"
    quartiles = method == "median"
    binary = method == "proportion_1"
    diff = method in ("cliffs_delta", "mean_diff")
    pct = f"{100 * s['interval_level']:.5g}%"
    suffix = " [" + s["unit"] + "]"
    heading = (
        tr("均差", "Mean difference") + suffix if diff else tr("组均值", "Group mean") + suffix
    )
    if rank:
        heading = tr("Cliff 效应量 δ", "Cliff's delta")
    if quartiles:
        heading = tr("组中位数", "Group median") + suffix
    if binary:
        heading = tr("取值为 1 的样本比例", "Proportion with value 1")
    if diff:
        heading += tr(
            "   ·   前组减后组" if not rank else "   ·   正值表示前组更常取大值",
            "   ·   first minus second"
            if not rank
            else "   ·   positive if first more often larger",
        )
    b.label(19, top - 32, "B   " + heading, 11.4, TEAL, True, width=387)
    ci_type = tr("百分位重抽样", "percentile bootstrap") if rank else tr("t", "t")
    if not diff:
        ci_type = "Wilson" if binary else tr("边际 t", "marginal t")
    b.label(
        653,
        top - 32,
        tr("中间 50% 的样本分布", "Middle 50% of observations")
        if quartiles
        else tr(f"逐项 {pct} {ci_type} 置信区间", f"Pointwise {pct} {ci_type} CI"),
        10.4,
        MUTED,
        False,
        "right",
        236,
    )
    right = 395 if diff else 450
    ax = b.axes(140, top, right - 140, step * len(rows), True)
    ax.set_ylim(len(rows) - 0.5, -0.5)
    vals = [0] if diff else []
    for row in rows:
        if row["estimate"] is not None:
            vals.append(row["estimate"])
        interval = row.get("quartiles", row["ci"])
        if interval is not None:
            vals.extend(interval)
    threshold = s.get("threshold")
    if threshold:
        v = threshold["absolute"]
        vals.extend([-v, v])
        ax.axvspan(-v, v, color="#DDECEA", zorder=0)
        for edge in [-v, v]:
            ax.axvline(edge, color=TEAL, ls=":", lw=0.86)
    lo, hi = (-1.08, 1.08) if rank else limits(vals)
    if binary:
        lo, hi = -0.01 * max(vals), min(hi, 1.01)
    ax.set_xlim(lo, hi)
    ticks(ax, lo, hi)
    if diff:
        ax.axvline(0, color="#4C626F", ls=(0, (3, 3)), lw=0.9, zorder=2)
    b.label(
        20,
        top - 10,
        tr("比较方向", "Comparison") if diff else tr("组别", "Group"),
        9.2,
        MUTED,
        width=110,
    )
    b.label(
        140,
        top - 10,
        tr("菱形为中位数，横线为四分位距", "Diamond = median, line = IQR")
        if quartiles
        else tr("菱形为估计值，横线为区间", "Diamond = estimate, line = CI"),
        9.2,
        MUTED,
        width=255,
    )
    mid = 471 if diff else 551
    centered(
        b,
        mid,
        top - 10,
        tr("中位数及四分位数", "Median [Q1, Q3]")
        if quartiles
        else tr("估计值和区间", "Estimate and CI"),
        155,
        False,
        MUTED,
        9.2,
    )
    local = s["within_tests"] > 1 and s["p_scope"] == "within_outcome"
    if diff:
        centered(
            b,
            600,
            top - 10,
            tr("原始 / Holm p", "Raw / Holm p") if local else tr("原始 p", "Raw p"),
            105,
            False,
            MUTED,
            9.2,
        )
    for j, v in enumerate(rows):
        cy = top + (j + 0.5) * step
        name = s["labels"][v["first"]]
        if diff:
            name += ("  vs  " if rank else "  −  ") + s["labels"][v["second"]]
        b.label(20, cy, name, 10.1, INK, True, width=113)
        interval = v.get("quartiles", v["ci"])
        if interval:
            ax.plot(interval, [j, j], color=TEAL, lw=1.85, marker="|", ms=7, mew=1.2, zorder=3)
        if v["estimate"] is not None:
            ax.plot(v["estimate"], j, "D", color=TEAL, mec="white", mew=0.6, ms=7.3, zorder=4)
        shown = num(v["estimate"])
        if binary:
            shown += f"  ({v['events']}/{v['n']})"
        centered(b, mid, cy - 5.8, shown, 176 if binary else 130, True, TEAL, 11.2)
        line = interval_text(v) or tr("区间不可估计", "CI unavailable")
        centered(b, mid, cy + 7, line, 145 if diff else 186, False, MUTED, 9.3)
        if diff:
            raw = pvalue(v["raw_p"], s["alpha"]).removeprefix("= ")
            if local:
                centered(b, 600, cy - 5.8, raw, 97, False, MUTED, 9.4)
                centered(
                    b,
                    600,
                    cy + 7,
                    pvalue(v["holm_p"], s["alpha"]).removeprefix("= "),
                    97,
                    True,
                    INK,
                    10.2,
                )
            else:
                centered(b, 600, cy, raw, 96, False, INK, 10.4)
    b.checks.append(("effects", ax, vals))
    notes = []
    if s["p_scope"] == "cross_endpoint_pending":
        notes.append(
            tr(
                "仅显示原始 p，跨终点结论须另查完整检验族。",
                "Raw p only. See the full family for cross-outcome decisions.",
            )
        )
    elif local:
        n = s["within_tests"]
        notes.append(
            tr(
                f"Holm 仅校正本终点的 {n} 项比较，区间未校正。",
                f"Holm across {n} comparisons within this outcome. Intervals are unadjusted.",
            )
        )
    elif diff:
        notes.append(tr("虚线为零效应。", "Dashed line marks zero effect."))
    elif quartiles:
        notes.append(
            tr(
                "四分位距表示样本离散程度，不能用作置信区间。",
                "Quartiles show sample spread. They do not measure precision.",
            )
        )
    elif binary:
        notes.append(
            tr(
                "逐组区间假定独立二项观测，不能用区间重叠判断组间差异。",
                "Independent binomial observations assumed. Use the omnibus test for group differences.",
            )
        )
    else:
        notes.append(
            tr(
                "各组区间仅描述均值精度，不用于判定组间差异。",
                "Do not infer group differences from overlap of marginal intervals.",
            )
        )
    if threshold:
        notes.append(
            tr(
                f"阴影为参考带 ±{threshold['absolute']:g} {s['unit']}。",
                f"Reference band ±{threshold['absolute']:g} {s['unit']}.",
            )
        )
    if rank and any(v["ci"] is None for v in rows):
        notes.append(tr("重抽区间不可估计。", "Bootstrap interval unavailable."))
    b.label(20, top + step * len(rows) + 31, "   ".join(notes), 9.25, MUTED, width=632)


def bins(values):
    # Bound before allocating edges. One extreme value can imply billions of FD bins.
    sturges = math.ceil(math.log2(len(values))) + 1
    lo, hi = np.percentile(values, [25, 75])
    width = 2 * (hi - lo) / len(values) ** (1 / 3)
    if not width or not np.ptp(values):
        return min(36, sturges) if np.ptp(values) else 1
    return min(36, max(sturges, math.ceil(min(36, float(np.ptp(values)) / float(width)))))


def continuous(b, s, used, stats):
    tr = b.tr
    y = np.asarray([e["y"] for e in used], float)
    row = s["rows"][0]
    unit = s["unit"]
    a = b.axes(65, 106, 245, 162)
    d = b.axes(391, 106, 245, 162)
    yl = s["y"] + " [" + unit + "]"
    pct = f"{100 * s['interval_level']:.5g}%"
    xl = yl
    right = yl
    left_axis = tr("频数", "Count")
    right_axis = tr("累计比例", "Cumulative fraction")
    if s["x"]:
        x = np.asarray([e["x"] for e in used], float)
        coords, cnt = np.unique(np.column_stack((x, y)), axis=0, return_counts=True)
        sym = min(27, 175 / np.sqrt(max(cnt)))
        a.scatter(
            *coords.T,
            s=sym * np.sqrt(cnt),
            color=BLUE,
            alpha=0.62 if len(y) < 100 else 0.46,
            edgecolors="none",
        )
        xl = (
            s["x"]
            + (" − (" + s["x_origin"] + ")" if s["x_origin"] is not None else "")
            + " ["
            + s["x_unit"]
            + "]"
        )
        left_axis = yl
        left = (
            tr("A   观测与拟合", "A   Observed and fitted")
            if row["metric"] != "rho"
            else tr("A   原始观测", "A   Observations")
        )
        assoc = stats["association"]
        if "slope" in assoc:
            pred = assoc["slope"] * x + assoc["intercept"]
            order = np.argsort(x)
            a.plot(x[order], pred[order], lw=1.6, color=RUST)
            d.scatter(pred, y - pred, s=17, alpha=0.58, color=TEAL, edgecolors="none")
            d.axhline(0, lw=1, ls=(0, (3, 3)), color=INK)
            right = tr("拟合值", "Fitted response") + " [" + unit + "]"
            right_axis = tr("残差", "Residual") + " [" + unit + "]"
            second = tr("B   残差与拟合值", "B   Residuals vs fitted")
        else:
            values, frequencies = np.unique(y, return_counts=True)
            second = tr("B   观测值频数", "B   Observed values") + f"   (n={len(y)})"
            if len(values) <= 12:
                loc = np.arange(len(values))
                bars = d.bar(loc, frequencies, width=0.67, color=TEAL)
                d.set_xticks(loc, [f"{v:.6g}" for v in values], rotation=24 if len(loc) > 7 else 0)
                d.set_ylim(0, 1.22 * max(frequencies))
                d.bar_label(bars, padding=2, color=INK, fontsize=9)
                if len(values) <= 7:
                    a.set_yticks(values)
            else:
                d.hist(y, bins=bins(y), color=TEAL)
            right_axis = tr("频数", "Count")
            d.yaxis.set_major_locator(MaxNLocator(integer=True, nbins=5))
        metric = {
            "rho": "Spearman ρ",
            "r": "Pearson r",
            "slope": tr("斜率", "Slope") + " [" + slope_unit(s) + "]",
        }[row["metric"]]
        note = tr(
            "重合点面积随频数增加。相关或拟合结果需要结合设计解释。",
            "Larger dots mark repeated coordinates. Association alone does not establish causation.",
        )
        if s["p_scope"] == "cross_endpoint_pending":
            note += tr("  跨终点判决另见检验族。", "  See family for adjusted decisions.")
    else:
        left = tr("A   原始分布", "A   Distribution")
        second = tr("B   经验累计分布", "B   Empirical CDF")
        a.hist(y, bins=bins(y), color=BLUE, rwidth=0.94)
        a.yaxis.set_major_locator(MaxNLocator(integer=True, nbins=5))
        values, counts = np.unique(y, return_counts=True)
        lo, hi = limits(values)
        d.step(
            [lo, *values, hi], [0, *np.cumsum(counts) / len(y), 1], where="post", color=TEAL, lw=1.9
        )
        a.set_xlim(lo, hi)
        d.set(xlim=(lo, hi), ylim=(0, 1.04))
        metric = tr("均值", "Mean") + " [" + unit + "]"
        v = stats["overall"]
        note = (
            tr("中位数", "Median")
            + " "
            + num(v["median"])
            + "    ·    "
            + tr("四分位数", "Quartiles")
            + f" [{num(v['q1'])}, {num(v['q3'])}] {unit}"
        )
    b.label(20, 80, left, 11.7, BLUE, True, width=300)
    b.label(354, 80, second, 11.7, TEAL, True, width=299)
    for axis, xname, yname in ((a, xl, left_axis), (d, right, right_axis)):
        axis.set_xlabel(xname, fontsize=9.7, color=MUTED, labelpad=6)
        axis.set_ylabel(yname, fontsize=9.7, color=MUTED, labelpad=7)
        axis.margins(x=0.07)
        if isinstance(axis.xaxis.get_major_locator(), mpl.ticker.AutoLocator):
            ticks(axis, *axis.get_xlim())
        if isinstance(axis.yaxis.get_major_locator(), mpl.ticker.AutoLocator):
            ticks(axis, *axis.get_ylim(), axis="y")
    b.rule(321)
    ci_label = interval_text(row)
    if ci_label:
        method = {
            "t": "t",
            "Fisher z": "Fisher z",
            "percentile bootstrap": tr("重抽样", "bootstrap"),
        }[row["ci_method"]]
        ci_label = f"{pct} {method} CI   " + ci_label
    else:
        ci_label = tr("区间不可估计", "CI unavailable")
    b.label(20, 342, metric + "  " + num(row["estimate"]), 11.9, INK, True, width=203)
    b.label(235, 342, ci_label, 11.1, TEAL, True, width=285)
    if "raw_p" in row:
        b.label(
            650,
            342,
            tr("原始 p ", "Raw p ") + pvalue(row["raw_p"], s["alpha"]),
            10.6,
            INK,
            False,
            "right",
            117,
        )
    b.label(20, 364, note, 9.6, MUTED, width=630)


def render_main(used, p, r, out):
    s = figure_spec(p, r, out)
    save(out / "figure.data.json", s)
    (out / "figure.caption.md").write_text(caption(s), encoding="utf8")
    zh, family = configure(p, s)
    if family == "":
        # Numeric estimates remain available even without a font for the source language.
        def safe(v, alias):
            return v if v is None or font_choice("".join(sorted(set(v)))) is None else alias

        s["title"] = safe(s["title"], "Outcome by study plan")
        for k in ("x", "y", "unit", "x_unit"):
            s[k] = safe(s[k], k + " (see caption)")
        for i, g in enumerate(s["groups"]):
            g["label"] = s["labels"][g["key"]] = safe(g["label"], "Group " + str(i + 1))
    if len({label_id(g["label"]) for g in s["groups"]}) != len(s["groups"]):
        raise ValueError("Fallback group names collide. Provide distinct readable plan labels.")
    partial = s["shown_groups"] < len(s["groups"]) or s["shown_rows"] < len(s["rows"])
    if s["group"]:
        stepa = 40 if len(s["groups"]) < 5 else 31
        stepb = 42 if len(s["rows"]) < 5 else 34
        bottom = 92 + stepa * s["shown_groups"]
        base = bottom + 91
        height = base + s["shown_rows"] * stepb + 48 + 20 * partial
    else:
        height = 385
    b = Board(height, zh)
    b.needs_review = bool(r.get("issues"))
    try:
        if family == "" or (p.get("figure_language") == "zh" and not zh):
            b.alerts.append(
                "Check fallback labels and units in caption. Requested font unavailable."
            )
        with warnings.catch_warnings(record=True) as trace:
            warnings.simplefilter("always")
            b.header(p, s)
            if s["group"]:
                raw_panel(b, s, used, 92, stepa)
                b.rule(bottom + 43)
                effect_panel(b, s, base, stepb)
                if partial:
                    b.label(
                        20,
                        height - 16,
                        b.tr(
                            "只展示计划的前几项，完整结果见图注。",
                            "First planned rows only. See caption for all.",
                        )
                        + f"  {s['shown_groups']}/{len(s['groups'])}  ·  {s['shown_rows']}/{len(s['rows'])}",
                        9.3,
                        RUST,
                        True,
                    )
                    b.alerts.append("Multiple pages recommended for the full group/contrast set")
            else:
                continuous(b, s, used, r)
            px = b.inspect()
            b.fig.savefig(out / "figure.png", dpi=b.fig.dpi)
            b.fig.savefig(out / "figure.svg", metadata={"Date": None, "Title": s["title"]})
        b.alerts.extend(
            sorted(
                set(
                    str(w.message)[:100]
                    for w in trace
                    if not issubclass(w.category, DeprecationWarning)
                )
            )
        )
        qa = dict(
            status="review" if b.alerts else "checked",
            alerts=sorted(set(b.alerts))[:30],
            canvas_px=px,
            dpi=b.fig.dpi,
            language="zh" if zh else "en",
            boxes_px_bottom_left=b.boxes,
            extent_checks=[x[0] for x in b.checks],
            scope="Main chart only. Agg text extents, horizontal mark bounds when listed, SVG text, PNG dimensions, digests. Inspect meaning and final display manually.",
            **file_metrics(out),
        )
        save(out / "figure.qa.json", qa)
        return qa["alerts"]
    finally:
        plt.close(b.fig)
