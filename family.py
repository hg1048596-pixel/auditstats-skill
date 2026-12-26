"""Bind predeclared tests across outcomes, verify evidence and adjust without dropping failed tests."""

import hashlib
import json
import sys
from collections import Counter, defaultdict
from decimal import Decimal
from itertools import combinations
from pathlib import Path

from check import parse, require, same, verify
from estimates import ci_t
from probabilities import corrected, decision_rule, rejected
from evidence import DECIMAL, normalized, read, reconcile, save, sha


def bh(ps):
    return list(map(float, corrected(ps, "bh")))


class _Test:
    """A checked contrast, omnibus or association and the records it actually used."""

    def __init__(self, path, plan, r, node):
        from assurance import table

        self.path, self.plan = path, plan
        self.source = r["source"]["sha256"], plan.get("table")
        self.comparison = r.get("comparison")
        # Simple OLS and Pearson test the same two-sided zero association.
        self.measures = sorted(plan[k] for k in ("x", "y") if k in plan)
        self.kind = "rank" if plan["method"] in ("spearman", "kruskal", "mannwhitney") else "linear"
        self.groups = (
            sorted([node["first"], node["second"]]) if "first" in node else sorted(r["by_group"])
        )
        self.rows = [d for d in table(path / "clean.csv") if d["group"] in self.groups]
        self.fields = {k[4:] for k in self.rows[0] if k.startswith("raw.")}
        self.varying = len({d["factor"] for d in self.rows}) > 1

    def identity(self):
        """Keep the original snapshot-local ID, including actual pair membership."""
        pairs = defaultdict(list)
        if self.plan.get("pair"):
            for d in self.rows:
                pairs[d["pair"]].append(int(d["record"]))
        identity = [
            *self.source,
            self.measures,
            self.kind,
            self.plan.get("group"),
            self.groups,
            sorted(sorted(g) for g in pairs.values()),
            sorted(int(d["record"]) for d in self.rows),
            sorted((int(d["record"]), d["factor"]) for d in self.rows) if self.varying else [],
        ]
        return hashlib.sha256(
            json.dumps(identity, ensure_ascii=False, separators=(",", ":")).encode()
        ).hexdigest()


def hypothesis_id(path, plan, r, node):
    return _Test(path, plan, r, node).identity()


def _mirror_maps(tests):
    """Bind aliases to a snapshot AND table. Replay projections before using their maps."""
    links = {}
    for t in {t.path: t for t in tests}.values():
        p = t.plan
        if not t.comparison:
            continue
        spec = p["compare"]
        name = spec["path"]
        require(name in parse(t.path / "sha256.json"), "Untracked comparison snapshot")
        mirror = t.path / name
        target = sha(mirror), spec["table"]
        fields, data, _ = read(
            t.path / p["source"], p.get("table"), p.get("delimiter"), p.get("encoding", "utf-8-sig")
        )
        actual = reconcile(fields, data, mirror, spec, set(p.get("missing", [])), p)
        for key in ("table", "map", "numeric", "equal_on_projection", "mixed_mirror_ids"):
            require(actual[key] == t.comparison[key], "Mirror reconciliation drift: " + key)
        # A partial/disagreeing projection identifies column names only. Always compare
        # the two analyses' selected records below, never infer equal samples from a map.
        for left, right in actual["map"].items():
            for a, b, x, y in ((t.source, target, left, right), (target, t.source, right, left)):
                mapping = links.setdefault((a, b), {})
                require(mapping.setdefault(x, y) == y, "Conflicting mirror aliases for " + x)
    return links


def _subjects(p):
    pair = p.get("pair", [])
    return set(p.get("key", [])) | ({pair} if isinstance(pair, str) else set(pair))


def _sample(t, columns, convert):
    """Unordered observations (or unordered intact pairs), preserving multiplicity."""
    p = t.plan
    pairs = defaultdict(list)
    sample = Counter()
    for row in t.rows:
        ids = json.loads(row["id_values"]) if row["id_values"] else {}
        values = []
        for k, role in columns:
            raw = row["raw." + k]
            if role == "measure":
                factor = row["factor"] if convert and k == p["y"] else 1
                value = normalized(raw, factor)
            elif role == "id":
                value = ids.get(k, raw)
            elif role == "numeric" and DECIMAL.fullmatch(raw.strip()):
                value = Decimal(raw.strip())
            elif (
                role == "other"
                and DECIMAL.fullmatch(raw)
                and not (len(raw) > 1 and raw[0] == "0" and raw[1].isdigit())
            ):
                value = Decimal(raw)
            else:
                value = raw
            values.append(value)
        if p.get("pair"):
            pairs[row["pair"]].append(tuple(values))
        else:
            sample[tuple(values)] += 1
    # A multiset of multisets retains the association between the two group readings.
    sample.update(frozenset(Counter(pair).items()) for pair in pairs.values())
    return sample


