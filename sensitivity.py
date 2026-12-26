"""Compare like estimands on the original scale. Preserve every member of each family."""

from probabilities import corrected, rejected
import math


def leverage(rows, method):
    """Flag unusually high leverage in a one-predictor model with intercept."""
    if method not in ("ols", "pearson"):
        return None
    n = len(rows)
    if n < 4:
        return None
    origin = float(rows[0]["x"])
    x = [float(row["x"]) - origin for row in rows]
    center = math.fsum(x) / n
    ss = [(v - center) ** 2 for v in x]
    total = math.fsum(ss)
    if not total:
        return None
    j = max(range(n), key=ss.__getitem__)
    hat = 1 / n + ss[j] / total
    threshold = max(0.5, 4 / n)
    if hat > threshold:
        return dict(record=int(rows[j]["record"]), hat=hat, threshold=threshold)
    return None


def hypotheses(r):
    for i, row in enumerate(r.get("contrasts", [])):
        yield "contrasts/" + str(i), row
    for key in ("association", "omnibus"):
        if key in r:
            yield key, r[key]


def metric(node, method):
    if method == "pearson" and "r" in node:
        return "r"
    return next((key for key in ("slope", "rho", "mean_diff", "cliffs_delta") if key in node), None)


def sign(x):
    return int(x > 0) - int(x < 0)


def compare(r, alt, p):
    old, new = dict(hypotheses(r)), dict(hypotheses(alt))
    if old.keys() != new.keys():
        raise ValueError("Different estimands or missing comparisons")
    changes = []
    if p["method"] == "describe":
        if r["by_group"].keys() != alt["by_group"].keys():
            raise ValueError("Descriptive strata changed")
        groups = [("overall", r["overall"], alt["overall"])]
        if p.get("group"):
            groups += [(g, d, alt["by_group"][g]) for g, d in r["by_group"].items()]
        for label, a, b in groups:
            if not a["n"] or not b["n"]:
                if a["n"] != b["n"]:
                    changes.append(f"Stratum gained or lost all observations: {label}")
                continue
            for metric_name in ("mean", "median"):
                if sign(a[metric_name]) != sign(b[metric_name]):
                    changes.append(
                        f"Descriptive sign changed: {label} {metric_name} {a[metric_name]:.6g} → {b[metric_name]:.6g}"
                    )
            if (a.get("mean_t_ci") is None) != (b.get("mean_t_ci") is None):
                changes.append("Mean interval availability changed: " + label)
            elif a.get("mean_t_ci") and b.get("mean_t_ci"):

                def covers_zero(d):
                    lo, hi = d["mean_t_ci"]
                    return lo <= 0 <= hi

                if covers_zero(a) != covers_zero(b):
                    changes.append("Mean interval changed zero coverage: " + label)
    for name, a in old.items():
        b = new[name]
        for key in ("first", "second"):
            if a.get(key) != b.get(key):
                raise ValueError("Changed contrast labels at " + name)
        effect = metric(a, p["method"])
        if effect != metric(b, p["method"]):
            raise ValueError("Different effect metrics at " + name)
        label = f"{a['first']} vs {a['second']}" if "first" in a else name
        if effect:
            left, right = sign(a[effect]), sign(b[effect])
            if left != right:
                what = "Direction reversed" if left and right else "Effect reached or left zero"
                changes.append(f"{what}: {label} {effect} {a[effect]:.6g} → {b[effect]:.6g}")
        if rejected(a, p) != rejected(b, p):
            changes.append(f"Raw p crossed alpha: {label} {a['p']:.6g} → {b['p']:.6g}")
        if "reject_holm" in a and a["reject_holm"] != b["reject_holm"]:
            changes.append(f"Within-outcome Holm decision changed: {label}")
    return changes


