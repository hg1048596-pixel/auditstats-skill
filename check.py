"""Fail visibly on drift in evidence, inference, or contract shape."""

import json
import math
import sys
from collections import defaultdict
from pathlib import Path
from statistics import mean, stdev

from evidence import load, sha
from probabilities import as_ratio, decision_rule, rejected


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def close(a, b):
    require(math.isclose(a, b, rel_tol=1e-8, abs_tol=1e-10), f"{a} differs from {b}")


def unique(items):
    d = {}
    for k, v in items:
        require(k not in d, "Repeated JSON key " + k)
        d[k] = v
    return d


def reject(v):
    raise ValueError("Invalid JSON number " + v)


def parse(file):
    obj = json.loads(load(file), object_pairs_hook=unique, parse_constant=reject)
    json.dumps(obj, allow_nan=False)
    return obj


def json_key(v):
    """Recursive JSON value identity. Numbers compare by value, booleans by type."""
    if isinstance(v, dict):
        return ("object", tuple((k, json_key(v[k])) for k in sorted(v)))
    if isinstance(v, list):
        return ("array", tuple(json_key(x) for x in v))
    if type(v) in (int, float):
        return ("number", v)
    return (type(v).__name__, v)


def same(a, b):
    return json_key(a) == json_key(b)


def verify(folder):
    folder = Path(folder)
    manifest = parse(folder / "sha256.json")
    require(
        {
            "stats.json",
            "ledger.csv",
            "clean.csv",
            "plan.json",
            "profile.json",
            "audit.csv",
            "audit.sql",
        }
        <= set(manifest),
        "Incomplete evidence manifest",
    )
    for name, digest in manifest.items():
        require(
            Path(name).name == name and not (folder / name).is_symlink(), "Invalid manifest path"
        )
        require(sha(folder / name) == digest, "Changed artifact: " + name)
    r = parse(folder / "stats.json")
    p = parse(folder / "plan.json")
    require(r["status"] in ("computed", "review"), "Incomplete run; inspect issues")
    require(
        all(
            same(r.get(k), p.get(k))
            for k in ("case_id", "unit", "method", "alpha", "reject_if", "basis")
        ),
        "Run declaration differs from saved plan",
    )
    from assurance import table, source_check, check_numbers, check_report, design_checks

    allrows, rows = (table(folder / name) for name in ("ledger.csv", "clean.csv"))
    require(rows == [e for e in allrows if e["used"] == "True"], "Clean file and ledger disagree")
    require(
        [int(e["record"]) for e in allrows] == list(range(1, len(allrows) + 1)),
        "Record index drift",
    )
    require(
        all(e["used"] == ("False" if e["reasons"] else "True") for e in allrows),
        "Reasons and decisions disagree",
    )
    require(
        same(p.get("case_id"), r.get("case_id"))
        and p["unit"] == r["unit"]
        and p["method"] == r["method"],
        "Plan metadata mismatch",
    )
    require(
        p["source"] in manifest and manifest[p["source"]] == r["source"]["sha256"],
        "Source hash mismatch",
    )
    from collections import Counter

    causes = Counter(e["reasons"].split("|")[0] for e in allrows if e["reasons"])
    flow = r["flow"]
    require(
        causes == flow["first_reason"] and flow["excluded"] == len(allrows) - len(rows),
        "Incorrect exclusion counts",
    )
    require(
        flow["in_scope"] == len(rows) + flow["excluded_in_scope"], "Incorrect in-scope denominator"
    )
    outside = sum(
        bool({"outside_scope", "outside_levels"}.intersection(e["reasons"].split("|")))
        for e in allrows
    )
    require(flow["in_scope"] == len(allrows) - outside, "Out-of-scope row counted as study loss")
    require(
        flow["raw"] == len(allrows) == len(rows) + sum(flow["first_reason"].values()),
        "Unbalanced flow",
    )
    require(flow["included"] == len(rows) == r["overall"]["n"], "Wrong analysis n")
    groups = defaultdict(list)
    from evidence import identifier, normalized

    match = p.get("pair", [])
    match = [match] if isinstance(match, str) else match
    id_cols = list(dict.fromkeys(p.get("key", []) + match))
    seen_ids = set()
    inputs = {"x": {}, "y": {}}
    for e in rows:
        close(float(e["y"]), float(e["raw." + p["y"]]) * float(e["factor"]))
        for label in ("x", "y"):
            if label not in p:
                continue
            raw = e["raw." + p[label]]
            scale = e["factor"] if label == "y" else 1
            origin = r.get("x_origin") if label == "x" else None
            precise = normalized(raw, scale)
            actual = float(e[label])
            require(actual == float(normalized(raw, scale, origin)), "Numeric conversion mismatch")
            require(
                inputs[label].setdefault(actual, precise) == precise,
                "Distinct source values collapsed",
            )
        if id_cols:
            ids = {
                k: identifier(e["raw." + k], p.get("id_rules", {}).get(k, "text")) for k in id_cols
            }
            require(ids == json.loads(e["id_values"]), "Canonical ID mismatch")
            if p.get("key"):
                key = tuple(ids[k] for k in p["key"])
                require(key not in seen_ids, "Repeated eligible key")
                seen_ids.add(key)
            if match:
                actual = e["pair"] if len(match) == 1 else json.loads(e["pair"])
                require(
                    actual == (ids[match[0]] if len(match) == 1 else [ids[k] for k in match]),
                    "Wrong pair ID",
                )
        if p.get("levels"):
            require(e["group"] in p["levels"], "Out-of-scope group retained")
        groups[e["group"]].append(float(e["y"]))
    source_check(folder, p, r, allrows, groups, manifest)
    check_numbers(p, r)
    design_checks(p, r, rows, groups)
    for k, d in r["by_group"].items():
        a = groups[k]
        require(len(a) == d["n"], "Wrong cell n")
        if a:
            close(mean(a), d["mean"])
        if len(a) > 1:
            close(stdev(a), d["sd"])
    if p.get("pair"):
        first, second = p["levels"]
        a = {e["pair"]: e for e in rows if e["group"] == first}
        b = {e["pair"]: e for e in rows if e["group"] == second}
        require(set(a) == set(b) and len(a) * 2 == len(rows), "Misaligned paired units")
        pairs = table(folder / "pairs.csv")
        require(
            len(pairs) == len(a) and {q["pair"] for q in pairs} == set(a), "Pair ledger mismatch"
        )
        for q in pairs:
            left, right = a[q["pair"]], b[q["pair"]]
            require(
                left["record"] == q["first_record"] and right["record"] == q["second_record"],
                "Pair record positions",
            )
            require(
                q["first_y"] == left["y"] and q["second_y"] == right["y"], "Pair readings disagree"
            )
            require(
                q["flag_delta_iqr"] == left["flag_delta_iqr"] == right["flag_delta_iqr"],
                "Pair flag",
            )
            from fractions import Fraction

            # An independent rational reconstruction from raw cells also catches rounded deltas.
            key = "raw." + p["y"]
            exact = Fraction(left[key].strip()) * Fraction(left["factor"]) - Fraction(
                right[key].strip()
            ) * Fraction(right["factor"])
            require(
                float(q["delta"]) == float(exact), "Pair delta no longer matches original readings"
            )
        deltas = [float(q["delta"]) for q in pairs]
        close(stdev(deltas), r["differences"]["sd"])
        close(mean(deltas), r["differences"]["mean"])
        averages = [(float(a[k]["y"]) + float(b[k]["y"])) / 2 for k in a]
        overall = r["overall"]
        require(
            overall["n_units"] == len(a) and overall["mean_df"] == len(a) - 1, "Wrong paired df"
        )
        close(mean(averages), overall["mean"])
        close(stdev(averages) / math.sqrt(len(averages)), overall["se"])
        require(overall["mean_t_ci"] == r["pair_averages"]["mean_t_ci"], "Paired CI mismatch")
    if p["method"] in ("ols", "pearson"):
        x, y = ([float(e[k]) for e in rows] for k in ("x", "y"))
        anchor_x, anchor_y = x[0], y[0]
        x = [u - anchor_x for u in x]
        y = [v - anchor_y for v in y]
        xm, ym = mean(x), mean(y)
        sxx = math.fsum((v - xm) ** 2 for v in x)
        beta = math.fsum((u - xm) * (v - ym) for u, v in zip(x, y)) / sxx
        a = r["association"]
        close(beta, a["slope"])
        close(math.fsum([anchor_y, ym, -beta * xm, -beta * anchor_x]), a["intercept"])
        tolerance = 256 * sys.float_info.epsilon * max(map(abs, y))
        require(abs(a["residuals"]["mean"]) <= tolerance, "OLS residuals not centered")
        sse = math.fsum(((v - ym) - beta * (u - xm)) ** 2 for u, v in zip(x, y))
        require(sse > sys.float_info.epsilon * stdev(y) ** 2 * (len(y) - 1), "Unresolved OLS SSE")
        close(math.sqrt(sse / (len(y) - 2) / sxx), a["se"])
        close(beta / a["se"], a["t"])
    contrasts = r.get("contrasts", [])
    require(r.get("reject_if", "<=") == decision_rule(p), "Mismatched decision rule")
    ordered = sorted(contrasts, key=as_ratio)
    for key in ("omnibus", "association"):
        if r.get(key, {}).get("p") is not None:
            as_ratio(r[key])
    for i, entry in enumerate(ordered):
        expected = min(1, max((len(ordered) - j) * as_ratio(ordered[j]) for j in range(i + 1)))
        require(entry["p_holm"] == float(expected), "Adjusted probability mismatch")
        require(rejected(expected, p) is entry["reject_holm"], "Adjusted decision mismatch")
    for e in contrasts:
        require(
            len(groups[e["first"]]) == e["n1"] and len(groups[e["second"]]) == e["n2"],
            "Contrast n mismatch",
        )
        require(0 <= e["p"] <= e["p_holm"] <= 1, "Invalid adjusted probability")
        if "mean_diff" in e:
            diff = (
                mean(deltas)
                if p["method"] == "paired"
                else mean(groups[e["first"]]) - mean(groups[e["second"]])
            )
            close(diff, e["mean_diff"])
            if p["method"] == "paired":
                close(diff, r["differences"]["mean"])
                close(e["dz"], diff / stdev(deltas))
                close(e["se"], stdev(deltas) / math.sqrt(len(deltas)))
                close(e["df"], len(deltas) - 1)
            else:
                a, b = groups[e["first"]], groups[e["second"]]
                n, m = len(a), len(b)
                u, v = stdev(a) ** 2 / n, stdev(b) ** 2 / m
                pooled = math.sqrt((u * n * (n - 1) + v * m * (m - 1)) / (n + m - 2))
                close(e["cohen_d_pooled"], diff / pooled)
                if e["test"] == "welch_t":
                    close(e["se"], math.sqrt(u + v))
                    close(e["df"], (u + v) ** 2 / (u * u / (n - 1) + v * v / (m - 1)))
                else:
                    close(e["se"], pooled * math.sqrt(1 / n + 1 / m))
                    close(e["df"], n + m - 2)
            close(diff / e["se"], e["t"])
            lo, hi = e["ci"]
            close((lo + hi) / 2, diff)
            if abs(e["p"] - p["alpha"]) > 1e-8:
                require(
                    (lo <= 0 <= hi) == (e["p"] >= p["alpha"]), "Pointwise CI and raw test disagree"
                )
        elif "U" in e:
            from bisect import bisect_left, bisect_right

            other = sorted(groups[e["second"]])
            wins2 = sum(bisect_left(other, v) + bisect_right(other, v) for v in groups[e["first"]])
            require(e["U"] == wins2 / 2, "U differs from direct win and tie counts")
            close(e["cliffs_delta"], wins2 / e["n1"] / e["n2"] - 1)
    if "omnibus" in r and "ss_between" in r["omnibus"]:
        o = r["omnibus"]
        total = stdev([float(e["y"]) for e in rows]) ** 2 * (len(rows) - 1)
        close(total, o["ss_between"] + o["ss_within"])
        close(o["ss_between"] / total, o["eta2_descriptive"])
    from figuredata import verify_figure
    from sensitivity import verify_alternatives

    verify_alternatives(folder, p, r, manifest, parse)
    verify_figure(folder, p, r, manifest, parse, same)
    check_report(folder, p, r, manifest, parse)
    print(
        "PASS evidence, ledger and numeric identities |",
        folder,
        r["status"],
        r["issues"],
        r["warnings"],
    )