def _same_across_sources(a, b, links):
    if (
        a.source == b.source
        or a.kind != b.kind
        or a.groups != b.groups
        or len(a.rows) != len(b.rows)
        or bool(a.plan.get("pair")) != bool(b.plan.get("pair"))
    ):
        return False
    aliases = links.get((a.source, b.source), {})
    occupied = set(aliases.values())
    columns = {
        k: aliases.get(k, k)
        for k in sorted(a.fields)
        if (k in aliases or k not in occupied) and aliases.get(k, k) in b.fields
    }
    # Do not infer column aliases from equal measurements or statistics.
    if not set(a.measures) <= set(columns) or sorted(columns[k] for k in a.measures) != b.measures:
        return False
    g, h = a.plan.get("group"), b.plan.get("group")
    if (g is None) != (h is None) or columns.get(g) != h:
        return False
    ida, idb = _subjects(a.plan), _subjects(b.plan)
    if not ida <= set(columns) or not idb <= set(columns.values()):
        return False
    # Compare the actual sample after scope/QC, not the spelling of the predicates.
    # Without explicit identifiers use the whole matched row, not just its outcome.
    left, right = [], []
    for k, v in columns.items():
        if k in a.measures:
            role = "measure"
        elif k in ida or v in idb:
            role = "id"
        elif k == g:
            role = "text"
        elif ida or idb:
            # Observed subject identities, grouping and measurements already describe
            # the selected sample. A different spelling of a filter adds no new test.
            continue
        elif (a.comparison and k in a.comparison.get("numeric", [])) or (
            b.comparison and v in b.comparison.get("numeric", [])
        ):
            role = "numeric"
        else:
            role = "other"
        left.append((k, role))
        right.append((v, role))
    if not (ida or idb or aliases) and len(columns) < max(len(a.fields), len(b.fields)):
        return False
    if _sample(a, left, True) == _sample(b, right, True):
        return True
    # Unit labels and a single common scale factor cannot create a second zero test.
    return not (a.varying or b.varying) and _sample(a, left, False) == _sample(b, right, False)


def check_nonmember(folder, plan, run, node, family):
    """Prevent reporting an alias of a checked family member outside the family."""
    candidate = _Test(folder, plan, run, node)
    identity = candidate.identity()
    message = (
        "This hypothesis already belongs to the family. Use its original run and family scope."
    )
    tests = []
    root = folder.parent.resolve()
    for entry in family["results"].values():
        require(identity != entry["hypothesis_id"], message)
        relative, _, where = entry["source"].partition("#/")
        path = (root / relative).resolve()
        require(
            root in path.parents and sha(path / "stats.json") == entry["sha256"], "Family drift"
        )
        r = parse(path / "stats.json")
        obj = r
        for part in where.split("/"):
            obj = obj[int(part)] if isinstance(obj, list) else obj[part]
        tests.append(_Test(path, parse(path / "plan.json"), r, obj))
    if any(t.source != candidate.source for t in tests):
        links = _mirror_maps(tests + [candidate])
        require(not any(_same_across_sources(candidate, t, links) for t in tests), message)


