"""Secondary regression on declared numeric columns. No implicit imputation, dummy coding or model search."""

import csv
import json
import math
import os
import platform
import shutil
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import scipy
from check import parse, require, same, verify
from estimates import describe, holm
from evidence import identifier, number, save, sha, writecsv
from scipy import stats as st


def fit(x, y, terms, alpha=0.05, cov="classical", clusters=None):
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    n = len(y)
    k = len(terms) + 1
    require(
        x.shape == (n, k - 1) and n > k and k >= 2 and 0 < alpha < 1,
        "Insufficient residual degrees of freedom or invalid design",
    )
    require(
        np.isfinite(x).all() and np.isfinite(y).all() and np.ptp(y) > 0,
        "Check values and response variation",
    )
    require(np.all(np.ptp(x, axis=0) > 0), "Constant predictor")
    local = x - x[0]
    local_center = local.mean(axis=0)
    center = x[0] + local_center
    scale = local.std(axis=0)
    z = np.column_stack((np.ones(n), (local - local_center) / scale))
    # Solve in standardized coordinates, then transform both beta and V to original units.
    q, r = np.linalg.qr(z, mode="reduced")
    cond = np.linalg.cond(z)
    require(
        np.linalg.matrix_rank(z) == k and cond < 1e10,
        "Rank deficient or numerically unstable design",
    )
    inv = np.linalg.solve(r, np.eye(k))
    transform = np.diag(np.r_[1.0, 1 / scale])
    transform[0, 1:] = -center / scale
    weights = transform @ inv @ q.T
    beta = weights @ y
    pred = q @ (q.T @ y)
    err = y - pred
    sse = err @ err
    sst = np.sum((y - y.mean()) ** 2)
    require(
        sse > sst * np.finfo(float).eps,
        "Near-perfect fit; inspect leakage or deterministic identities",
    )
    h = (q * q).sum(axis=1)
    df = n - k
    mse = sse / df
    issues = []
    unresolved = np.zeros(k, dtype=bool)
    if cond > 100:
        issues.append("Large standardized condition number; assess collinearity")
    if cov == "classical":
        vcov = (weights @ weights.T) * mse
    elif cov == "HC3":
        require(h.max() < 1 - 1e-10, "HC3 undefined at unit leverage")
        influence = weights * (err / (1 - h))
        # A varying response and positive model SSE do not guarantee that each
        # coefficient has nonzero HC3 influence. Compare in coefficient units.
        scale_bound = np.abs(weights) @ ((np.abs(pred) + np.abs(y) + np.abs(err)) / (1 - h))
        unresolved = np.sum(np.abs(influence), axis=1) <= 64 * np.finfo(float).eps * scale_bound
        for j in np.flatnonzero(unresolved):
            term = (["(Intercept)"] + list(terms))[j]
            issues.append("HC3 influence is effectively zero for " + term + "; inference withheld")
        vcov = influence @ influence.T
    elif cov == "cluster":
        require(clusters is not None and len(clusters) == n, "Missing cluster IDs")
        by = defaultdict(lambda: np.zeros(k))
        for i, c in enumerate(clusters):
            require(c is not None and c != "", "Missing cluster ID")
            by[c] += weights[:, i] * err[i]
        g = len(by)
        require(g > 1, "One cluster cannot identify uncertainty")
        sums = np.array(list(by.values()))
        # Exact within-cluster cancellation cannot identify a robust standard error.
        scale_bound = np.sum(np.abs(weights) * (np.abs(pred) + np.abs(y) + np.abs(err)), axis=1)
        if np.any(np.sum(np.abs(sums), axis=0) <= 64 * np.finfo(float).eps * scale_bound):
            raise ValueError("Numerically zero aggregate cluster scores; CR1 inference unavailable")
        vcov = (sums.T @ sums) * (g / (g - 1)) * ((n - 1) / (n - k))
        df = g - 1
        if g < 30:
            issues.append("Few independent clusters; CR1 inference may be unstable")
        if g <= k:
            issues.append("Cluster covariance may be singular; avoid joint tests")
    else:
        raise ValueError("Choose classical, HC3, or cluster covariance")
    se = np.sqrt(np.diag(vcov))
    require(np.all((se > 0) | unresolved) and np.all(np.isfinite(se)), "Undefined uncertainty")
    ts = np.divide(beta, se, out=np.full(k, np.nan), where=~unresolved)
    ps = 2 * st.t.sf(np.abs(ts), df)
    half = st.t.isf(alpha / 2, df) * se
    vifs = np.diag(np.linalg.inv(z[:, 1:].T @ z[:, 1:] / n))
    coefficients = []
    for j, name in enumerate(["(Intercept)", *terms]):
        item = dict(
            term=name,
            estimate=float(beta[j]),
            se=float(se[j]),
            df=df,
            t=float(ts[j]),
            p=float(ps[j]),
            ci=[float(beta[j] - half[j]), float(beta[j] + half[j])],
        )
        if unresolved[j]:
            item.update(se=None, t=None, p=None, ci=None, inference="unavailable")
        if j:
            item.update(
                vif=float(vifs[j - 1]), standardized=float(beta[j] * scale[j - 1] / np.std(y))
            )
        coefficients.append(item)
    if unresolved[1:].any():
        issues.append("Incomplete slope family; no Holm decisions")
        for row in coefficients[1:]:
            row["p_holm_slopes"] = None
    else:
        for row, adj in zip(coefficients[1:], holm(ps[1:])):
            row["p_holm_slopes"] = float(adj)
    balanced = h < 1 - 1e-10
    if not balanced.all():
        issues.append("Undefined single-record deletion diagnostic at unit leverage")
    cooks = np.full(n, np.nan)
    cooks[balanced] = err[balanced] ** 2 / (k * mse) * h[balanced] / (1 - h[balanced]) ** 2
    model = dict(
        n=n,
        residual_df=n - k,
        inference_df=df,
        covariance=cov,
        alpha=alpha,
        independent_clusters=len(by) if cov == "cluster" else None,
        r2=float(1 - sse / sst),
        adjusted_r2=float(1 - (sse / sst) * (n - 1) / (n - k)),
        rmse_residual=float(np.sqrt(mse)),
        standardized_condition=float(cond),
        coefficients=coefficients,
        residual_summary=describe(err, alpha, iid=False),
        issues=issues,
    )
    return model, (pred, err, h, cooks)


