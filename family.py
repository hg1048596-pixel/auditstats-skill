"""Bind predeclared tests across outcomes, verify evidence and adjust without dropping failed tests."""

import math
import sys
from pathlib import Path

from check import parse, require, verify
from estimates import ci_t, holm
from evidence import save, sha


def bh(ps):
    m = len(ps)
    ordered = sorted(range(m), key=ps.__getitem__)
    q = [1.0] * m
    bound = 1.0
    for i in range(m - 1, -1, -1):
        j = ordered[i]
        bound = min(bound, ps[j] * m / (i + 1))
        q[j] = bound
    return q


def evaluate(root, spec):
    root = Path(root).resolve()
    require(spec.get("case_id") is not None and spec.get("basis"), "case_id and family basis required")
    method = spec.get("adjust", "holm")
    require(method in ("holm", "bonferroni", "bh"), "choose holm, bonferroni or bh")
    members = spec["members"]
    require(isinstance(members, dict) and members, "Expected named family members")
    m = len(members)
    alpha = spec.get("alpha", 0.05)
    require(0 < alpha < 1, "Invalid family alpha")
    rows = {}
    seen = set()
    checked = {}
    for name, ref in members.items():
        relative, sep, where = ref.partition("#/")
        path = (root / relative).resolve()
        require(
            sep and root in path.parents and not Path(relative).is_absolute(),
            "Expected run#/contrasts/0 or run#/omnibus or run#/association",
        )
        if path not in checked:
            verify(path)
            checked[path] = parse(path / "stats.json")
        r = checked[path]
        require(r["case_id"] == spec["case_id"], "Cross-case family: " + name)
        require(math.isclose(r["alpha"], alpha, abs_tol=1e-14, rel_tol=0), "Mismatched confidence level")
        key = where.split("/")
        if len(key) == 2 and key[0] == "contrasts" and key[1].isdecimal():
            node = r["contrasts"][int(key[1])]
            address = "contrasts/" + str(int(key[1]))
        else:
            require(
                where in ("omnibus", "association"),
                "Use an unadjusted hypothesis, not a p value from another family",
            )
            node = r[where]
            address = where
        require((path, address) not in seen, "Repeated comparison: " + ref)
        seen.add((path, address))
        p = node.get("p")
        require(type(p) in (float, int) and 0 <= p <= 1, "No valid p: " + ref)
        entry = dict(
            source=ref,
            sha256=sha(path / "stats.json"),
            p=p,
            test=node["test"],
            run_status=r["status"],
            issues=r["issues"],
        )
        if "mean_diff" in node or "slope" in node:
            estimate = node.get("mean_diff", node.get("slope"))
            entry.update(
                estimate=estimate,
                estimand="mean_diff" if "mean_diff" in node else "slope",
                pointwise_ci=ci_t(estimate, node["se"], node["df"], alpha),
                bonferroni_ci=ci_t(estimate, node["se"], node["df"], alpha / m),
            )
            if "first" in node:
                entry.update(first=node["first"], second=node["second"])
        entry["warnings"] = r.get("warnings", [])
        entry["sample"] = str(r["overall"]["n"])
        if "first" in node:
            entry["sample"] = (
                str(node["n1"]) + " pairs" if "dz" in node else str(node["n1"]) + " / " + str(node["n2"])
            )
        if "mean_diff" in node:
            entry["unit"] = r["unit"]
        elif "slope" in node:
            entry["unit"] = r["unit"] + "/(" + parse(path / "plan.json")["x_unit"] + ")"
        else:
            for key, boot, label in [
                ("cliffs_delta", "delta_boot", "Cliff δ"),
                ("rho", "rho_boot", "Spearman ρ"),
                ("eta2_descriptive", "eta2_boot", "η² (descriptive)"),
                ("rank_eta2_H", "rank_eta2_boot", "η²_H"),
            ]:
                if key in node:
                    entry.update(
                        estimate=node[key], estimand=label, unit=label, pointwise_ci=node[boot]["ci"]
                    )
                    if key == "cliffs_delta":
                        entry.update(first=node["first"], second=node["second"])
                    break
            require("estimand" in entry, "Unknown effect metric")
        rows[name] = entry
    ps = [e["p"] for e in rows.values()]
    adj = holm(ps) if method == "holm" else bh(ps) if method == "bh" else [min(1.0, m * p) for p in ps]
    for e, a in zip(rows.values(), adj):
        e.update(adjusted_p=a, reject=a < alpha, p_bonferroni=min(1.0, e["p"] * m))
    return dict(
        case_id=spec["case_id"],
        basis=spec["basis"],
        adjust=method,
        alpha=alpha,
        m=m,
        status="review" if any(e["run_status"] == "review" for e in rows.values()) else "computed",
        coverage={
            "pointwise": 1 - alpha,
            "bonferroni_per_interval": 1 - alpha / m,
            "simultaneous_lower_bound": 1 - alpha,
            "note": "Bonferroni intervals apply to listed t contrasts/slopes only. They do not invert Holm or BH.",
        },
        results=rows,
    )