def evaluate(root, spec):
    root = Path(root).resolve()
    require(
        spec.get("case_id") is not None and spec.get("basis"), "case_id and family basis required"
    )
    method = spec.get("adjust", "holm")
    require(
        not set(spec) - {"case_id", "basis", "adjust", "members", "alpha", "reject_if"},
        "Unknown family key",
    )
    rule = decision_rule(spec)
    require(method in ("holm", "bonferroni", "bh"), "choose holm, bonferroni or bh")
    members = spec["members"]
    require(isinstance(members, dict) and members, "Expected named family members")
    m = len(members)
    alpha = spec.get("alpha", 0.05)
    require(type(alpha) in (int, float) and 0 < alpha < 1, "Invalid family alpha")
    rows = {}
    seen = set()
    checked = {}
    identities = set()
    tests = {}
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
        require(same(r["case_id"], spec["case_id"]), "Cross-case family: " + name)
        require(r["alpha"] == alpha, "Mismatched confidence level")
        key = where.split("/")
        if len(key) == 2 and key[0] == "contrasts" and key[1].isdecimal():
            node = r["contrasts"][int(key[1])]
            address = "contrasts/" + str(int(key[1]))
            require(where == address, "Use a canonical contrast index")
        else:
            require(
                where in ("omnibus", "association"),
                "Use an unadjusted hypothesis, not a p value from another family",
            )
            node = r[where]
            address = where
        require(relative == path.relative_to(root).as_posix(), "Use canonical family source paths")
        require((path, address) not in seen, "Repeated comparison: " + ref)
        seen.add((path, address))
        # A renamed run, swapped group order or different comparison index does not
        # create another hypothesis. Do not identify a hypothesis by its p value.
        plan = parse(path / "plan.json")
        test = tests[name] = _Test(path, plan, r, node)
        identity = test.identity()
        require(identity not in identities, "Repeated hypothesis across analysis aliases: " + name)
        identities.add(identity)
        p = node.get("p")
        require(type(p) in (float, int) and 0 <= p <= 1, "No valid p: " + ref)
        entry = dict(
            source=ref,
            outcome=plan["y"],
            hypothesis_id=identity,
            sha256=sha(path / "stats.json"),
            p=p,
            test=node["test"],
            run_status=r["status"],
            issues=r["issues"],
        )
        if "p_ratio" in node:
            entry["p_ratio"] = node["p_ratio"]
        for field in (
            "mc_interval99",
            "p_method",
            "mc_se_approx",
            "seed",
            "permutations",
            "extreme",
        ):
            if field in node:
                entry[field] = node[field]
        if "slope" in node and r["method"] == "pearson":
            entry.update(
                estimate=node["r"],
                estimand="Pearson r",
                unit="Pearson r",
                pointwise_ci=node["fisher_r_ci"],
            )
        elif "mean_diff" in node or "slope" in node:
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
                str(node["n1"]) + " pairs"
                if "dz" in node
                else str(node["n1"]) + " / " + str(node["n2"])
            )
        if "mean_diff" in node:
            entry["unit"] = r["unit"]
        elif "slope" in node and r["method"] != "pearson":
            entry["unit"] = r["unit"] + "/(" + parse(path / "plan.json")["x_unit"] + ")"
        elif "estimand" not in entry:
            for key, boot, label in [
                ("cliffs_delta", "delta_boot", "Cliff δ"),
                ("rho", "rho_boot", "Spearman ρ"),
                ("eta2_descriptive", "eta2_boot", "η² (descriptive)"),
                ("rank_eta2_H", "rank_eta2_boot", "η²_H"),
            ]:
                if key in node:
                    entry.update(
                        estimate=node[key],
                        estimand=label,
                        unit=label,
                        pointwise_ci=node[boot]["ci"],
                    )
                    if key == "cliffs_delta":
                        entry.update(first=node["first"], second=node["second"])
                    break
            require("estimand" in entry, "Unknown effect metric")
        rows[name] = entry
    if len({t.source for t in tests.values()}) > 1:
        links = _mirror_maps(tests.values())
        for (a, left), (b, right) in combinations(tests.items(), 2):
            require(
                not _same_across_sources(left, right, links),
                f"Repeated hypothesis across sources: {a}, {b}. Check sample IDs, filters and "
                "mirror aliases. Use compare for verification and count each hypothesis once.",
            )
    adj = corrected(rows.values(), method)
    bonf = corrected(rows.values(), "bonferroni")
    counted = all("p_ratio" in e for e in rows.values())
    for e, a, b in zip(rows.values(), adj, bonf):
        if counted:
            e["adjusted_p_ratio"] = [a.numerator, a.denominator]
        e.update(
            adjusted_p=float(a),
            reject=rejected(a, dict(alpha=alpha, reject_if=rule)),
            p_bonferroni=float(b),
        )
    from sensitivity import family_alternatives

    alternatives = family_alternatives(rows, checked, root, spec, parse)
    from probabilities import simulation_risk

    unstable = simulation_risk(rows, spec)
    review = (
        bool(unstable)
        or any(e["run_status"] == "review" for e in rows.values())
        or any(a["status"] != "computed" for a in alternatives.values())
    )
    return dict(
        case_id=spec["case_id"],
        basis=spec["basis"],
        adjust=method,
        reject_if=rule,
        alpha=alpha,
        m=m,
        status="review" if review else "computed",
        sensitivity=alternatives,
        mc_review=unstable,
        coverage={
            "pointwise": 1 - alpha,
            "bonferroni_per_interval": 1 - alpha / m,
            "simultaneous_lower_bound": 1 - alpha,
            "note": "Bonferroni intervals apply to listed t contrasts/slopes only. They do not invert Holm or BH.",
        },
        results=rows,
    )