TYPES = {
    "array": list,
    "object": dict,
    "integer": int,
    "string": str,
    "boolean": bool,
    "number": (float, int),
    "null": type(None),
}


def matches(v, kind):
    if kind == "integer":
        return type(v) is int or (type(v) is float and v.is_integer())
    if kind == "number":
        return type(v) in (int, float)
    return kind in TYPES and isinstance(v, TYPES[kind])


def shape(v, s, loc):
    if isinstance(s, str):
        if s in TYPES:
            require(matches(v, s), loc + " expected " + s)
        return
    if not isinstance(s, dict):
        return
    if isinstance(s.get("type"), list):
        choices = [t for t in s["type"] if t in TYPES]
        require(any(matches(v, t) for t in choices), loc + " type mismatch")
    if "enum" in s:
        require(any(same(v, x) for x in s["enum"]), loc + " not in enum")
    if "const" in s:
        require(same(v, s["const"]), loc + " const mismatch")
    if isinstance(s.get("type"), str):
        shape(v, s["type"], loc)
    if isinstance(v, dict) and isinstance(s.get("required"), list):
        for k in s["required"]:
            require(k in v, "Missing " + loc + "." + k)
    if isinstance(v, list):
        require(
            s.get("minItems", 0) <= len(v) <= s.get("maxItems", math.inf), loc + " array length"
        )
        if s.get("uniqueItems"):
            require(len(set(json_key(z) for z in v)) == len(v), loc + " duplicate items")
    if isinstance(v, str):
        require(
            s.get("minLength", 0) <= len(v) <= s.get("maxLength", math.inf), loc + " string length"
        )
    if type(v) in (float, int):
        require(
            s.get("minimum", -math.inf) <= v <= s.get("maximum", math.inf), loc + " numeric range"
        )
    if "properties" in s and isinstance(s["properties"], dict):
        if not isinstance(v, dict) and isinstance(s.get("type"), list):
            return
        require(isinstance(v, dict), loc + " expected object")
        if s.get("additionalProperties") is False:
            allowed = set(s["properties"]) | ({"case_id"} if loc == "result" else set())
            require(set(v) <= allowed, loc + " unexpected keys: " + str(set(v) - allowed))
        for k, sub in s["properties"].items():
            if k in v:
                shape(v[k], sub, loc + "." + k)
    elif s and (
        not set(s).intersection(
            {
                "type",
                "description",
                "items",
                "name",
                "key",
                "required",
                "enum",
                "format",
                "example",
                "title",
                "const",
                "$ref",
                "anyOf",
                "oneOf",
                "allOf",
            }
        )
        or (
            set(s) & {"name", "key"}
            and set(s) - {"name", "key", "description", "title", "example"}
            and not set(s).intersection(
                {
                    "type",
                    "required",
                    "enum",
                    "items",
                    "const",
                    "properties",
                    "oneOf",
                    "anyOf",
                    "allOf",
                    "$ref",
                }
            )
        )
    ):
        require(isinstance(v, dict), loc + " expected nested object")
        for key, sub in s.items():
            require(key in v, "Missing " + loc + "." + key)
            shape(v[key], sub, loc + "." + key)
    if isinstance(v, list) and "items" in s:
        for i, item in enumerate(v):
            shape(item, s["items"], loc + f"[{i}]")


