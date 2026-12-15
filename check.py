"""Fail visibly on drift in evidence, inference, or contract shape."""

import csv
import json
import math
import sys
from collections import defaultdict
from pathlib import Path
from statistics import mean, stdev

from evidence import load, sha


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


def verify(folder):
    folder = Path(folder)
    manifest = parse(folder / "sha256.json")
    require(
        {"stats.json", "ledger.csv", "clean.csv", "plan.json", "profile.json", "audit.csv", "audit.sql"}
        <= set(manifest),
        "Incomplete evidence manifest",
    )
    for name, digest in manifest.items():
        require(Path(name).name == name and not (folder / name).is_symlink(), "Invalid manifest path")
        require(sha(folder / name) == digest, "Changed artifact: " + name)
    r = parse(folder / "stats.json")
    p = parse(folder / "plan.json")
    require(r["status"] in ("computed", "review"), "Incomplete run; inspect issues")
    with open(folder / "ledger.csv", encoding="utf8", newline="") as f:
        allrows = list(csv.DictReader(f))
    with open(folder / "clean.csv", encoding="utf8", newline="") as f:
        rows = list(csv.DictReader(f))
    require(rows == [e for e in allrows if e["used"] == "True"], "Clean file and ledger disagree")
    require(
        [int(e["record"]) for e in allrows] == list(range(1, len(allrows) + 1)), "Record index drift"
    )
    require(
        all(e["used"] == ("False" if e["reasons"] else "True") for e in allrows),
        "Reasons and decisions disagree",
    )
    require(
        p.get("case_id") == r.get("case_id") and p["unit"] == r["unit"] and p["method"] == r["method"],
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
    require(flow["in_scope"] == len(rows) + flow["excluded_in_scope"], "Incorrect in-scope denominator")
    require(
        flow["raw"] == len(allrows) == len(rows) + sum(flow["first_reason"].values()), "Unbalanced flow"
    )
    require(flow["included"] == len(rows) == r["overall"]["n"], "Wrong analysis n")
    groups = defaultdict(list)
    for e in rows:
        close(float(e["y"]), float(e["raw." + p["y"]]) * float(e["factor"]))
        groups[e["group"]].append(float(e["y"]))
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
        with open(folder / "pairs.csv", encoding="utf8", newline="") as f:
            pairs = list(csv.DictReader(f))
        require(len(pairs) == len(a) and {q["pair"] for q in pairs} == set(a), "Pair ledger mismatch")
        for q in pairs:
            left, right = a[q["pair"]], b[q["pair"]]
            require(
                left["record"] == q["first_record"] and right["record"] == q["second_record"],
                "Pair record positions",
            )
            close(float(q["delta"]), float(left["y"]) - float(right["y"]))
        deltas = [float(q["delta"]) for q in pairs]
        close(stdev(deltas), r["differences"]["sd"])
        close(mean(deltas), r["differences"]["mean"])
    contrasts = r.get("contrasts", [])
    ordered = sorted(contrasts, key=lambda e: e["p"])
    for i, entry in enumerate(ordered):
        expected = min(1.0, max((len(ordered) - j) * ordered[j]["p"] for j in range(i + 1)))
        close(entry["p_holm"], expected)
        require((entry["p_holm"] < p["alpha"]) == entry["reject_holm"], "Adjusted decision mismatch")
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
                require((lo <= 0 <= hi) == (e["p"] >= p["alpha"]), "Pointwise CI and raw test disagree")
        elif "U" in e:
            close(e["cliffs_delta"], 2 * e["U"] / e["n1"] / e["n2"] - 1)
    if "omnibus" in r and "ss_between" in r["omnibus"]:
        o = r["omnibus"]
        total = stdev([float(e["y"]) for e in rows]) ** 2 * (len(rows) - 1)
        close(total, o["ss_between"] + o["ss_within"])
        close(o["ss_between"] / total, o["eta2_descriptive"])
    print(
        "PASS evidence, ledger and numeric identities |", folder, r["status"], r["issues"], r["warnings"]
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


def shape(v, s, loc):
    if isinstance(s, str):
        if s in TYPES:
            require(
                isinstance(v, TYPES[s]) and not (s in ("number", "integer") and isinstance(v, bool)),
                loc + " expected " + s,
            )
        return
    if not isinstance(s, dict):
        return
    if isinstance(s.get("type"), list):
        if v is None and "null" in s["type"]:
            return
        choices = [t for t in s["type"] if t in TYPES]
        require(
            any(
                isinstance(v, TYPES[t]) and not (t in ("integer", "number") and isinstance(v, bool))
                for t in choices
            ),
            loc + " type mismatch",
        )
    if isinstance(v, list):
        require(s.get("minItems", 0) <= len(v) <= s.get("maxItems", math.inf), loc + " array length")
        if s.get("uniqueItems"):
            require(
                len(set(json.dumps(z, sort_keys=True) for z in v)) == len(v), loc + " duplicate items"
            )
    if isinstance(v, str):
        require(s.get("minLength", 0) <= len(v) <= s.get("maxLength", math.inf), loc + " string length")
    if type(v) in (float, int):
        require(s.get("minimum", -math.inf) <= v <= s.get("maximum", math.inf), loc + " numeric range")
    if "properties" in s and isinstance(s["properties"], dict):
        require(isinstance(v, dict), loc + " expected object")
        if s.get("additionalProperties") is False:
            allowed = set(s["properties"]) | ({"case_id"} if loc == "result" else set())
            require(set(v) <= allowed, loc + " unexpected keys: " + str(set(v) - allowed))
        for k in s.get("required", []):
            require(k in v, "Missing " + loc + "." + k)
        for k, sub in s["properties"].items():
            if k in v:
                shape(v[k], sub, loc + "." + k)
    elif s and not set(s).intersection(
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
    ):
        require(isinstance(v, dict), loc + " expected nested object")
        for key, sub in s.items():
            require(key in v, "Missing " + loc + "." + key)
            shape(v[key], sub, loc + "." + key)
    if isinstance(s.get("type"), str):
        shape(v, s["type"], loc)
    if "enum" in s:
        require(v in s["enum"], loc + " not in enum")
    if "const" in s:
        require(v == s["const"], loc + " const mismatch")
    if isinstance(v, list) and "items" in s:
        for i, item in enumerate(v):
            shape(item, s["items"], loc + f"[{i}]")


def contract(case, result):
    c = parse(case)
    r = parse(result)
    require(
        isinstance(r, dict) and "case_id" in c and r.get("case_id") == c["case_id"] and "case_id" in r,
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
            f if isinstance(f, str) else f.get("name", f.get("key")) if isinstance(f, dict) else None
            for f in fields
        ]
        require(all(isinstance(n, str) for n in names), "Unrecognized field list; inspect manually")
        fields = dict(zip(names, fields))
    require(isinstance(fields, dict) and fields, "Unrecognized contract; inspect manually")
    for k, spec in fields.items():
        require(k in r, "Missing original key: " + k)
        shape(r[k], spec, "result." + k)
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
    print("PASS case_id and basic shape only:", list(fields))
    print(
        "Inspect semantics, field descriptions, nested constraints, citations, files, units and status manually."
    )


if __name__ == "__main__":
    if len(sys.argv) == 2:
        verify(sys.argv[1])
    elif len(sys.argv) == 3:
        contract(*sys.argv[1:])
    else:
        raise SystemExit("check.py RUN_DIR  |  check.py CASE.json RESULT.json")
