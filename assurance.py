"""Independent arithmetic and cross-file checks for an AuditStats run. Only read local snapshots."""

import csv
import math
import sys
from collections import Counter
from itertools import combinations
from pathlib import Path
from statistics import mean, median, stdev
from tempfile import TemporaryDirectory

from evidence import clean, read, sha


def need(test, message):
    if not test:
        raise ValueError(message)


def near(a, b, name, atol=1e-10):
    need(
        type(a) in (int, float)
        and type(b) in (int, float)
        and math.isfinite(a)
        and math.isfinite(b)
        and math.isclose(a, b, rel_tol=2e-8, abs_tol=atol),
        name + " mismatch",
    )


def table(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = csv.reader(f, strict=True)
        header = next(rows)
        need(
            all(v.strip() for v in header) and len(set(header)) == len(header),
            "Missing or duplicate column in " + path.name,
        )
        out = []
        for i, row in enumerate(rows, 2):
            need(len(row) == len(header), f"{path.name} row {i} has wrong width")
            out.append(dict(zip(header, row)))
        return out


def source_check(folder, p, r, records, groups, manifest):
    """Compare every input cell and reproduce the inclusion decisions, including excluded rows."""
    need(p["source"] in manifest and r["source"]["snapshot"] == p["source"], "Source name")
    fields, data, _ = read(
        folder / p["source"], p.get("table"), p.get("delimiter"), p.get("encoding", "utf-8-sig")
    )
    replay = clean(fields, data, p)
    need(len(data) == len(replay) == len(records), "Source row count")
    for i, (original, cell, row) in enumerate(zip(data, replay, records), 1):
        expected = {"raw." + k: v for k, v in original.items()}
        expected.update(cell, reasons="|".join(cell["reasons"]))
        for k, value in expected.items():
            if k != "flag_iqr":
                need(
                    row.get(k) == ("" if value is None else str(value)),
                    f"Source or cleaning drift at record {i} field {k}",
                )
    f = r["flow"]
    need(
        Counter(x for e in replay for x in e["reasons"]) == f["all_reasons_overlap"],
        "Overlapping reasons",
    )
    need(sum(e["flag_iqr"] == "True" for e in records) == f["flagged_retained"], "IQR flags")
    need(
        sum(e.get("flag_delta_iqr") == "True" for e in records)
        == 2 * f["flagged_difference_pairs"],
        "Pair flags",
    )
    grouped = Counter(e["group"] for e in records)
    by_label = r["flow_by_label"]
    need(set(by_label) == set(grouped), "Unexpected or missing label in sample flow")
    used_counts = Counter(e["group"] for e in replay if e["used"])
    first = Counter((e["group"], e["reasons"][0]) for e in replay if e["reasons"])
    all_reasons = Counter((e["group"], reason) for e in replay for reason in e["reasons"])
    for label, n in grouped.items():
        counts = by_label[label]
        need(
            counts["raw"] == n and counts["included"] == used_counts[label],
            "Group flow differs from ledger",
        )
        near(counts["excluded_fraction"], 1 - used_counts[label] / n, "Group loss")
        for field, totals in (("first_reason", first), ("all_reasons_overlap", all_reasons)):
            expected = {
                code: totals[label, code]
                for code in f["all_reasons_overlap"]
                if (label, code) in totals
            }
            need(counts[field] == expected, "Group exclusion reasons differ from ledger")
    sql = table(folder / "audit.csv")
    need(Counter(row["label"] for row in sql) == Counter(grouped.keys()), "SQL group multiset")
    for q in sql:
        key = q["label"]
        a = groups.get(key, [])
        need(
            int(q["raw_n"]) == grouped[key]
            and int(q["observed_n"]) == int(q["included_n"]) == len(a),
            "SQL count mismatch",
        )
        if a:
            near(float(q["min_y"]), min(a), "SQL min")
            near(float(q["max_y"]), max(a), "SQL max")
            near(
                float(q["avg_y"]),
                mean(a),
                "SQL mean",
                max(map(abs, a)) * len(a) * sys.float_info.epsilon,
            )
        else:
            need(not any(q[k] for k in ("min_y", "max_y", "avg_y")), "SQL nonempty excluded cell")
    need(
        {k for k, a in groups.items() if a} == {k for k, a in r["by_group"].items() if a["n"]},
        "Incomplete set of groups",
    )
    full = [x for a in groups.values() for x in a]
    if p["method"] in ("mannwhitney", "kruskal"):
        flat = [k for k in r["by_group"] if len(set(groups[k])) == 1]
        need(len(set(full)) > 1 and flat == r.get("constant_groups", []), "Unverified rank spread")
        if flat:
            need(
                r["status"] == "review" and any("组内恒定" in s for s in r["issues"]),
                "Missing constant group warning",
            )
    if p["method"] in ("mannwhitney", "kruskal") and len(set(full)) <= 12:
        values = sorted(set(full))
        expected = {k: [[v, groups[k].count(v)] for v in values] for k in r["by_group"]}
        need(r.get("grade_counts") == expected, "Grade frequencies differ from the ledger")
    for d, a in [(r["overall"], full)] + [(v, groups[k]) for k, v in r["by_group"].items()]:
        if not a:
            continue
        near(d["mean"], mean(a), "Descriptive mean")
        near(d["median"], median(a), "Descriptive median")
        near(d["min"], min(a), "Descriptive min")
        near(d["max"], max(a), "Descriptive max")
        if p["method"] == "describe":
            need(d["n"] == len(a), "Descriptive n")
            if len(a) > 1:
                near(d["sd"], stdev(a), "Descriptive SD")
            if len(a) < 2 or min(a) == max(a):
                need(d["mean_t_ci"] is None, "Undefined interval presented as finite")
            else:
                from scipy.special import stdtrit

                h = -float(stdtrit(len(a) - 1, p["alpha"] / 2)) * stdev(a) / math.sqrt(len(a))
                lo, hi = d["mean_t_ci"]
                near(lo, mean(a) - h, "Descriptive CI lower")
                near(hi, mean(a) + h, "Descriptive CI upper")
    for k, d in r["by_group"].items():
        actual = [int(e["record"]) for e in records if e["group"] == k and e["flag_iqr"] == "True"]
        need(actual == d.get("flagged_records", []), "IQR flag identity")


def check_numbers(p, r):
    method = p["method"]
    contrasts = r.get("contrasts", [])
    levels = list(r["by_group"])
    if p.get("levels"):
        need(levels == p["levels"], "Level order mismatch")
    group_test = method in (
        "anova",
        "welch_anova",
        "kruskal",
        "welch",
        "paired",
        "pooled",
        "mannwhitney",
    )
    planned = p.get("contrasts")
    if planned is None:
        planned = [list(z) for z in combinations(levels, 2)] if group_test else []
    need(planned == [[c["first"], c["second"]] for c in contrasts], "Missing or reversed contrasts")
    need(
        ("omnibus" in r) == (method in ("anova", "welch_anova", "kruskal")),
        "Omnibus result mismatch",
    )
    need(
        ("association" in r) == (method in ("ols", "pearson", "spearman")),
        "Association result mismatch",
    )
    need(not (r["status"] == "computed" and (r["issues"] or r["warnings"])), "Review flags hidden")
    from probabilities import inference_notes

    need(set(inference_notes(p, r)).issubset(r["issues"]), "Missing inference warning")
    for node in [r.get("association", {}), r.get("omnibus", {}), *contrasts]:
        if "Monte Carlo" in node.get("p_method", ""):
            from scipy.special import betaincinv

            h, n = node["extreme"], node["permutations"]
            need(
                [h + 1, n + 1] == node["p_ratio"] and 0 <= h <= n and n > 0,
                "Inconsistent permutation counts",
            )
            lo, hi = node["mc_interval99"]
            near(lo, 0 if h == 0 else float(betaincinv(h, n - h + 1, 0.005)), "Monte Carlo lower")
            near(hi, 1 if h == n else float(betaincinv(h + 1, n - h, 0.995)), "Monte Carlo upper")
    for e in contrasts:
        if "mean_diff" not in e:
            need(
                method in ("mannwhitney", "kruskal") and "cliffs_delta" in e,
                "Missing mean difference",
            )
            continue
        expected = {"anova": "pooled", "welch_anova": "welch"}.get(method, method)
        need(e["test"] == expected + "_t", "Unexpected t method")
        if "hedges_g" in e or method != "paired":
            half = (e["n1"] + e["n2"] - 2) / 2
            factor = math.exp(math.lgamma(half) - 0.5 * math.log(half) - math.lgamma(half - 0.5))
            near(e["hedges_g"], e["cohen_d_pooled"] * factor, "Hedges g")
    try:
        from scipy.special import stdtr, stdtrit, fdtrc
    except ImportError:
        print(
            "Partial check: SciPy unavailable. Recheck distribution tails and CIs in the analysis environment.",
            file=sys.stderr,
        )
        return

    def student(record, estimate, key, count):
        nu, se = record["df"], record["se"]
        prob = 2 * float(stdtr(nu, -abs(record["t"])))
        near(record["p"], prob, "Two-sided t probability", 1e-300)
        for name, n in [(key, 1)] + ([("bonferroni_ci", count)] if count else []):
            h = -float(stdtrit(nu, p["alpha"] / (2 * n))) * se
            lo, hi = record[name]
            near(lo, estimate - h, name + " lower", 3e-11 * max(abs(estimate), h))
            near(hi, estimate + h, name + " upper", 3e-11 * max(abs(estimate), h))

    for e in contrasts:
        if "mean_diff" in e:
            student(e, e["mean_diff"], "ci", len(contrasts))
    a = r.get("association", {})
    if a.get("slope_ci") is not None:
        student(a, a["slope"], "slope_ci", 0)
    o = r.get("omnibus", {})
    if "F" in o:
        # SciPy's F survival function uses the complementary tail directly.
        near(o["p"], float(fdtrc(o["df1"], o["df2"], o["F"])), "Omnibus F probability", 1e-300)


def check_report(folder, p, r, manifest, parse):
    from report import render

    required = {"report.md", "summary.csv", "findings.json", "figure.png", "figure.svg"}
    need(required <= manifest.keys(), "Report or figure not tracked")
    if p.get("pair"):
        need("pairs.csv" in manifest, "Missing pair ledger")
    sens = parse(folder / "sensitivity.json") if "sensitivity.json" in manifest else None
    with TemporaryDirectory() as tmp:
        out = Path(tmp)
        for name in ("diagnostics.png", "figure.qa.json", "figure.caption.md"):
            if name in manifest:
                (out / name).touch()
        render(out, p, r, sens)
        for name in ("report.md", "summary.csv", "findings.json"):
            need(sha(out / name) == manifest[name], "Regenerated report disagrees: " + name)


def pointer(value, token):
    need(not token or token.startswith("/"), "Expected JSON pointer")
    for name in token.split("/")[1:]:
        k = name.replace("~1", "/").replace("~0", "~")
        if isinstance(value, list):
            need(k.isdecimal(), "Invalid array pointer")
            value = value[int(k)]
        else:
            need(isinstance(value, dict), "Invalid binding path")
            value = value[k]
    return value


def verify_bound_values(bindings, result, root, parse, same):
    """Compare actual output values to their referenced evidence, including formatted text."""
    cache = {}
    assembled = {}
    for binding in bindings:
        at = binding["target"]
        name, sep, ptr = binding["source"].partition("#")
        path = (root / name).resolve()
        need(not Path(name).is_absolute() and root in path.parents, "Nonlocal binding")
        if sep:
            if path not in cache:
                cache[path] = parse(path)
            value = pointer(cache[path], ptr)
        else:
            value = name
        if "text" in binding:
            part = binding["text"]
            spec = assembled.setdefault(at, [])
            need(part["index"] == len(spec), "Out of order text fragments")
            n = part["digits"]
            need(1 <= n <= 15 and type(n) is int, "Invalid precision")
            spec.append(
                part["prefix"]
                + (format(value, f".{n}g") if type(value) is float else str(value))
                + part["suffix"]
            )
        else:
            need(same(pointer(result, at), value), "Bound value differs: " + at)
    for at, items in assembled.items():
        need(pointer(result, at) == "".join(items), "Bound text differs: " + at)


def design_checks(p, r, rows, groups):
    """Reconstruct associations and omnibus statistics independently of estimates.py."""
    from bisect import bisect_left, bisect_right
    from statistics import correlation, variance, NormalDist

    def centered_ranks(values):
        ordered = sorted(values)
        return [
            (bisect_left(ordered, x) + bisect_right(ordered, x) - len(values)) / 2 for x in values
        ]

    if "association" in r:
        a = r["association"]
        x, y = ([float(e[k]) for e in rows] for k in ("x", "y"))
        if p["method"] == "spearman":
            near(a["rho"], correlation(centered_ranks(x), centered_ranks(y)), "Spearman midranks")
        else:
            rho = correlation([v - x[0] for v in x], [v - y[0] for v in y])
            near(a["r"], rho, "Pearson r")
            near(a["r2"], rho * rho, "R squared")
            need(a["df"] == len(x) - 2, "Wrong regression df")
            if abs(rho) < 1 and a.get("fisher_r_ci") is not None:
                radius = -NormalDist().inv_cdf(p["alpha"] / 2) / math.sqrt(len(x) - 3)
                for v, z in zip(a["fisher_r_ci"], (-radius, radius), strict=True):
                    near(v, math.tanh(math.atanh(rho) + z), "Fisher r interval")
    if "omnibus" not in r:
        return
    o = r["omnibus"]
    cells = [groups[k] for k in r["by_group"]]
    k = len(cells)
    n = sum(map(len, cells))
    if p["method"] == "kruskal":
        pooled = [x for cell in cells for x in cell]
        midranks = dict(zip(pooled, centered_ranks(pooled)))
        total = math.fsum(midranks[x] ** 2 for x in pooled)
        cellSS = math.fsum(math.fsum(midranks[x] for x in g) ** 2 / len(g) for g in cells)
        h = (n - 1) * cellSS / total
        near(o["H"], h, "Kruskal-Wallis H")
        near(o["rank_eta2_H"], (h - k + 1) / (n - k), "rank effect")
        need(o["df"] == k - 1, "Wrong Kruskal-Wallis df")
        return
    avgs = list(map(mean, cells))
    sizes = list(map(len, cells))
    variances = list(map(variance, cells))
    if p["method"] == "anova":
        weights = sizes
        df = n - k
        correction = math.fsum((m - 1) * v for m, v in zip(sizes, variances)) / df
    else:
        weights = [m / v for m, v in zip(sizes, variances)]
        dist = math.fsum(
            (1 - w / math.fsum(weights)) ** 2 / (m - 1) for w, m in zip(weights, sizes)
        )
        df = (k * k - 1) / (3 * dist)
        correction = 1 + 2 * (k - 2) * dist / (k * k - 1)
    center = math.fsum(x * w for x, w in zip(avgs, weights)) / math.fsum(weights)
    f = math.fsum(w * (x - center) ** 2 for w, x in zip(weights, avgs)) / (k - 1) / correction
    need(o["df1"] == k - 1, "Wrong ANOVA df1")
    near(o["df2"], df, "ANOVA df2")
    near(o["F"], f, "ANOVA F")