def verify_model(folder, root, case_id):
    """Check the adjusted fit and the exact parent analysis, even on a later recheck."""
    folder, root = Path(folder).resolve(), Path(root).resolve()
    require(root in folder.parents, "Model must be inside the output tree")
    manifest = parse(folder / "sha256.json")
    require(
        {"adjusted.json", "model.json", "influence.csv"} <= set(manifest),
        "Incomplete model manifest",
    )
    for name, digest in manifest.items():
        path = folder / name
        require(
            Path(name).name == name and not path.is_symlink() and sha(path) == digest,
            "Changed model artifact: " + name,
        )
    model = parse(folder / "adjusted.json")
    route = model.get("source_directory")
    require(
        isinstance(route, str) and route and not Path(route).is_absolute(),
        "Rebuild model with a relative parent link",
    )
    parent = (folder / route).resolve()
    require(root in parent.parents, "Model parent must be within output")
    require(
        model["source_manifest"] == sha(parent / "sha256.json"), "Adjusted model parent changed"
    )
    verify(parent)
    info = parse(parent / "stats.json")
    require(
        same(model["case_id"], case_id) and same(info["case_id"], case_id), "Mismatched model case"
    )
    require(
        model["n"] == info["flow"]["included"] and model["unit"] == info["unit"],
        "Model sample mismatch",
    )
    return parent


