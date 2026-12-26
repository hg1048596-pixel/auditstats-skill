"""Execute one explicit analysis plan in a fresh output directory."""

import json
import math
import os
import platform
import shutil
import sqlite3
import sys
import traceback
import warnings
from collections import Counter
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from probabilities import decision_rule
from sensitivity import compare as compare_sensitivity

from evidence import (
    clean,
    pair_delta,
    profile,
    read,
    reconcile,
    save,
    sha,
    snapshot,
    writecsv,
)


def native(x):
    if isinstance(x, dict):
        return {k: native(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [native(v) for v in x]
    if hasattr(x, "item"):
        return x.item()
    if isinstance(x, Path):
        return str(x)
    return x


def checkpoint(out, r):
    issues = []

    def finite(v, path):
        if isinstance(v, dict):
            return {k: finite(item, path + "." + k) for k, item in v.items()}
        if isinstance(v, list):
            return [finite(item, path + "[" + str(i) + "]") for i, item in enumerate(v)]
        if isinstance(v, float) and not math.isfinite(v):
            issues.append(path)
            return None
        return v

    clean_result = finite(native(r), "stats")
    if issues:
        r["status"] = clean_result["status"] = "partial"
        note = "Non-finite values suppressed; rescale and verify: " + ", ".join(issues)
        if note not in r["issues"]:
            r["issues"].append(note)
        clean_result["issues"] = r["issues"]
    save(out / "stats.json", clean_result)


def validate(p):
    decision_rule(p)
    for k in ("source", "y", "unit", "method", "duplicates", "basis"):
        if not isinstance(p.get(k), str) or not p[k].strip():
            raise ValueError("Required: " + k)
    if (
        type(p["alpha"]) not in (int, float)
        or not 0 < p["alpha"] < 1
        or type(p["seed"]) is not int
        or p["seed"] < 0
        or type(p["B"]) is not int
        or not 200 <= p["B"] <= 50000
    ):
        raise ValueError("Invalid alpha, seed or B")
    for field in ("levels", "key"):
        if field in p and (
            not isinstance(p[field], list)
            or not all(isinstance(v, str) and v for v in p[field])
            or len(set(p[field])) != len(p[field])
            or (field == "levels" and not p[field])
        ):
            raise ValueError(field + " requires distinct nonempty strings in a list")
    if "contrasts" in p:
        if not isinstance(p["contrasts"], list) or any(
            not isinstance(pair, list)
            or len(pair) != 2
            or not all(isinstance(v, str) and v for v in pair)
            or pair[0] == pair[1]
            for pair in p["contrasts"]
        ):
            raise ValueError("contrasts requires an array of two-string arrays")
        if p["method"] == "paired" and p["contrasts"] != [p.get("levels")]:
            raise ValueError("For paired analyses set direction using levels, omit contrasts")
        if p["method"] in ("describe", "ols", "pearson", "spearman"):
            raise ValueError("contrasts not applicable for this method")
    if p.get("compare") is not None:
        spec = p["compare"]
        if (
            not isinstance(spec, dict)
            or not spec.get("path")
            or not spec.get("table")
            or set(spec) - {"path", "table", "map", "numeric"}
        ):
            raise ValueError("Invalid compare: require path, table and optional map, numeric")
        if not isinstance(spec.get("numeric", []), list) or not isinstance(
            spec.get("map", {}), dict
        ):
            raise ValueError("compare.numeric must be a list, compare.map a dictionary")
    if p.get("pair") or p["method"] == "paired":
        if not (
            p.get("pair")
            and p["method"] == "paired"
            and len(p.get("levels", [])) == 2
            and p.get("group")
        ):
            raise ValueError("Specify pair, group, two ordered levels and paired method")
    if p["method"] in ("ols", "spearman", "pearson") and not (p.get("x") and p.get("x_unit")):
        raise ValueError("Specify x and x_unit")
    if p.get("x") and p["method"] not in ("ols", "spearman", "pearson"):
        raise ValueError("Unexpected x")
    for k in ("where", "accept"):
        if not isinstance(p.get(k, {}), dict) or any(
            not isinstance(v, list) or not v or not all(isinstance(x, str) for x in v)
            for v in p.get(k, {}).values()
        ):
            raise ValueError(k + " maps columns to allowed lists of strings")
    match = p.get("pair", [])
    if isinstance(match, str):
        match = [match]
    if not isinstance(match, list) or any(not isinstance(x, str) or not x.strip() for x in match):
        raise ValueError("pair must be one ID or a list of ID columns")
    for k in ("x", "group", "unit_column", "table", "x_unit"):
        if k in p and (not isinstance(p[k], str) or not p[k].strip()):
            raise ValueError("Expected nonempty field name/unit: " + k)
    roles = match + [p[k] for k in ("x", "y", "group", "unit_column") if k in p]
    if len(set(roles)) != len(roles):
        raise ValueError("Measurement, group, unit and pair roles must be distinct")
    for k, prefixes in p.get("censor_prefixes", {}).items():
        if (
            k not in (p["y"], p.get("x"))
            or not isinstance(prefixes, list)
            or not all(isinstance(v, str) and v for v in prefixes)
        ):
            raise ValueError(
                "censor_prefixes maps measurement fields to a list of nonempty strings"
            )
    for k, limits in p.get("bounds", {}).items():
        if k not in (p["y"], p.get("x")) or not isinstance(limits, list) or len(limits) != 2:
            raise ValueError("bounds map x/y column names to inclusive [lo, hi] in final units")
        lo, hi = limits
        if any(
            v is not None and (type(v) not in (int, float) or not math.isfinite(v)) for v in limits
        ) or (lo is not None and hi is not None and lo > hi):
            raise ValueError("Invalid bounds for " + k)
    if "factors" in p and (not p.get("unit_column") or not isinstance(p["factors"], dict)):
        raise ValueError("factors requires unit_column and a dictionary of positive factors")
    if p.get("unit_column") and not p.get("factors"):
        raise ValueError("Supply factors")
    if p.get("levels") and not p.get("group"):
        raise ValueError("levels require group")
    if not isinstance(p.get("key", []), list):
        raise ValueError("key must be a list")
    if not isinstance(p.get("missing", []), list) or any(
        not isinstance(x, str) for x in p.get("missing", [])
    ):
        raise ValueError("missing must be a list of strings")
    allowed = set(
        "source table encoding delimiter y unit method duplicates basis alpha seed B pair group levels x x_unit key id_rules where accept missing missing_by_field censor_prefixes bounds unit_column factors contrasts compare case_id sensitivity title labels threshold observation_unit figure_language family_member reject_if".split()
    )
    if not isinstance(p.get("sensitivity", []), list) or set(p.get("sensitivity", [])) - {
        "iqr",
        "collapse",
        "difference_iqr",
    }:
        raise ValueError("Unknown sensitivity rule")
    if "difference_iqr" in p.get("sensitivity", []) and not p.get("pair"):
        raise ValueError("difference_iqr requires a paired analysis")
    if p.get("method") not in (
        "describe",
        "paired",
        "welch",
        "pooled",
        "welch_anova",
        "anova",
        "kruskal",
        "mannwhitney",
        "pearson",
        "ols",
        "spearman",
    ):
        raise ValueError("Unknown analysis method")
    if "threshold" in p:
        t = p["threshold"]
        if (
            not isinstance(t, dict)
            or type(t.get("absolute")) not in (float, int)
            or t["absolute"] <= 0
            or not isinstance(t.get("source"), str)
            or not t["source"].strip()
            or p["method"] not in ("welch", "paired", "pooled", "welch_anova", "anova")
        ):
            raise ValueError(
                "threshold requires positive absolute mean difference and source for t contrasts"
            )
    if p.get("figure_language", "auto") not in ("auto", "en", "zh"):
        raise ValueError("Use auto, en or zh for figure_language")
    if "observation_unit" in p and (
        not isinstance(p["observation_unit"], str) or not p["observation_unit"].strip()
    ):
        raise ValueError("Specify the unit counted by n")
    if "title" in p and (not isinstance(p["title"], str) or not p["title"].strip()):
        raise ValueError("Missing plot title")
    if not isinstance(p.get("labels", {}), dict) or any(
        not isinstance(v, str) or not v.strip() for v in p.get("labels", {}).values()
    ):
        raise ValueError("Use a level to plot label dictionary")
    if p.get("levels") and p.get("labels"):
        from figuredata import label_id

        names = [label_id(p["labels"].get(k, k)) for k in p["levels"]]
        if len(set(names)) != len(names):
            raise ValueError(
                "Display labels collide after normalization. Use distinct short labels."
            )
    if set(p) - allowed:
        raise ValueError("Unknown plan keys: " + str(set(p) - allowed))


def draw(log, p, r, out):
    os.environ.setdefault("MPLCONFIGDIR", str(out.resolve().parent / ".mplcache"))
    import matplotlib as mpl

    mpl.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    from scipy import stats

    from figures import render_main

    used = [e for e in log if e["used"]]
    levels = list(r["by_group"])
    ys = np.asarray([e["y"] for e in used])
    alerts = render_main(used, p, native(r), out)
    if alerts:
        r["issues"].append("Figure review: " + " / ".join(alerts[:3]))
    color = "#006B67"
    title = p.get("title", p["y"])
    display = lambda k: p.get("labels", {}).get(k, k)
    if "slope" in r.get("association", {}):
        fit = r["association"]
        pred = fit["intercept"] + fit["slope"] * np.asarray([e["x"] for e in used])
    # Diagnostic panels target the actual error distribution, not pooled raw observations.
    panels = []
    if p.get("pair"):
        ordered = sorted(used, key=lambda e: e["pair"])
        first, second = (
            np.array([e["y"] for e in ordered if e["group"] == label]) for label in p["levels"]
        )
        paired_rows = [[e for e in ordered if e["group"] == label] for label in p["levels"]]
        delta_values = np.array([float(pair_delta(a, b)) for a, b in zip(*paired_rows)])
        panels = [("Paired differences", delta_values)]
    elif p.get("x") and "slope" in r.get("association", {}):
        panels = [("Regression residuals", ys - pred)]
    elif not p.get("x"):
        panels = [(display(k), np.array([e["y"] for e in used if e["group"] == k])) for k in levels]
    panels = [(k, a) for k, a in panels if len(a) >= 3 and np.ptp(a) > 0]
    if not panels or len(panels) > 8:
        return
    paired = bool(p.get("pair"))
    count = len(panels) + int(paired)
    nc = min(count, 3)
    nr = (count + nc - 1) // nc
    fig, axes = plt.subplots(
        nr, nc, figsize=(4.65 * nc, 4 * nr), squeeze=False, layout="constrained"
    )
    axes = axes.ravel()
    fig.suptitle(title + " | Distribution checks", fontsize=13, color="#183654", fontweight="bold")
    for ax, (k, a) in zip(axes, panels):
        (u, v), (slope, intercept, _) = stats.probplot(a, dist="norm")
        ax.plot(u, u * slope + intercept, color="#78868e", lw=1, ls="--")
        ax.scatter(u, v, color=color, alpha=0.8, s=20)
        ax.set(
            title=f"Normal Q-Q | {k} (n={len(a)})",
            xlabel="Theoretical normal quantile",
            ylabel="Observed quantile [" + p["unit"] + "]",
        )
    if paired:
        a = delta_values
        ax = axes[1]
        flagged = [e["flag_delta_iqr"] for e in ordered if e["group"] == p["levels"][0]]
        ax.scatter((first + second) / 2, a, c=np.where(flagged, "#bd4421", color), alpha=0.78)
        ax.axhline(0, ls=":", lw=1, color="black")
        ax.axhline(a.mean(), ls="--", lw=1.3, color=color, label="Mean difference")
        ax.set(
            title="Difference vs magnitude | orange: IQR flag",
            xlabel="Pair average [" + p["unit"] + "]",
            ylabel=display(p["levels"][0])
            + " minus "
            + display(p["levels"][1])
            + " ["
            + p["unit"]
            + "]",
        )
        ax.legend(frameon=False, fontsize=8, loc="upper center", bbox_to_anchor=(0.5, -0.16))
    for ax in axes[count:]:
        ax.remove()
    fig.savefig(out / "diagnostics.svg", metadata={"Date": None})
    fig.savefig(out / "diagnostics.png", dpi=150)
    plt.close(fig)


def audit(out, log, rows, fields, r):
    header = list(log[0]) if log else ["record", "group", "y", "used", "reasons"]

    def export(only):
        for e, row in zip(log, rows):
            if only and not e["used"]:
                continue
            yield [("|".join(e[k]) if k == "reasons" else e[k]) for k in header] + list(
                row.values()
            )

    for name, only in [("ledger", False), ("clean", True)]:
        writecsv(out / (name + ".csv"), header + ["raw." + k for k in fields], export(only))
    r["flow"] = dict(
        raw=len(rows),
        included=sum(e["used"] for e in log),
        excluded=sum(not e["used"] for e in log),
        first_reason=dict(Counter(e["reasons"][0] for e in log if e["reasons"])),
        all_reasons_overlap=dict(Counter(k for e in log for k in e["reasons"])),
        flagged_retained=sum(e["flag_iqr"] for e in log),
        flagged_difference_pairs=sum(e.get("flag_delta_iqr", False) for e in log) // 2,
    )
    outside = sum(bool({"outside_scope", "outside_levels"}.intersection(e["reasons"])) for e in log)
    r["flow"].update(
        in_scope=len(rows) - outside, excluded_in_scope=r["flow"]["excluded"] - outside
    )
    r["flow_by_label"] = {}
    for e in log:
        d = r["flow_by_label"].setdefault(
            e["group"], dict(raw=0, included=0, first_reason={}, all_reasons_overlap={})
        )
        d["raw"] += 1
        d["included"] += int(e["used"])
        for i, code in enumerate(e["reasons"]):
            for bucket in (
                ["first_reason", "all_reasons_overlap"] if i == 0 else ["all_reasons_overlap"]
            ):
                d[bucket][code] = d[bucket].get(code, 0) + 1
    for d in r["flow_by_label"].values():
        d["excluded_fraction"] = 1 - d["included"] / d["raw"]


def sql_check(log, out, r):
    """Reaggregate eligible ledger values with a separate SQL engine."""
    ddl = "CREATE TABLE audit(record INTEGER PRIMARY KEY, label TEXT NOT NULL, y REAL, used INTEGER NOT NULL);"
    sql = """SELECT label, COUNT(*) AS raw_n, SUM(used) AS included_n,
 COUNT(CASE WHEN used=1 THEN y END) AS observed_n,
 AVG(CASE WHEN used=1 THEN y END) AS avg_y,
 MIN(CASE WHEN used=1 THEN y END) AS min_y,
 MAX(CASE WHEN used=1 THEN y END) AS max_y
FROM audit GROUP BY label ORDER BY label;"""
    (out / "audit.sql").write_text(
        ddl + "\n-- Populate from ledger.csv as in run.py sql_check().\n" + sql + "\n",
        encoding="utf8",
    )
    import math
    from contextlib import closing

    with closing(sqlite3.connect(":memory:")) as db:
        db.execute(ddl)
        db.executemany(
            "INSERT INTO audit VALUES (?,?,?,?)",
            [(e["record"], e["group"], e["y"], int(e["used"])) for e in log],
        )
        q = db.execute(sql)
        result = q.fetchall()
        writecsv(out / "audit.csv", [desc[0] for desc in q.description], result)
        for label, raw, n, count, avg, lo, hi in result:
            cell = r["by_group"].get(label, {"n": 0})
            if count != n or cell["n"] != n or raw != r["flow_by_label"][label]["raw"]:
                raise ValueError("SQL/analysis counts disagree for " + label)
            if n and not all(
                math.isclose(v, cell[k], rel_tol=1e-9, abs_tol=1e-10)
                for k, v in [("mean", avg), ("min", lo), ("max", hi)]
            ):
                raise ValueError("SQL/analysis values disagree for " + label)
    r["sql_check"] = {
        "input": "analysis ledger in memory (not raw database)",
        "query": "audit.sql",
        "result": "audit.csv",
        "checked": ["counts", "mean", "min", "max"],
        "status": "matched",
    }


def raw_audit(dbfile, table, mapping, p, out, prefix):
    """Count actual SQLite storage classes before cleaning or coercion."""
    from evidence import dbopen, quote

    keys = list(
        dict.fromkeys(k for k in [*p.get("where", {}), p.get("group"), p.get("unit_column")] if k)
    )
    required = keys + [p["y"]]
    if any(k not in mapping for k in required):
        return {"status": "unavailable", "reason": "projection lacks group, unit or outcome"}
    # Do not let a table's NOCASE/RTRIM collation silently pool exact labels.
    names = [quote(mapping[k]) + " COLLATE BINARY" for k in keys]
    col = quote(mapping[p["y"]])
    group = ", ".join(names + [f"typeof({col})"])
    scalar = f"CASE WHEN typeof({col}) IN ('integer','real') THEN {col} END"
    sql = (
        "SELECT "
        + "".join(n + " AS " + quote(mapping[k]) + ", " for k, n in zip(keys, names))
        + f"typeof({col}), COUNT(*) AS records, COUNT({col}) AS non_null, "
        f"AVG({scalar}) AS raw_numeric_storage_mean FROM {quote(table)} "
        f"GROUP BY {group} ORDER BY {group};"
    )
    with dbopen(dbfile) as db:
        q = db.execute(sql)
        results = q.fetchall()
        writecsv(out / (prefix + ".csv"), [v[0] for v in q.description], results)
    (out / (prefix + ".sql")).write_text(sql + "\n", encoding="utf8")
    by_keys = [k for k in keys if k != p.get("unit_column")]
    by = [quote(mapping[k]) + " COLLATE BINARY" for k in by_keys]
    group_sql = "".join(n + " AS " + quote(mapping[k]) + ", " for k, n in zip(by_keys, by))
    # Unicode whitespace recognized by Python str.strip, including tabs and NBSP.
    whitespace = "char(9,10,11,12,13,28,29,30,31,32,133,160,5760,8192,8193,8194,8195,8196,8197,8198,8199,8200,8201,8202,8232,8233,8239,8287,12288)"
    rollup = (
        f"SELECT {group_sql}COUNT(*) AS n_rows, COUNT({col}) AS n_non_null, "
        f"COUNT(NULLIF(TRIM(CAST({col} AS TEXT),{whitespace}),'')) AS n_nonblank FROM {quote(table)}"
        + (" GROUP BY " + ", ".join(by) + " ORDER BY " + ", ".join(by) if by else "")
        + ";"
    )
    with dbopen(dbfile) as db:
        cur = db.execute(rollup)
        totals = cur.fetchall()
        writecsv(out / (prefix + "_counts.csv"), [v[0] for v in cur.description], totals)
    (out / (prefix + "_counts.sql")).write_text(rollup + "\n", encoding="utf8")
    return dict(
        status="queried",
        counts_sql=prefix + "_counts.sql",
        counts_csv=prefix + "_counts.csv",
        query=prefix + ".sql",
        result=prefix + ".csv",
        rows=sum(v[-3] for v in results),
        note="Raw storage groups with BINARY collation and Unicode whitespace trimming. Before sentinels, unit conversion or exclusions. Not analysis estimates.",
    )


def sensitivity(log, p, r, out, fields, rows):
    """Optional one-change-at-a-time checks, never overwrite the primary analysis."""
    from estimates import analyze

    tests = {}
    from sensitivity import leverage

    flag_x = leverage([e for e in log if e["used"]], p["method"])
    for rule in p.get("sensitivity", []) + (["max_leverage"] if flag_x else []):
        restored = set()
        alt_plan = p
        if rule == "collapse":
            # A replay may already have excluded both members as ambiguous.
            # Apply the alternative at its original stage, before matching.
            alt_plan = dict(p, duplicates="collapse")
            alt = clean(fields, rows, alt_plan)
            before = {e["record"] for e in log if e["used"]}
            after = {e["record"] for e in alt if e["used"]}
            drop, restored = before - after, after - before
        elif rule == "max_leverage":
            drop = {flag_x["record"]}
            alt = [dict(e, used=e["used"] and e["record"] not in drop, flag_iqr=False) for e in log]
        else:
            flag = "flag_delta_iqr" if rule == "difference_iqr" else "flag_iqr"
            drop = {e["record"] for e in log if e["used"] and e.get(flag)}
            if p.get("pair"):
                pair_ids = {e["pair"] for e in log if e["record"] in drop}
                drop = {e["record"] for e in log if e["used"] and e["pair"] in pair_ids}
            alt = [dict(e, used=e["used"] and e["record"] not in drop, flag_iqr=False) for e in log]
        if not drop and not restored:
            tests[rule] = {"status": "no change", "dropped_records": [], "restored_records": []}
            continue
        item = tests[rule] = {
            "status": "partial",
            "dropped_records": sorted(drop),
            "restored_records": sorted(restored),
            "included": sum(e["used"] for e in alt),
        }
        if rule == "max_leverage":
            item["diagnostic"] = flag_x
        if p.get("pair"):
            item["restored_pairs"] = sorted({e["pair"] for e in alt if e["record"] in restored})
            item["dropped_pairs"] = sorted({e["pair"] for e in log if e["record"] in drop})
        try:
            analyze(alt, alt_plan, item)
            changes = compare_sensitivity(r, item, p)
            if changes:
                item["changes"] = changes
                r["issues"].append(
                    "Sensitivity " + rule + " changed the comparison: " + " / ".join(changes)
                )
            item["status"] = "review" if changes or item.get("issues") else "computed"
            if item.get("issues"):
                r["issues"].append("Review sensitivity diagnostics: " + rule)
        except Exception as err:
            item["reason"] = str(err)
            r["issues"].append("Sensitivity unavailable: " + rule)
    if tests:
        save(out / "sensitivity.json", native(tests))
        r["sensitivity"] = {k: v["status"] for k, v in tests.items()}


def run(file, out):
    file = Path(file).resolve()
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    r = {
        "status": "partial",
        "issues": [],
        "environment": dict(
            python=platform.python_version(),
            platform=platform.platform(),
            sqlite=sqlite3.sqlite_version,
        ),
    }
    for package in ("numpy", "scipy", "matplotlib"):
        try:
            r["environment"][package] = version(package)
        except PackageNotFoundError:
            r["environment"][package] = "absent"
    for name in [
        "run.py",
        "evidence.py",
        "estimates.py",
        "check.py",
        "report.py",
        "probabilities.py",
        "sensitivity.py",
        "assurance.py",
        "answers.py",
        "figures.py",
        "figuredata.py",
        "recheck.py",
    ]:
        shutil.copyfile(Path(__file__).with_name(name), out / name)
    stage = "plan"
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", RuntimeWarning)
        try:
            from check import parse

            p = {"seed": 1729, "alpha": 0.05, "B": 2000, "reject_if": "<=", **parse(file)}
            validate(p)
            r.update(
                case_id=p.get("case_id"),
                basis=p["basis"],
                unit=p["unit"],
                alpha=p["alpha"],
                reject_if=p["reject_if"],
                method=p["method"],
            )
            stage = "snapshot"
            source = snapshot(file.parent / p["source"], out, "source")
            r["source"] = dict(original=p["source"], snapshot=source.name, sha256=sha(source))
            p["source"] = source.name
            save(out / "plan.json", p)
            stage = "parse"
            fields, rows, sql = read(
                source, p.get("table"), p.get("delimiter"), p.get("encoding", "utf-8-sig")
            )
            r["source"]["sql"] = sql
            missing = set(p.get("missing", [])) | {""}
            save(out / "profile.json", profile(fields, rows, missing, p))
            if sql:
                from evidence import schema

                r["source"]["schema"] = schema(source)
                r["source"]["raw_audit"] = raw_audit(
                    source, p["table"], {k: k for k in fields}, p, out, "source_raw"
                )
            if p.get("compare"):
                try:
                    spec = p["compare"]
                    db = snapshot(file.parent / spec["path"], out, "mirror")
                    spec["path"] = db.name
                    save(out / "plan.json", p)
                    r["comparison"] = reconcile(fields, rows, db, spec, missing, p)
                    if r["comparison"]["mixed_mirror_ids"]:
                        r["issues"].append(
                            "Mixed identifier storage in mirror; verify identity rules"
                        )
                    r["comparison"]["raw_audit"] = raw_audit(
                        db, spec["table"], r["comparison"]["map"], p, out, "mirror_raw"
                    )
                    if not r["comparison"]["equal_on_projection"]:
                        r["issues"].append("Sources disagree; verify authority")
                    if not r["comparison"]["full_projection"]:
                        r["issues"].append("Partial projection only")
                except Exception as exc:
                    r["issues"].append("Database comparison failed: " + str(exc))
            stage = "clean"
            log = clean(fields, rows, p)
            if log and "x_origin" in log[0]:
                r["x_origin"] = log[0]["x_origin"]
                r["issues"].append(
                    "Predictor shifted in decimal to protect resolution and centering. "
                    "x, plot and x_summary use x minus x_origin. Any intercept is at that origin."
                )
            audit(out, log, rows, fields, r)
            checkpoint(out, r)
            flow = r["flow"]
            if flow["excluded_in_scope"] > 0.2 * flow["in_scope"]:
                r["issues"].append("Over 20% excluded; assess selection")
            if any(
                k in flow["all_reasons_overlap"]
                for k in [
                    "unknown_unit",
                    "conflicting_key",
                    "invalid_y",
                    "invalid_x",
                    "ambiguous_pair",
                    "outside_range_y",
                    "outside_range_x",
                    "censored_y",
                    "censored_x",
                    "failed_qc",
                ]
            ):
                r["issues"].append("Quarantined records require review")
            if any(e["used"] and e["duplicate_of"] for e in log):
                r["issues"].append("Full repeats retained; justify independence or sensitivity")
            for field in ("unit", "x_unit"):
                if field in p and p[field].strip().casefold() in (
                    "",
                    "unknown",
                    "unspecified",
                    "n/a",
                    "na",
                    "?",
                    "null",
                    "none",
                    "not reported",
                    "not specified",
                    "missing",
                    "未知",
                    "不详",
                    "未说明",
                    "未提供",
                    "待确认",
                    "未注明",
                    "不明",
                ):
                    r["issues"].append("Unit unresolved: " + field + " — 核实字典后再解释数量级")
            if (
                p.get("key")
                and p["duplicates"] == "retain"
                and any(e["used"] and e["duplicate_of"] for e in log)
            ):
                raise ValueError(
                    "Unique key contradicts retaining repeated records; confirm key or collapse rule"
                )
            stage = "statistics"
            from estimates import analyze

            try:
                analyze(log, p, r)
            finally:
                audit(out, log, rows, fields, r)
                checkpoint(out, r)
            if r["status"] == "partial" and any(s.startswith("Non-finite") for s in r["issues"]):
                raise ValueError("Invalid numeric result")
            if p["method"] == "paired" and r["differences"]["shapiro"].get("p", 1) < p["alpha"]:
                r["issues"].append(
                    "Paired difference normality diagnostic flagged; inspect Q-Q and sensitivity"
                )
            if p["method"] == "describe":
                for name, d in [("overall", r["overall"])] + (
                    list(r["by_group"].items()) if p.get("group") else []
                ):
                    if d.get("mean_t_ci") is None:
                        r["issues"].append(f"{name} 均值区间不可估计，样本不足或组内方差为零。")
            if p["method"] in ("anova", "welch_anova", "pooled", "welch"):
                if any(
                    cell.get("shapiro", {}).get("p", 1) < p["alpha"]
                    for cell in r["by_group"].values()
                ):
                    r["issues"].append(
                        "Group normality diagnostic flagged; inspect skew, influence and robustness of mean inference"
                    )
                lev = r.get("brown_forsythe", {}).get("p")
                if lev is None:
                    r["issues"].append("Variance diagnostic undefined; inspect group spread")
                elif lev < p["alpha"] and p["method"] in ("anova", "pooled"):
                    r["issues"].append(
                        "Check common variance assumption and report Welch sensitivity"
                    )
            if (
                p["method"] in ("ols", "pearson")
                and r["association"]["residuals"]["shapiro"].get("p", 1) < p["alpha"]
            ):
                r["issues"].append(
                    "Inspect residuals and dependence; conventional model intervals may be unreliable"
                )
            if min((d["n"] for d in r["by_group"].values()), default=0) < 5:
                r["issues"].append("Small cell; weak diagnostics and unstable intervals")
            if p.get("pair"):
                first, second = p["levels"]
                lookup = {(e["pair"], e["group"]): e for e in log if e["used"]}
                ids = sorted({k for k, g in lookup})
                writecsv(
                    out / "pairs.csv",
                    [
                        "pair",
                        "first_record",
                        "second_record",
                        "first_y",
                        "second_y",
                        "delta",
                        "flag_delta_iqr",
                    ],
                    [
                        (
                            k,
                            lookup[k, first]["record"],
                            lookup[k, second]["record"],
                            lookup[k, first]["y"],
                            lookup[k, second]["y"],
                            str(pair_delta(lookup[k, first], lookup[k, second])),
                            lookup[k, first]["flag_delta_iqr"],
                        )
                        for k in ids
                    ],
                )
            stage = "crosscheck"
            sql_check(log, out, r)
            stage = "sensitivity"
            sensitivity(log, p, r, out, fields, rows)
            stage = "plot"
            import matplotlib as mpl

            with mpl.rc_context():
                draw(log, p, r, out)
            r["status"] = "review" if r["issues"] else "computed"
        except Exception as e:
            r["status"] = "partial" if "flow" in r else "failed"
            r["issues"].append(stage + ": " + type(e).__name__ + ": " + str(e))
            (out / "error.log").write_text(traceback.format_exc(), encoding="utf8")
        r["warnings"] = sorted(set(str(w.message) for w in caught))
    if r["warnings"] and r["status"] == "computed":
        r["status"] = "review"
    checkpoint(out, r)
    if r["status"] in ("computed", "review"):
        try:
            from report import render

            render(
                out,
                p,
                native(r),
                parse(out / "sensitivity.json") if (out / "sensitivity.json").is_file() else None,
            )
        except Exception as exc:
            r["status"] = "partial"
            r["issues"].append("Reporting: " + str(exc))
            (out / "error.log").write_text(traceback.format_exc(), encoding="utf8")
            checkpoint(out, r)
    save(out / "sha256.json", {f.name: sha(f) for f in sorted(out.iterdir()) if f.is_file()})
    print(
        json.dumps(
            {k: r.get(k) for k in ["status", "flow", "issues", "warnings"]}, ensure_ascii=False
        )
    )
    print("Run manifest SHA-256", sha(out / "sha256.json"), file=sys.stderr)
    return r


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("python run.py PLAN.json NEW_DIRECTORY")
    sys.exit(2 if run(*sys.argv[1:])["status"] in ("failed", "partial") else 0)