def family_report(dest, result):
    from report import safe, fmt, ci, probability
    from evidence import writecsv

    method = {"holm": "Holm", "bh": "Benjamini–Hochberg", "bonferroni": "Bonferroni"}[result["adjust"]]
    alpha = result["alpha"]
    level = 100 * (1 - alpha)
    wide = 100 * (1 - alpha / result["m"])
    lines = [
        f"# {safe(result['case_id'])} · 跨终点检验",
        "",
        safe(result["basis"]),
        "",
        f"**{method}** · m = {result['m']} · α = {alpha:g} · {result['status']}",
        "",
        "以调整后的 p 与 α 比较。未拒绝不能说明无效或等效。review 需先处理下列限制。",
        "",
        f"|假设及方向|样本|估计及单位|原始 p|{method} p|族内判断|点态 {level:g}% CI|Bonferroni {wide:g}% CI|",
        "|---|---|---:|---:|---:|---|---|---|",
    ]
    rows = []
    audit = []
    for name, e in result["results"].items():
        label = safe(name)
        if "first" in e:
            label += (
                " · " + safe(e["first"]) + " − " + safe(e["second"])
                if e["estimand"] == "mean_diff"
                else " · " + safe(e["first"]) + " vs " + safe(e["second"])
            )
        decision = "拒绝" if e["reject"] else "未拒绝"
        estimate = fmt(e["estimate"]) + " " + safe(e["unit"])
        wide_ci = ci(e.get("bonferroni_ci")) if "bonferroni_ci" in e else "不适用"
        lines.append(
            f"|{label}|{e['sample']}|{estimate}|{probability(e['p'])}|{probability(e['adjusted_p'])}|{decision}|{ci(e['pointwise_ci'])}|{wide_ci}|"
        )
        rows.append(
            [
                name,
                e["source"],
                e["test"],
                e["sample"],
                e["estimand"],
                e["estimate"],
                e["unit"],
                e["p"],
                method,
                e["adjusted_p"],
                e["reject"],
                *(e["pointwise_ci"] or [None, None]),
                *(e.get("bonferroni_ci") or [None, None]),
            ]
        )
        audit += [
            "",
            f"### {safe(name)}",
            "",
            f"{safe(e['test'])} · {safe(e['estimand'])} · `{safe(e['source'])}`",
            "",
        ]
        audit.extend("- " + safe(x) for x in e["issues"] + e["warnings"])
    lines += [
        "",
        f"仅 t 均差与斜率列出按 m 分配的 Bonferroni 区间。在单项区间有效的前提下，这些区间同时覆盖至少 {level:g}%。不能当作 Holm 或 BH 的反演区间。其余效应量如 η²、Cliff δ、ρ 列出点态重抽区间。",
        "",
        "## 证据与限制",
        *audit,
    ]
    writecsv(
        dest.with_suffix(".csv"),
        [
            "hypothesis",
            "source",
            "test",
            "sample",
            "estimand",
            "estimate",
            "unit",
            "p_raw",
            "adjust",
            "p_adjusted",
            "reject",
            "point_lo",
            "point_hi",
            "bonf_lo",
            "bonf_hi",
        ],
        rows,
    )
    dest.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf8")


def build(specfile, dest):
    dest = Path(dest)
    spec = parse(specfile)
    result = evaluate(dest.parent, spec)
    result["spec"] = spec
    family_report(dest, result)
    save(dest, result)
    print(result["status"], result["adjust"], "m =", result["m"], dest)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("family.py SPEC.json OUT/family.json")
    build(*sys.argv[1:])