def adjusted(folder, specfile, out):
    folder, out = Path(folder), Path(out)
    verify(folder)
    spec = parse(specfile)
    p = parse(folder / "plan.json")
    r = parse(folder / "stats.json")
    require(
        spec.get("basis") and same(spec.get("case_id"), r["case_id"]) and r["case_id"] is not None,
        "Need same case and adjustment basis",
    )
    require(not p.get("pair"), "Paired observations require a design-specific model")
    require(
        not set(spec) - {"case_id", "basis", "terms", "cov", "cluster", "cluster_rules", "alpha"},
        "Unknown model field",
    )
    terms = spec["terms"]
    require(
        isinstance(terms, dict) and all(isinstance(v, str) and v.strip() for v in terms.values()),
        "Map each numeric predictor to its unit",
    )
    require(
        not set(terms) & {p["y"], "(Intercept)", p.get("group"), p.get("unit_column")},
        "Omit outcome and raw group or unit codes. Explicitly encode categories first",
    )
    cluster = spec.get("cluster", [])
    cov = spec.get("cov", "classical")
    require(
        isinstance(cluster, list) and bool(cluster) == (cov == "cluster"),
        "cluster must give ID fields only under cluster covariance",
    )
    require(not set(terms).intersection(cluster), "An ID must not double as a continuous predictor")
    require(len(set(cluster)) == len(cluster), "Repeated cluster ID column")
    rules = spec.get("cluster_rules", {})
    require(
        isinstance(rules, dict)
        and set(rules) <= set(cluster)
        and all(v in ("text", "integer") for v in rules.values()),
        "Invalid cluster_rules",
    )
    profile = parse(folder / "profile.json")["columns"]
    identity = {}
    for col in cluster:
        require(col in profile, "Unknown cluster ID: " + col)
        if col in p.get("key", []):
            mode = p.get("id_rules", {}).get(col, "text")
            require(rules.get(col, mode) == mode, "Cluster and parent identity rules conflict")
        else:
            storage = set(profile[col].get("storage", {})) - {"NoneType"}
            require(len(storage) <= 1 or col in rules, "Mixed cluster types; set cluster_rules")
            mode = rules.get(col, "text")
        identity[col] = mode
    with open(folder / "clean.csv", encoding="utf8", newline="") as f:
        rows = list(csv.DictReader(f))
    matrix = []
    distinct = {k: {} for k in terms}
    codes = []
    for e in rows:
        values = []
        for k in [*terms, *cluster]:
            v = e["raw." + k].strip()
            codeset = set(p.get("missing", []) + p.get("missing_by_field", {}).get(k, []))
            require(
                v and v not in codeset,
                "Missing predictor/ID at record "
                + e["record"]
                + "; explicitly define complete cases",
            )
            if k in terms:
                from decimal import Decimal

                from evidence import DECIMAL

                require(
                    not any(
                        DECIMAL.fullmatch(a) and DECIMAL.fullmatch(v) and Decimal(v) == Decimal(a)
                        for a in codeset
                    ),
                    "Numeric sentinel at record " + e["record"],
                )
                parsed = number(v)
                require(
                    distinct[k].setdefault(parsed, Decimal(v)) == Decimal(v),
                    "Distinct predictor values collide at floating precision. Center before fitting "
                    + k,
                )
                values.append(parsed)
        matrix.append(values)
        codes_for_row = json.loads(e.get("id_values") or "{}")
        codes.append(
            tuple(
                codes_for_row[k] if k in codes_for_row else identifier(e["raw." + k], identity[k])
                for k in cluster
            )
        )
    for k, data in distinct.items():
        lo, hi = min(data.values()), max(data.values())
        require(
            max(abs(lo), abs(hi)) <= (hi - lo) * 2**20 or hi == lo,
            "Large predictor offset. Subtract an exact decimal origin before adjusted fitting: "
            + k,
        )
    m, (pred, resid, lev, cook) = fit(
        matrix,
        [float(e["y"]) for e in rows],
        list(terms),
        spec.get("alpha", p["alpha"]),
        cov,
        codes,
    )
    m.update(
        case_id=p["case_id"],
        unit=p["unit"],
        basis=spec["basis"],
        terms=terms,
        cluster_rules=identity,
        source_manifest=sha(folder / "sha256.json"),
        source_directory=os.path.relpath(folder.resolve(), out.resolve()),
        parent_status=r["status"],
        parent_issues=r["issues"],
        parent_warnings=r["warnings"],
        environment=dict(
            python=platform.python_version(), numpy=np.__version__, scipy=scipy.__version__
        ),
    )
    m["status"] = "review" if m["issues"] or r["status"] == "review" else "computed"
    out.mkdir(parents=True, exist_ok=False)
    save(out / "adjusted.json", m)
    save(out / "model.json", spec)
    writecsv(
        out / "influence.csv",
        ["record", "fitted", "residual", "leverage", "cook_distance", "cluster_id"],
        [
            (
                row["record"],
                a,
                b,
                c,
                d if math.isfinite(d) else None,
                json.dumps(code, ensure_ascii=False) if code else None,
            )
            for row, a, b, c, d, code in zip(rows, pred, resid, lev, cook, codes)
        ],
    )
    for file in [
        "adjusted.py",
        "check.py",
        "evidence.py",
        "estimates.py",
        "probabilities.py",
        "assurance.py",
        "report.py",
        "figuredata.py",
    ]:
        shutil.copyfile(Path(__file__).with_name(file), out / file)
    save(out / "sha256.json", {f.name: sha(f) for f in sorted(out.iterdir()) if f.is_file()})
    print(m["status"], m["n"], m["covariance"], m["issues"])
    return m


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit("adjusted.py VERIFIED_RUN MODEL.json NEW_DIR")
    adjusted(*sys.argv[1:])