def family_report(dest, result):
    from report import safe, fmt, ci, probability, simulation_note
    from evidence import writecsv

    method = {"holm": "Holm", "bh": "Benjamini–Hochberg", "bonferroni": "Bonferroni"}[
        result["adjust"]
    ]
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
        f"当调整后的 p {'≤' if result['reject_if'] == '<=' else '＜'} α 时拒绝，判定先于显示舍入。未拒绝不能说明无效或等效。review 需先处理下列限制。",
        "",
        f"|假设及方向|样本|估计及单位|原始 p|{method} p|族内判断|点态 {level:g}% CI|Bonferroni {wide:g}% CI|",
        "|---|---|---:|---:|---:|---|---|---|",
    ]
    rows = []
    audit = []
    for name, e in result["results"].items():
        label = safe(name) + "（" + safe(e["outcome"]) + "）"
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
            f"|{label}|{e['sample']}|{estimate}|{probability(e['p'], alpha)}|{probability(e['adjusted_p'], alpha)}|{decision}|{ci(e['pointwise_ci'])}|{wide_ci}|"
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
                result["reject_if"],
                alpha,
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
        if "p_method" in e:
            audit.append("- " + safe(e["p_method"]) + "。" + simulation_note(e))
        if name in result["mc_review"]:
            audit.append("- Monte Carlo 误差可能改变该项校正后的判决，待更精确复算。")
        if "p_ratio" in e:
            x, y = e["p_ratio"]
            if len(str(y)) <= 50:
                audit.append(f"- 原始 p 计数比为 {x}/{y}。")
        if "adjusted_p_ratio" in e:
            x, y = e["adjusted_p_ratio"]
            if len(str(y)) <= 50:
                audit.append(f"- 调整后 p 的分数表示为 {x}/{y}。")
    lines += [
        "",
        f"仅 t 均差与斜率列出按 m 分配的 Bonferroni 区间。在单项区间有效的前提下，这些区间同时覆盖至少 {level:g}%。不能当作 Holm 或 BH 的反演区间。η²、Cliff δ、ρ 的重抽区间为点态，无法可靠估计时留空。",
        "",
    ]
    metrics = {e["estimand"] for e in result["results"].values()}
    if result["adjust"] == "bh":
        lines += [
            "BH 在检验独立或满足相应正依赖条件时控制错误发现率。它不保证每个发现都正确，也不控制至少一次误拒绝的概率。",
            "",
        ]
    if "Cliff δ" in metrics:
        lines += [
            "Cliff δ 是第一组大于第二组的概率减去小于的概率。它反映随机优势，不能直接解释为中位数差。完全分离时重抽区间可能退化。",
            "",
        ]
    if metrics.intersection({"Cliff δ", "η²_H", "Spearman ρ"}):
        lines += ["秩置换检验要求原假设下观测可交换。秩统计的点态重抽区间不反演置换检验。", ""]
    if "η² (descriptive)" in metrics:
        lines += [
            "η² 是描述量。零边界附近，组内重抽的百分位区间覆盖不可靠，不能用排除零来判定总体差异。",
            "",
        ]
    if "Pearson r" in metrics:
        lines += ["Pearson r 为无量纲相关，采用 Fisher z 近似点态区间。相关本身不能说明因果。", ""]
    if result["sensitivity"]:
        lines += [
            "## 同一检验族的敏感性分析",
            "",
            "按规则逐项重算，未指定该规则的终点保持原样。样本数按记录计，配对的两次读数分别计数。以下结果不替代主分析。",
            "",
        ]
    for rule, test in result["sensitivity"].items():
        lines += [f"**{safe(rule)}** · {test['status']}", ""]
        for name, n in test["sample"].items():
            lines.append(
                f"- {safe(name)}，全分析记录 {n['main']} → {n['alternative']}，该检验样本 {n['main_test']} → {n['alternative_test'] or '不可用'}，{n['state']}"
            )
        if test["status"] == "partial":
            lines += [
                "- 以下成员无法估计，保留完整检验族，停止本次备选校正。 "
                + "、".join(map(safe, test["unavailable"])),
                "",
            ]
            continue
        for name, row in test["results"].items():
            before = result["results"][name]
            if name in test.get("mc_review", []):
                lines.append(f"- {safe(name)} 的备选校正判决对模拟误差敏感，须复核。")
            note = " **校正后判决改变，需复核**" if name in test["changed"] else ""
            lines.append(
                f"- {safe(name)}，{method} p {fmt(before['adjusted_p'])} → {fmt(row['adjusted_p'])}，备选分析{'拒绝' if row['reject'] else '未拒绝'}原假设。{note}"
            )
        lines.append("")
    lines += ["## 证据与限制", *audit]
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
            "reject_if",
            "alpha",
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