def contract(case, result, *, _shape_only=False):
    c = parse(case)
    r = parse(result)
    require(
        isinstance(r, dict)
        and "case_id" in c
        and same(r.get("case_id"), c["case_id"])
        and "case_id" in r,
        "case_id mismatch",
    )
    s = c["output_contract"]
    if isinstance(s, dict) and "properties" in s and isinstance(s["properties"], dict):
        shape(r, s, "result")
        fields = s["properties"]
    elif isinstance(s, dict) and any(
        isinstance(s.get(k), list) for k in ["required_fields", "fields", "required"]
    ):
        fields = next(
            s[k] for k in ("required_fields", "fields", "required") if isinstance(s.get(k), list)
        )
    else:
        fields = s
    if isinstance(fields, list):
        names = [
            f
            if isinstance(f, str)
            else f.get("name", f.get("key"))
            if isinstance(f, dict)
            else None
            for f in fields
        ]
        require(all(isinstance(n, str) for n in names), "Unrecognized field list; inspect manually")
        require(len(names) == len(set(names)), "Duplicate original field names")
        fields = {n: f if isinstance(f, dict) else {} for n, f in zip(names, fields)}
    require(isinstance(fields, dict) and fields, "Unrecognized contract; inspect manually")
    for k, spec in fields.items():
        require(k in r, "Missing original key: " + k)
        shape(r[k], spec, "result." + k)
    if _shape_only:
        return
    target = Path(result).resolve()
    provenance = target.with_suffix(".sources.json")
    if provenance.is_file():
        record = parse(provenance)
        require(
            record["case_sha256"] == sha(case) and record["result_sha256"] == sha(target),
            "Assembly drift: rebuild result",
        )
        for binding in record["bindings"]:
            source = (target.parent / binding["source"].split("#", 1)[0]).resolve()
            require(
                target.parent in source.parents and sha(source) == binding["sha256"],
                "Bound evidence changed: " + binding["source"],
            )
        from assurance import verify_bound_values

        verify_bound_values(record["bindings"], r, target.parent, parse, same)
        for model in record.get("models", []):
            parent = verify_model(target.parent / model["path"], target.parent, c["case_id"])
            require(
                parent.relative_to(target.parent).as_posix() == model["parent"]
                and sha(target.parent / model["path"] / "sha256.json") == model["manifest"],
                "Model binding drift",
            )
    from answers import audit

    if not provenance.is_file():
        record = {"bindings": []}
    assessment = audit(target.parent, case, r, record["bindings"])
    if provenance.is_file():
        require(
            same(assessment, record.get("assessment")),
            "Answer audit drift. Rebuild the result and sources together.",
        )
    else:
        assessment["status"] = "review"
        assessment["warnings"].append("Missing assembly record")
    print("Original fields:", list(fields), "| role audit:", assessment["status"])
    if assessment["warnings"]:
        print("Review:", assessment["warnings"], assessment["unverified"])
    print(
        "Confirm question interpretation, scientific design, limits and nonstandard schema rules separately."
    )
    return assessment


if __name__ == "__main__":
    if len(sys.argv) == 2:
        verify(sys.argv[1])
    elif len(sys.argv) == 4 and sys.argv[1] == "--strict":
        if contract(*sys.argv[2:])["status"] != "checked":
            raise SystemExit(4)
    elif len(sys.argv) == 3:
        contract(*sys.argv[1:])
    else:
        raise SystemExit("check.py RUN_DIR  |  check.py [--strict] CASE.json RESULT.json")