def verify_alternatives(folder, plan, r, manifest, parse):
    rules = set(plan.get("sensitivity", []))
    from assurance import table

    flag = leverage(table(folder / "clean.csv"), plan["method"])
    if flag:
        rules.add("max_leverage")
    if not rules:
        if "sensitivity.json" in manifest or r.get("sensitivity"):
            raise ValueError("Undeclared sensitivity")
        return
    if "sensitivity.json" not in manifest:
        raise ValueError("Missing sensitivity results")
    tests = parse(folder / "sensitivity.json")
    if set(tests) != rules or r.get("sensitivity") != {k: v["status"] for k, v in tests.items()}:
        raise ValueError("Missing or altered sensitivity status")
    for name, alt in tests.items():
        status = alt["status"]
        drop, restore = alt["dropped_records"], alt["restored_records"]
        if status == "no change":
            if drop or restore or alt.get("changes") or name == "max_leverage":
                raise ValueError("Unexplained sample changes")
            continue
        if name == "max_leverage" and (drop != [flag["record"]] or alt.get("diagnostic") != flag):
            raise ValueError("Wrong high-leverage observation")
        if status not in ("computed", "review", "partial") or not (drop or restore):
            raise ValueError("Bad sensitivity status or sample")
        if alt["included"] != r["flow"]["included"] - len(drop) + len(restore):
            raise ValueError("Inconsistent sensitivity sample size")
        if status == "partial":
            if not alt.get("reason") or r["status"] != "review":
                raise ValueError("Unavailable sensitivity not flagged")
            continue
        expected = compare(r, alt, plan)
        if expected != alt.get("changes", []):
            raise ValueError("Sensitivity changes do not match the estimates")
        if (expected or alt.get("issues")) and (status != "review" or r["status"] != "review"):
            raise ValueError("Sensitivity requires review")
        if expected and not any("Sensitivity " + name + " changed" in s for s in r["issues"]):
            raise ValueError("Hidden sensitivity warning")


def family_alternatives(rows, checked, root, spec, parse):
    """Apply each named rule to all outcomes requesting it, holding others fixed."""
    sources = {}
    for name, e in rows.items():
        folder, key = e["source"].split("#/", 1)
        path = (root / folder).resolve()
        r = checked[path]
        tests = parse(path / "sensitivity.json") if r.get("sensitivity") else {}
        sources[name] = (key, r, tests)
    answer = {}
    for rule in sorted({k for _, _, tests in sources.values() for k in tests}):
        terms, sample, missing, flags = {}, {}, [], []
        for name, (key, r, tests) in sources.items():
            alt = tests.get(rule)
            state = "not requested" if alt is None else alt["status"]
            sample[name] = dict(
                state=state,
                main=r["flow"]["included"],
                alternative=alt.get("included", r["flow"]["included"])
                if alt
                else r["flow"]["included"],
                main_test=rows[name]["sample"],
                alternative_test=None,
            )
            if state == "partial":
                missing.append(name)
                continue
            if state == "review":
                flags.append(name)
            node = dict(hypotheses(r if state in ("not requested", "no change") else alt))[key]
            if "first" in node:
                n = (
                    str(node["n1"]) + " pairs"
                    if "dz" in node
                    else str(node["n1"]) + " / " + str(node["n2"])
                )
            else:
                n = str(sample[name]["alternative"])
            sample[name]["alternative_test"] = n
            terms[name] = node
        if missing:
            answer[rule] = dict(
                status="partial",
                sample=sample,
                unavailable=missing,
                reason="At least one prespecified test is unavailable. No smaller family was used.",
            )
            continue
        from probabilities import simulation_risk

        risk = simulation_risk(terms, spec)
        probs = corrected(terms.values(), spec.get("adjust", "holm"))
        result, changed = {}, []
        for (name, node), value in zip(terms.items(), probs):
            decision = rejected(
                value, dict(alpha=spec.get("alpha", 0.05), reject_if=spec.get("reject_if", "<="))
            )
            result[name] = dict(p=node["p"], adjusted_p=float(value), reject=decision)
            if decision != rows[name]["reject"]:
                changed.append(name)
        answer[rule] = dict(
            status="review" if changed or flags or risk else "computed",
            mc_review=risk,
            sample=sample,
            changed=changed,
            review=flags,
            results=result,
        )
    return answer
