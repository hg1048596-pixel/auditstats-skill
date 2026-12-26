"""Salvage independent estimates. A missing test cannot shrink a declared family."""

from pathlib import Path
from check import parse, require, same, shape
from evidence import sha


def nullable(schema, path):
    from answers import field_schema

    schema = field_schema(schema, path)
    if schema == "null":
        return True
    if not isinstance(schema, dict):
        return False
    if set(schema) & {"oneOf", "allOf", "anyOf", "$ref", "not", "if"}:
        return False
    kinds = schema.get("type", [])
    if kinds != "null" and not (isinstance(kinds, list) and "null" in kinds):
        return False
    shape(None, schema, path)
    return True


def verify_partial(folder, entry, case_id):
    """Verify a logged failure independently. Never use it as numeric evidence."""
    m = parse(folder / "sha256.json")
    require(entry["manifest"] == sha(folder / "sha256.json"), "Changed incomplete run")
    require(
        {"stats.json", "plan.json", "ledger.csv", "clean.csv", "error.log"} <= m.keys(),
        "Missing failure evidence",
    )
    for f, digest in m.items():
        p = folder / f
        require(
            Path(f).name == f and not p.is_symlink() and sha(p) == digest,
            "Partial evidence changed",
        )
    r = parse(folder / "stats.json")
    plan = parse(folder / "plan.json")
    require(
        same(r["case_id"], case_id)
        and same(plan["case_id"], case_id)
        and r["status"] == entry["status"] == "partial"
        and same(r["issues"], entry["issues"]),
        "Wrong failure record",
    )
    require(
        any(t.startswith("statistics: ") for t in r["issues"]),
        "Check non-statistical failure manually",
    )
    require(m.get(plan["source"]) == r["source"]["sha256"], "Wrong source snapshot")
    return r


def eligible(root, index):
    require(
        index.get("status") == "partial" and "family_error" not in index,
        "Cannot substitute an incomplete or inconsistent family",
    )
    ok = {k for k, v in index["runs"].items() if v["status"] in ("computed", "review")}
    bad = set(index["runs"]) - ok
    require(ok and bad, "Need at least one independent successful and one unavailable run")
    for k in sorted(bad):
        require(
            Path(k).name == k
            and (root / k).resolve().parent == root
            and index["runs"][k]["status"] == "partial",
            "Execution failed. Inspect index.json",
        )
        verify_partial(root / k, index["runs"][k], index["case_id"])
    return bad


def partition(root, study, index, case_file, specs, result, fill, warnings, seen):
    """Inject null only into explicitly nullable fields of independently unavailable endpoints."""
    from answers import field_schema, set_value

    failed = eligible(root, index)
    schema = parse(case_file)["output_contract"]
    keep = []
    for spec in specs:
        k = spec["run"]
        if k not in failed:
            keep.append(spec)
            continue
        p = parse(root / k / "plan.json")
        require(
            spec.get("basis") and isinstance(spec["basis"], str) and spec["basis"].strip(),
            "Missing rationale for unavailable endpoint",
        )
        require(
            spec.get("scope") in ("raw", "descriptive", "within")
            and not p.get("family_member")
            and all(spec[t] == p.get(t) for t in ("y", "unit", "method")),
            "Invalid scope or endpoint for partial answer",
        )
        require(isinstance(spec["fields"], dict) and spec["fields"], "No partial targets")
        for path, role in spec["fields"].items():
            require(
                role
                in {
                    "p",
                    "p_raw",
                    "p_adjusted",
                    "reject",
                    "estimate",
                    "mean_diff",
                    "hedges_g",
                    "pointwise_ci",
                    "bonferroni_ci",
                    "se",
                    "df",
                    "t",
                    "U",
                    "H",
                    "F",
                    "r",
                    "dz",
                    "rho",
                    "slope",
                    "fisher_r_ci",
                    "slope_ci",
                    "cliffs_delta",
                    "intercept",
                    "mean",
                    "mean_t_ci",
                    "sd",
                    "median",
                    "q1",
                    "q3",
                    "eta2_descriptive",
                },
                "Only unavailable statistical estimates may be null. Report counts and metadata separately.",
            )
            require(
                role != "p_adjusted" or spec["scope"] == "within",
                "Invalid adjusted role on failed raw test",
            )
            require(
                not any(
                    path == key or key.startswith(path + "/") or path.startswith(key + "/")
                    for key in seen
                ),
                "Overlapping partial fields",
            )
            require(nullable(schema, path), "Null not explicitly permitted at " + path)
            definition = field_schema(schema, path)
            allowed = definition.get("type", []) if isinstance(definition, dict) else []
            expected = (
                {"boolean"}
                if role == "reject"
                else {"array"}
                if role.endswith("_ci")
                else {"number", "integer"}
            )
            require(
                isinstance(allowed, list) and set(allowed) & expected,
                "Failure must map to a compatible statistical field: " + path,
            )
            set_value(result, path, None, fill)
            seen.add(path)
            warnings.append(f"{path} unavailable. See {k}/stats.json and {k}/error.log")
    warnings.append("Partial delivery. Verify all unavailable answers against index.json")
    return keep


def limits(root, index, result, assessment):
    """Audit template literals as well as auto-filled fields. Keep status outside the contract."""
    from answers import escaped, field_schema

    bad = eligible(root, index)
    contract = parse(root / "case.json")["output_contract"]
    empty = []

    def visit(obj, at):
        if obj is None:
            require(nullable(contract, at), "Null not explicitly permitted at " + at)
            empty.append(at)
        elif isinstance(obj, dict):
            for k, v in obj.items():
                visit(v, at + "/" + escaped(k))
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                visit(v, at + "/" + str(i))

    visit(result, "")
    refs = parse(root / "result.sources.json")["bindings"]
    proven = set(assessment["fields"]) | {x["target"] for x in refs}
    require(
        any(k != "/case_id" and k not in empty for k in proven),
        "No independently evidenced answer. Inspect index.json",
    )
    require(empty, "Unresolved run without an explicit nullable answer. Review manually.")
    # A comment or other unrelated null cannot cover a missing test. For legacy
    # templates accept only the unique remaining numeric slot after verified answers.
    declared = {}
    for spec in parse(root / "study.json").get("answers", []):
        if spec["run"] in bad:
            declared.setdefault(spec["run"], []).extend(spec["fields"])
    require(
        all(set(paths) <= set(empty) for paths in declared.values()), "Failed answer must be null"
    )
    unresolved = bad - set(declared)
    if unresolved:
        remaining = []
        for field in empty:
            opts = field_schema(contract, field)
            kinds = opts.get("type", []) if isinstance(opts, dict) else []
            if isinstance(kinds, list) and set(kinds) & {"number", "integer", "boolean"}:
                remaining.append(field)
        require(
            len(bad) == len(unresolved) == len(remaining) == 1 and assessment["fields"],
            "Declare each unavailable analysis and its nullable statistical fields",
        )
        declared[next(iter(unresolved))] = remaining
    for path in assessment["unverified"]:
        from assurance import pointer

        value = pointer(result, path)
        require(
            not isinstance(value, (float, int)),
            "Unverified numeric answer in partial result: " + path,
        )
    return {
        "case_id": index["case_id"],
        "status": "partial",
        "null_fields": empty,
        "null_by_run": declared,
        "inferred_by_elimination": sorted(unresolved),
        "unavailable": {k: index["runs"][k]["issues"] for k in sorted(bad)},
        "retained": sorted(set(index["runs"]) - bad),
        "note": "Unavailable fields are not zero. Match each to the question before use.",
    }
