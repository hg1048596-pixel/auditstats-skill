"""Run with python -B selftest.py. Uses synthetic data only."""

import math
import sqlite3
import tempfile
from pathlib import Path

import numpy as np
from assemble import assemble
from check import close, parse, require, verify
from estimates import analyze, holm, md
from evidence import clean, read, reconcile, save
from run import run, validate


def edgecases():
    from adjusted import fit
    from estimates import regression
    from run import sensitivity
    from check import same, shape

    def must_fail(fn, *args):
        try:
            fn(*args)
        except ValueError:
            return
        raise AssertionError("Unexpected acceptance: " + fn.__name__)

    for n, b in [(9, 17), (21, 5)]:
        x = np.arange(n, dtype=float)
        p = {"method": "ols", "alpha": 0.05}
        exact = regression(x, 3 + b * x, p)
        close(exact["slope"], b)
        require(exact["p"] is None and exact["se"] is None, "Perfect-fit inference leaked")
        noisy = regression(x, 3 + b * x + 0.01 * (-1) ** x, p)
        require(noisy["se"] > 0, "Real variation was suppressed")
    x = np.tile([-1, 0, 0, 1], 4)[:, None]
    y = np.tile([2, 1, 5, 4], 4)
    m, _ = fit(x, y, ["x"], cov="HC3")
    require(m["coefficients"][1]["p"] is None and m["coefficients"][0]["se"] > 0, "HC3 zero score")
    m, _ = fit(x, y + np.repeat(np.arange(4) * 0.01, 4), ["x"], cov="HC3")
    require(m["coefficients"][1]["se"] > 0, "HC3 variation suppressed")
    fields = ["sample", "v"]
    data = [{"sample": k, "v": j} for j, k in enumerate([6, "6", "06", 7])]
    p = dict(y="v", key=["sample"], duplicates="collapse")
    must_fail(clean, fields, data, p)
    for kind, n in [("text", 2), ("integer", 1)]:
        log = clean(fields, data, dict(p, id_rules={"sample": kind}))
        require(sum(e["used"] for e in log) == n, "Wrong identifier collision rule")
    p = dict(
        y="v",
        pair="id",
        group="g",
        levels=["b", "a"],
        duplicates="retain",
        method="paired",
        sensitivity=["collapse"],
        alpha=0.05,
        B=200,
    )
    rows = [
        dict(id=str(j), g=g, v=str(j + (v if g == "b" else 0)))
        for j, v in enumerate([1, 2, 1, 2, 1, 2, -12])
        for g in ["b", "a"]
    ]
    rows.append(rows[-1])
    names = list(rows[0])
    log = clean(names, rows, p)
    r = {"issues": []}
    analyze(log, p, r)
    close(r["contrasts"][0]["mean_diff"], 1.5)
    require(r["overall"]["n_units"] == 6, "Independent sample size must count pairs")
    with tempfile.TemporaryDirectory() as d:
        sensitivity(log, p, r, Path(d), names, rows)
        alt = parse(Path(d) / "sensitivity.json")["collapse"]
        close(alt["contrasts"][0]["mean_diff"], -3 / 7)
        require(alt["restored_records"] == [13, 14], "Missed recovered pair")
    rank = {}
    analyze(
        [dict(y=j, group=str(j // 5), record=j + 1, used=True) for j in range(10)],
        dict(method="mannwhitney", alpha=0.05, B=200),
        rank,
    )
    close(rank["contrasts"][0]["p"], 2 / 252)
    require(rank["contrasts"][0]["delta_boot"]["ci"] is None, "Boundary bootstrap")
    flat = [dict(y=int(j > 7), group=str(j // 5), record=j + 1, used=True) for j in range(10)]
    opts = dict(method="mannwhitney", alpha=0.05, B=200)
    rank = {}
    analyze(flat, opts, rank)
    require(rank["constant_groups"] == ["0"] and rank["issues"], "Constant rank group")
    close(rank["contrasts"][0]["p"], 20 / 45)
    must_fail(analyze, flat, dict(opts, method="welch"), {})
    must_fail(analyze, [dict(e, y=0) for e in flat], opts, {})
    require(not same(1, True) and same(1, 1.0), "JSON identity")
    must_fail(shape, [1, 1.0], {"uniqueItems": True, "type": "array"}, "array")
    shape([True, 1], {"uniqueItems": True, "type": "array"}, "array")
    must_fail(shape, {}, {"type": "object", "required": ["id"]}, "object")
    stamps = [10**18 + d for d in (0, 50, 100, 150, 200, 250, 300, 10_000_000)]
    scores = [2, 1, 5, 4, 8, 6, 3, 7]
    raw = [dict(clock=str(x), y=str(y)) for x, y in zip(stamps, scores)]
    p = dict(method="spearman", x="clock", y="y", duplicates="retain", alpha=0.05, B=200)
    values = clean(["clock", "y"], raw, p)
    result = {}
    analyze(values, p, result)
    require(result["x_summary"]["distinct"] == 8, "Precision collision in timestamp ranks")
    close(result["association"]["p"], 4636 / 40320)
    translated = clean(["clock", "y"], raw, dict(p, method="ols"))
    require(translated[0]["x_origin"] == str(10**18), "Clock shift not recorded")
    from probabilities import corrected, mw_counts, rejected

    ps = [
        dict(p=a / b, p_ratio=[a, b])
        for a, b in (mw_counts(4, 4, 0), mw_counts(3, 3, 0), mw_counts(3, 3, 9))
    ]
    q = corrected(ps, "bh")
    require([float(x) for x in q] == [3 / 35, 0.1, 0.1], "BH boundary rounding")
    require(all(rejected(x, {"alpha": 0.1}) for x in q), "Inclusive rejection rule")
    require(
        [rejected(x, {"alpha": 0.1, "reject_if": "<"}) for x in q] == [True, False, False],
        "Strict comparison",
    )
    require(not rejected(math.nextafter(0.1, 1), {"alpha": 0.1}), "False rejection above alpha")
    observed = np.array([82, 142, 149, 70, 70, 108, 75, 60, 59, 61], float)
    fit_clock = regression(
        np.array([10**18 + 640 * i for i in range(10)], float),
        observed,
        dict(alpha=0.05, method="ols"),
    )
    close(fit_clock["slope"], -581 / 52800)
    close(fit_clock["p"], 0.049929590225076204)


def precision_and_plot_tests():
    from decimal import Decimal
    from figuredata import pvalue, label_id, slope_unit
    from scipy.stats import ttest_1samp

    require(pvalue(0.050003, 0.05) == "= 0.050003", "Rounding crossed alpha")
    require(pvalue(math.nextafter(0.05, 1.0), 0.05).startswith(">"), "One-ULP direction lost")
    require(label_id("样品  A") == label_id("样品 A"), "Ambiguous labels")
    require(slope_unit({"unit": "mg", "x_unit": "m/s"}) == "mg/(m/s)", "Lost unit grouping")
    offsets = [-719, -223, 272, 768, 1264, 1760, 2255, 2751]
    ref = ttest_1samp([x / 1e6 for x in offsets], 0)
    for base in (0, 10**12):
        for first, second, sign in (("B", "A", 1), ("A", "B", -1)):
            rows = [
                dict(
                    id=str(i),
                    arm=k,
                    reading=str(
                        Decimal(base + 10**10 * i)
                        + (Decimal(x) / 10**6 if k == "B" else Decimal(0))
                    ),
                )
                for i, x in enumerate(offsets)
                for k in ("A", "B")
            ]
            plan = dict(
                method="paired",
                alpha=0.05,
                seed=1729,
                B=200,
                y="reading",
                pair="id",
                group="arm",
                levels=[first, second],
                duplicates="collapse",
            )
            log = clean(list(rows[0]), rows, plan)
            found = {}
            analyze(log, plan, found)
            test = found["contrasts"][0]
            close(test["t"], sign * ref.statistic)
            close(test["p"], ref.pvalue)
            require(test["reject_holm"], "Translation changed decision")


def test(root):
    edgecases()
    precision_and_plot_tests()
    sample = Path(__file__).resolve().parent / "example"
    r = run(sample / "plan.json", root / "demo")
    verify(root / "demo")
    assemble(sample / "case.json", sample / "template.json", root / "result.json")
    assembled = parse(root / "result.json")
    require(assembled["effective_n"] == 12, "wrong effective n")
    close(assembled["estimate"]["contrast"]["mean_diff"], 3)
    c = r["contrasts"][0]
    require(r["flow"]["included"] == 12, "expected 12 records")
    close(c["mean_diff"], 3)
    close(c["se"], math.sqrt(7 / 6))
    close(c["df"], 10)
    close(c["ci"][0], 0.5933349767047971)
    close(c["p"], 0.019535605462663155)
    require(holm([0.03, 0.008, 0.6]) == [0.06, 0.024, 0.6], "Holm failed")
    fields, rows, _ = read(sample / "measure.csv")
    dbfile = root / "test.sqlite"
    spec = {"table": "demo", "numeric": ["value"]}
    with sqlite3.connect(dbfile) as db:
        db.execute("CREATE TABLE demo(specimen TEXT,arm TEXT,value REAL)")
        db.executemany(
            "INSERT INTO demo VALUES(?,?,?)", [tuple(row.values()) for row in rows[::-1]]
        )
        db.commit()
        require(
            reconcile(fields, rows, dbfile, spec, {""})["equal_on_projection"],
            "Order should not matter",
        )
        db.execute("UPDATE demo SET specimen='changed' WHERE specimen='b02'")
        db.commit()
        m = reconcile(fields, rows, dbfile, spec, {""})
        require(
            not m["equal_on_projection"] and m["source_only_records"] == [8],
            "Missed equal-count change",
        )
    p = parse(sample / "plan.json")
    conflict = clean(fields, rows + [dict(rows[0], value="777")], p)
    require(
        not any(
            e["used"] for e, row in zip(conflict, rows + [rows[0]]) if row["specimen"] == "a01"
        ),
        "Key conflict leaked",
    )
    p = dict(
        y="v",
        group="g",
        pair="id",
        levels=["after", "before"],
        method="paired",
        duplicates="retain",
        alpha=0.05,
    )
    pairs = [
        dict(id=str(i), g=g, v=str(y))
        for i, (x, z) in enumerate([(1, 3), (2, 6), (3, 9)])
        for g, y in [("before", x), ("after", z)]
    ]
    pairs.append(dict(id="unmatched", g="before", v="9"))
    data = clean(["id", "g", "v"], pairs, p)
    require(not data[-1]["used"], "unmatched observation leaked")
    res = {}
    analyze(data, p, res)
    close(res["contrasts"][0]["t"], math.sqrt(12))
    close(res["contrasts"][0]["mean_diff"], 4)
    try:
        md(np.array([0.1] * 3), np.zeros(3), "paired", 0.05, 1)
    except ValueError:
        pass
    else:
        raise AssertionError("Constant paired differences accepted")
    plan = parse(root / "demo" / "plan.json")
    for bad in [
        dict(levels="AB"),
        dict(contrasts=["AB"]),
        dict(method="paired", pair="specimen", contrasts=[["A", "B"]]),
    ]:
        try:
            validate({**plan, **bad})
        except ValueError:
            pass
        else:
            raise AssertionError("Accepted malformed or contradictory plan")
    invalid = clean(fields, [dict(rows[0], value="1_3")], plan)
    require("invalid_y" in invalid[0]["reasons"], "Invalid decimal accepted")
    incomplete = [dict(e) for e in data]
    for e in incomplete:
        if e["group"] == "before":
            e["used"] = False
    res = {}
    try:
        analyze(incomplete, dict(method="anova", alpha=0.05), res)
    except ValueError:
        pass
    else:
        raise AssertionError("Empty group lost")
    require(res["by_group"]["before"]["n"] == 0, "Missing group disappeared")
    from adjusted import fit

    g = np.repeat(np.arange(35), 2)
    try:
        fit(g[:, None], 1 + 2 * g + np.tile([-1, 1], 35), ["x"], cov="cluster", clusters=g)
    except ValueError as exc:
        require("cluster scores" in str(exc), "Unexpected cluster test failure")
    else:
        raise AssertionError("Degenerate cluster covariance accepted")
    for end, flag in [(0.9, False), (0.9000001, True)]:
        boundary = [
            dict(group="all", record=i, y=x, used=True)
            for i, x in enumerate([0.4, 0.4, 0.5, 0.6, end])
        ]
        analyze(boundary, dict(method="describe", alpha=0.05), {})
        require(boundary[-1]["flag_iqr"] == flag, "Incorrect strict fence comparison")
    from estimates import spearman_test
    from estimates import rank_pair_tail, rank_omnibus_tail

    cells = [[1] * z + [0] * (n - z) for n, z in [(40, 2), (200, 2), (200, 1)]]
    tail = rank_omnibus_tail(cells, 1729)
    require(tail["p_ratio"] == [14154642088, 134331538088], "Sparse rank-table tail")

    # A sparse third level must still carry the exact allocation weight.
    _, tail = rank_pair_tail([0, 0, 0, 1, 1], [0] * 23 + [2], 1729)
    require(tail["p_ratio"] == [8125, 118755], "Tied rank allocations lost")

    perfect = spearman_test(np.arange(4), np.arange(4) * 2, 1729)
    close(perfect["p"], 2 / 24)
    close(spearman_test([1, 1, 2, 2], [1, 1, 2, 2], 1729)["p"], 1 / 3)
    # Exact label permutations, including small borderline cases and ties.
    ranks = [9, 6, 5, 3, 7, 8, 0, 1, 4, 2]
    for seed in (1729, 37):
        exact = spearman_test(range(10), ranks, seed)
        require(exact["p_ratio"] == [197518, 3628800], "Incorrect full permutation tail")
    before = parse(root / "result.json")
    r = parse(root / "demo" / "stats.json")
    r["flow"]["included"] = 999
    save(root / "demo" / "stats.json", r)
    try:
        assemble(sample / "case.json", sample / "template.json", root / "result.json")
    except ValueError as err:
        require("Changed artifact" in str(err), "Wrong failure")
    else:
        raise AssertionError("Changed stats accepted")
    require(parse(root / "result.json") == before, "Replaced good result with a failed one")
    print("PASS synthetic reference, Holm, SQLite, conflict quarantine and paired alignment")
    test_questions(root, sample)


def test_questions(root, sample):
    """Use the same entry points as a user. The synthetic deliverable must not pass as unqualified."""
    from deliver import create, check
    from sensitivity import compare

    example = sample / "roles_case.json"
    folder = create(example, sample / "roles.json", None, root / "roles")
    output = parse(folder / "result.json")
    require(check(folder)["status"] == "review", "Missing paired review")
    require([output[k]["n_pairs"] for k in ("depth", "width")] == [6, 5], "Wrong denominators")
    close(output["depth"]["change"], 11 / 6)
    close(output["depth"]["p_holm"], 2 * output["depth"]["p_raw"])
    require(output["depth"]["reject"] is False, "Wrong family decision")
    for key, wrong in {
        "n_pairs": {"$from": "depth/stats.json#/flow/included"},
        "unit": "cm",
        "change": {"$from": "width/stats.json#/contrasts/0/mean_diff"},
        "summary": "This proves equivalence.",
        "p_holm": {"$from": "depth/stats.json#/contrasts/0/p_holm"},
    }.items():
        save(root / "wrong.json", {"depth": {key: wrong}})
        try:
            assemble(example, root / "wrong.json", folder / "result.json")
        except ValueError as e:
            require("/depth/" + key in str(e), "Unrelated failure: " + str(e))
        else:
            raise AssertionError("Wrong role accepted: " + key)
        require(parse(folder / "result.json") == output, "Failed assembly changed result")
    for method, metric in [("ols", "slope"), ("pearson", "r"), ("spearman", "rho")]:

        def spec(value):
            return {"association": {metric: value, "p": 0.04}}

        plan = dict(method=method, alpha=0.05)
        require(bool(compare(spec(0.4), spec(-0.3), plan)), "Direction change missed")
        require(not compare(spec(0.4), spec(0.3), plan), "Stable direction flagged")
    print("PASS answer roles, paired denominators, five mismatches and sensitivity controls")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as d:
        test(Path(d))
