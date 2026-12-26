"""Two-sided inference on a fixed, audited analysis set."""

import math
from decimal import Decimal
from itertools import combinations, permutations

import numpy as np
from scipy import stats as st
from scipy.special import gammaln
from probabilities import corrected, mw_counts, rejected
from evidence import pair_delta


def scalar(v):
    return float(v) if np.isfinite(v) else None


def ci_t(m, se, df, alpha):
    d = float(st.t.isf(alpha / 2, df) * se)
    return [m - d, m + d]


def describe(a, alpha, iid=True):
    a = np.asarray(a, float)
    n = len(a)
    if not n:
        return {"n": 0}
    mn, q1, med, q3, mx = np.quantile(a, [0, 0.25, 0.5, 0.75, 1])
    mean = a.mean()
    if mn == mx:
        mean = mn
    sd = (0.0 if mn == mx else a.std(ddof=1)) if n > 1 else None
    se = sd / math.sqrt(n) if n > 1 and iid else None
    width = q3 - q1
    r = dict(
        n=n,
        mean=mean,
        sd=sd,
        se=se,
        variance=sd**2 if n > 1 else None,
        min=mn,
        q1=q1,
        median=med,
        q3=q3,
        max=mx,
        iqr=width,
        fences=[q1 - 1.5 * width, q3 + 1.5 * width],
        distinct=len(np.unique(a)),
        mean_t_ci=ci_t(mean, se, n - 1, alpha) if iid and n > 1 and sd > 0 else None,
        skew=scalar(st.skew(a, bias=False)) if n >= 3 and mn < mx else None,
        excess_kurtosis=scalar(st.kurtosis(a, bias=False)) if n >= 4 and mn < mx else None,
    )
    if 3 <= n <= 5000 and mn < mx:
        w, p = st.shapiro(a)
        r["shapiro"] = {"W": w, "p": p}
    else:
        r["shapiro"] = {"unavailable": "constant or n outside 3..5000"}
    return r


def holm(ps):
    return list(map(float, corrected(ps, "holm")))


def md(a, b, kind, alpha, family):
    n, m = len(a), len(b)
    v, w = np.var(a, ddof=1), np.var(b, ddof=1)
    s = math.sqrt(((n - 1) * v + (m - 1) * w) / (n + m - 2))
    diff = a.mean() - b.mean()
    if kind == "paired":
        delta = a - b
        diff = delta.mean()
        scale = max(np.max(np.abs(a)), np.max(np.abs(b)))
        if np.ptp(delta) <= 8 * np.finfo(float).eps * scale:
            raise ValueError("Constant or numerically unresolved paired differences")
        s = delta.std(ddof=1)
        se = s / math.sqrt(n)
        df = n - 1
    elif kind == "pooled":
        df = n + m - 2
        se = s * math.sqrt(1 / n + 1 / m)
    else:
        se = math.sqrt(v / n + w / m)
        df = se**4 / ((v / n) ** 2 / (n - 1) + (w / m) ** 2 / (m - 1))
    if not se > 0:
        raise ValueError("Zero contrast standard error")
    t = diff / se
    p = 2 * st.t.sf(abs(t), df)
    effect = (
        {"dz": diff / s}
        if kind == "paired"
        else {
            "cohen_d_pooled": diff / s,
            "hedges_g": diff
            / s
            * math.exp(
                gammaln((n + m - 2) / 2)
                - 0.5 * math.log((n + m - 2) / 2)
                - gammaln((n + m - 3) / 2)
            ),
        }
    )
    return dict(
        test=kind + "_t",
        mean_diff=diff,
        se=se,
        t=t,
        df=df,
        p=p,
        ci=ci_t(diff, se, df, alpha),
        bonferroni_ci=ci_t(diff, se, df, alpha / family),
        **effect,
    )


def delta(a, b):
    b = np.sort(b)
    return float(
        (np.searchsorted(b, a, "left") + np.searchsorted(b, a, "right") - len(b)).mean() / len(b)
    )


def boot(fn, groups, p, paired=False):
    rng = np.random.default_rng(p.get("seed", 1729))
    samples = []
    for _ in range(p.get("B", 2000)):
        if paired:
            ind = rng.integers(len(groups[0]), size=len(groups[0]))
            arr = [a[ind] for a in groups]
        else:
            arr = [rng.choice(a, size=len(a)) for a in groups]
        v = fn(*arr)
        if np.isfinite(v):
            samples.append(v)
    alpha = p["alpha"]
    interval = dict(
        method="percentile paired rows" if paired else "percentile within groups",
        valid=len(samples),
        requested=p.get("B", 2000),
        ci=np.quantile(samples, [alpha / 2, 1 - alpha / 2]).tolist()
        if len(samples) >= 0.95 * p.get("B", 2000)
        else None,
    )
    if interval["ci"] is None:
        interval["reason"] = "Fewer than 95% finite resamples"
    elif interval["ci"][0] == interval["ci"][1]:
        suppress_interval(interval, "Degenerate bootstrap percentiles; precision unavailable")
    return interval


def suppress_interval(interval, reason):
    if interval["ci"] is not None:
        interval["diagnostic_quantiles"] = interval["ci"]
    interval.update(ci=None, reason=reason)


def standardized(a, b, test, p):
    """Resample the same experimental units as the point estimate."""
    n, m = len(a), len(b)
    paired = test == "paired"
    df = n + m - 2
    correction = math.exp(gammaln(df / 2) - 0.5 * math.log(df / 2) - gammaln((df - 1) / 2))

    def effect(x, y):
        if paired:
            z = x - y
            if np.ptp(z) <= 8 * np.finfo(float).eps * max(np.max(np.abs(x)), np.max(np.abs(y))):
                return np.nan
            return z.mean() / z.std(ddof=1)
        if not np.ptp(x) and not np.ptp(y):
            return np.nan
        pooled = math.sqrt(((n - 1) * x.var(ddof=1) + (m - 1) * y.var(ddof=1)) / df)
        return correction * (x.mean() - y.mean()) / pooled if pooled else np.nan

    return boot(effect, [a, b], p, paired)


def eta(*groups):
    means = np.array([a.mean() for a in groups])
    sizes = np.array([len(a) for a in groups])
    ssb = np.sum(sizes * (means - np.average(means, weights=sizes)) ** 2)
    ssw = sum(np.sum((a - m) ** 2) for a, m in zip(groups, means))
    return ssb / (ssb + ssw) if ssb + ssw > 0 else np.nan


def rank_omnibus_tail(groups, seed):
    # Under the exchangeable null, the tie correction is invariant to permutations.
    # Using centered integer ranks and a common denominator avoids boundary rounding.
    sizes = [len(g) for g in groups]
    ranks = (2 * st.rankdata(np.concatenate(groups)) - sum(sizes) - 1).astype(np.int64)
    starts = np.cumsum([0] + sizes[:-1])
    common = math.lcm(*sizes)
    weights = [common // n for n in sizes]

    def score(v):
        sums = np.add.reduceat(v, starts)
        return sum(int(a) ** 2 * w for a, w in zip(sums, weights))

    observed = score(ranks)
    if len(ranks) <= 8:
        hits = sum(score(v) >= observed for v in permutations(ranks.tolist()))
        count = math.factorial(len(ranks))
        return dict(
            p=hits / count,
            p_ratio=[hits, count],
            p_method="exact allocation permutation",
            permutations=count,
            extreme=hits,
        )
    rng = np.random.default_rng(seed)
    total = 9999
    hits = sum(score(rng.permutation(ranks)) >= observed for _ in range(total))
    prob = (hits + 1) / (total + 1)
    return dict(
        p=prob,
        p_method="Monte Carlo allocation permutation (+1)",
        p_ratio=[hits + 1, total + 1],
        permutations=total,
        extreme=hits,
        seed=seed,
        mc_se_approx=math.sqrt(prob * (1 - prob) / total),
    )


def omnibus(groups, kind, p):
    k = len(groups)
    n = sum(map(len, groups))
    sizes = np.array(list(map(len, groups)))
    means = np.array([a.mean() for a in groups])
    vs = np.array([a.var(ddof=1) for a in groups])
    if kind == "kruskal":
        h, prob = st.kruskal(*groups)
        tail = (
            rank_omnibus_tail(groups, p.get("seed", 1729))
            if min(sizes) < 5
            else dict(p=prob, p_method="chi-square approximation")
        )

        def epsilon(*arr):
            if np.ptp(np.concatenate(arr)) == 0:
                return np.nan
            return (st.kruskal(*arr).statistic - k + 1) / (n - k)

        return dict(
            test="Kruskal-Wallis (tie corrected)",
            H=h,
            df=k - 1,
            **tail,
            p_chi2=prob,
            rank_eta2_H=(h - k + 1) / (n - k),
            rank_eta2_boot=boot(epsilon, groups, p),
        )
    ssb = np.sum(sizes * (means - np.average(means, weights=sizes)) ** 2)
    ssw = np.sum((sizes - 1) * vs)
    msw = ssw / (n - k)
    if kind == "anova":
        f = ssb / (k - 1) / msw
        df2 = n - k
    else:
        weights = sizes / vs
        term = np.sum((1 - weights / weights.sum()) ** 2 / (sizes - 1)) / (k * k - 1)
        f = (
            np.sum(weights * (means - np.average(means, weights=weights)) ** 2)
            / (k - 1)
            / (1 + 2 * (k - 2) * term)
        )
        df2 = 1 / (3 * term)
    effect = ssb / (ssb + ssw)
    interval = boot(eta, groups, p)
    if min(effect, 1 - effect) <= 64 * np.finfo(float).eps:
        suppress_interval(
            interval, "Descriptive eta squared at boundary; unreliable percentile coverage"
        )
    interval["interpretation"] = "Descriptive only; do not test zero with percentile bounds"
    return dict(
        test=kind,
        F=f,
        df1=k - 1,
        df2=df2,
        p=st.f.sf(f, k - 1, df2),
        ss_between=ssb,
        ss_within=ssw,
        eta2_descriptive=effect,
        eta2_boot=interval,
        **({"omega2": (ssb - (k - 1) * msw) / (ssb + ssw + msw)} if kind == "anova" else {}),
    )


def spearman_test(x, y, seed):
    # Doubled midranks centered on zero let us compare extreme tails exactly even with ties.
    n = len(x)
    a = (2 * st.rankdata(x) - n - 1).astype(np.int64)
    b = (2 * st.rankdata(y) - n - 1).astype(np.int64)
    observed = abs(int(a @ b))
    if n <= 9:
        aa = a.tolist()
        hits = sum(
            abs(sum(xi * yi for xi, yi in zip(aa, perm))) >= observed
            for perm in permutations(b.tolist())
        )
        total = math.factorial(n)
        return dict(
            p=hits / total,
            p_ratio=[hits, total],
            p_method="exact permutation",
            extreme=hits,
            permutations=total,
        )
    if (np.array_equal(a, b) or np.array_equal(a, -b)) and len(np.unique(a)) == n:
        logp = math.log(2) - math.lgamma(n + 1)
        if n <= 1000:
            count = math.factorial(n)
            return dict(
                p=2 / count,
                p_ratio=[2, count],
                p_method="exact perfect ordering, no ties",
                log_p=logp,
            )
        return dict(p=math.exp(logp), p_method="exact perfect ordering, no ties", log_p=logp)
    if n <= 499 or np.array_equal(a, b) or np.array_equal(a, -b):
        rng = np.random.default_rng(seed)
        total = 9999
        hits = sum(abs(int(a @ rng.permutation(b))) >= observed for _ in range(total))
        prob = (hits + 1) / (total + 1)
        return dict(
            p=prob,
            p_method="Monte Carlo permutation (+1)",
            p_ratio=[int(hits) + 1, total + 1],
            permutations=total,
            extreme=hits,
            seed=seed,
            mc_se_approx=math.sqrt(prob * (1 - prob) / total),
        )
    return dict(p=float(st.spearmanr(x, y).pvalue), p_method="large-sample approximation")


def regression(x, y, p):
    n = len(x)
    if n < 4 or min(np.ptp(x), np.ptp(y)) == 0:
        raise ValueError("Need ≥4 records and variation on both axes")
    alpha = p["alpha"]
    if p["method"] == "spearman":

        def rho(a, b):
            if min(np.ptp(a), np.ptp(b)) == 0:
                return np.nan
            return st.spearmanr(a, b).statistic

        r = rho(x, y)
        interval = boot(rho, [x, y], p, True)
        if abs(r) >= 1 - 1e-14:
            suppress_interval(interval, "Perfect rank ordering: degenerate percentile interval")
        return dict(
            test="Spearman", rho=r, rho_boot=interval, **spearman_test(x, y, p.get("seed", 1729))
        )
    x_local, y_local = x - x[0], y - y[0]
    fit = st.linregress(x_local, y_local)
    intercept = math.fsum((y[0], fit.intercept, -fit.slope * x[0]))
    r = fit.rvalue
    centered_x, centered_y = x_local - x_local.mean(), y_local - y_local.mean()
    residual = centered_y - centered_x * fit.slope
    sse = float(residual @ residual)
    sst = float(centered_y @ centered_y)
    se = math.sqrt(sse / (n - 2) / float(centered_x @ centered_x))
    # linregress may derive nonzero uncertainty from a rounded |r| just below 1.
    # Use the observed residuals and retain the descriptive relation on failure.
    if abs(r) >= 1 or sse <= np.finfo(float).eps * sst or not se > 0:
        return dict(
            test="simple OLS / Pearson",
            inference="unavailable",
            reason="Perfect or numerically unresolved fit; inspect deterministic relation",
            slope=fit.slope,
            intercept=intercept,
            r=r,
            r2=r * r,
            df=n - 2,
            sse=sse,
            slope_ci=None,
            fisher_r_ci=None,
            se=None,
            p=None,
            t=None,
            residuals=describe(residual, alpha, iid=False),
        )
    return dict(
        test="simple OLS / Pearson",
        slope=fit.slope,
        intercept=intercept,
        slope_ci=ci_t(fit.slope, se, n - 2, alpha),
        se=se,
        sse=sse,
        t=fit.slope / se,
        df=n - 2,
        p=2 * st.t.sf(abs(fit.slope / se), n - 2),
        r=r,
        r2=r * r,
        fisher_r_ci=np.tanh(
            np.arctanh(r) + np.array([-1, 1]) * st.norm.isf(alpha / 2) / math.sqrt(n - 3)
        ).tolist(),
        residuals=describe(residual, alpha, iid=False),
    )


def decimal_fences(values):
    # Type 7 interpolation, using the decimal representation of normalized measurements.
    ordered = sorted(values)

    def quartile(q):
        i, r = divmod((len(ordered) - 1) * q, 4)
        return ordered[i] if not r else (ordered[i] * (4 - r) + ordered[i + 1] * r) / 4

    lo, hi = quartile(1), quartile(3)
    span = Decimal("1.5") * (hi - lo)
    return lo - span, hi + span


def analyze(log, p, result):
    alpha = p["alpha"]
    kind = p["method"]
    used = [e for e in log if e["used"]]
    for name in ("y", "x"):
        if any(abs(e.get(name) or 0) > 1e70 or 0 < abs(e.get(name) or 0) < 1e-70 for e in used):
            raise ValueError("Rescale " + name + " and document the unit before inference")
    levels = p.get(
        "levels",
        sorted(
            {
                e["group"]
                for e in log
                if not {"missing_group", "outside_scope"}.intersection(e.get("reasons", []))
            }
        ),
    )
    if len(set(levels)) != len(levels) or not all(isinstance(x, str) for x in levels):
        raise ValueError("levels must be distinct strings")
    cells = {label: [] for label in levels}
    for e in used:
        cells[e["group"]].append(e)
    if p.get("pair"):
        for cell in cells.values():
            cell.sort(key=lambda e: e["pair"])
    groups = {k: np.asarray([e["y"] for e in cell], float) for k, cell in cells.items()}
    result["by_group"] = {k: describe(a, alpha) for k, a in groups.items()}
    result["overall"] = describe([e["y"] for e in used], alpha, iid=kind != "paired")
    for k, cell in cells.items():
        if not cell:
            continue
        decimals = [Decimal(str(e["y"])) for e in cell]
        lo, hi = decimal_fences(decimals)
        result["by_group"][k]["fences"] = [float(lo), float(hi)]
        for e, v in zip(cell, decimals):
            e["flag_iqr"] = not lo <= v <= hi
        result["by_group"][k]["flagged_records"] = [e["record"] for e in cell if e["flag_iqr"]]
    if not used:
        raise ValueError("No eligible observations")
    if kind == "describe":
        return
    if kind in ("ols", "pearson", "spearman"):
        if p.get("group"):
            raise ValueError("For grouped regression specify separate models explicitly")
        x = np.asarray([e["x"] for e in used])
        result["x_summary"] = describe(x, alpha)
        result["association"] = regression(x, groups["all"], p)
        if result["association"].get("inference") == "unavailable":
            raise ValueError(result["association"]["reason"])
        if kind == "spearman" and result["association"]["rho_boot"]["ci"] is None:
            result.setdefault("issues", []).append(
                "Spearman bootstrap interval unavailable; review rank ties or degeneracy"
            )
        return
    k = len(levels)
    arrays = list(groups.values())
    if k < 2 or min(map(len, arrays)) < 2:
        raise ValueError("Need ≥2 groups, ≥2 usable observations each")
    if kind == "paired":
        if k != 2 or not p.get("pair"):
            raise ValueError("Expected exactly two paired conditions")
        decimal_diffs = [pair_delta(a, b) for a, b in zip(cells[levels[0]], cells[levels[1]])]
        diffs = np.asarray(decimal_diffs, dtype=float)
        if len(set(decimal_diffs)) != len(set(diffs)):
            raise ValueError(
                "Pair differences collide after conversion. Rescale using a decimal origin."
            )
        delta_error = float(np.max(np.abs((arrays[0] - arrays[1]) - diffs)))
        if delta_error > 1e-8 * max(float(np.max(np.abs(diffs))), 1e-300):
            result.setdefault("issues", []).append(
                "Paired subtraction loses precision in binary64. Exact decimal readings were differenced "
                "before conversion. Inspect raw decimal_y and delta, not rounded group means."
            )
        averages = (arrays[0] + arrays[1]) / 2
        result["pair_averages"] = describe(averages, alpha)
        result["overall"].update(
            n_units=len(averages),
            se_basis="mean of independent pair averages",
            mean_df=len(averages) - 1,
            se=result["pair_averages"]["se"],
            mean_t_ci=result["pair_averages"]["mean_t_ci"],
        )
        result["differences"] = describe(diffs, alpha)
        result["differences"].update(
            calculation="decimal subtraction before float conversion",
            max_binary_subtraction_error=delta_error,
        )
        left, right = decimal_fences(decimal_diffs)
        result["differences"]["fences"] = [float(left), float(right)]
        for e in log:
            e["flag_delta_iqr"] = False
        flagged = []
        for a, b, value in zip(cells[levels[0]], cells[levels[1]], decimal_diffs):
            if a["pair"] != b["pair"]:
                raise ValueError("Unaligned pairs")
            if value < left or value > right:
                a["flag_delta_iqr"] = b["flag_delta_iqr"] = True
                flagged.append(a["pair"])
        result["differences"].update(flagged_pairs=flagged, first=levels[0], second=levels[1])
    else:
        if min(np.ptp(a) for a in arrays) == 0:
            raise ValueError("Constant group; inspect measurement/assumptions")
        lev, lp = st.levene(*arrays, center="median")
        result["brown_forsythe"] = dict(F=scalar(lev), p=scalar(lp), df1=k - 1, df2=len(used) - k)
    if kind in ("anova", "welch_anova", "kruskal"):
        result["omnibus"] = omnibus(arrays, kind, p)
        for key, item in result["omnibus"].items():
            if key.endswith("_boot") and item["ci"] is None:
                result.setdefault("issues", []).append(key + ": " + item["reason"])
    elif kind not in ("welch", "paired", "pooled", "mannwhitney") or k != 2:
        raise ValueError("Incompatible method/group count")
    if k > 15 and "contrasts" not in p:
        raise ValueError(
            "High group cardinality; confirm group semantics and specify planned contrasts or []"
        )
    pairs = p["contrasts"] if "contrasts" in p else list(combinations(levels, 2))
    if not pairs:
        if "omnibus" not in result:
            raise ValueError("No contrast specified")
        return
    seen = set()
    estimates = []
    for u, v in pairs:
        if u == v or frozenset((u, v)) in seen:
            raise ValueError("Invalid or repeated contrast")
        seen.add(frozenset((u, v)))
        a, b = groups[u], groups[v]
        if kind in ("kruskal", "mannwhitney"):
            exact = min(len(a), len(b)) <= 8 and len(np.unique(np.r_[a, b])) == len(a) + len(b)
            method = "exact" if exact else "asymptotic"
            counts = None
            if exact:
                stat = int(st.rankdata(np.r_[a, b])[: len(a)].sum()) - len(a) * (len(a) + 1) // 2
                counts = mw_counts(len(a), len(b), stat)
                prob = counts[0] / counts[1]
            else:
                stat, prob = st.mannwhitneyu(a, b, alternative="two-sided", method=method)
            n = len(a) + len(b)
            allocations = math.comb(n, min(len(a), len(b))) if n <= 500 else 100001
            if not exact and allocations <= 100000:
                ranks = (2 * st.rankdata(np.r_[a, b]) - n - 1).astype(int).tolist()
                observed = abs(sum(ranks[: len(a)]))
                hits = sum(
                    abs(sum(c)) >= observed for c in combinations(ranks, min(len(a), len(b)))
                )
                prob = hits / allocations
                counts = [hits, allocations]
                method = "exact allocation permutation"
            est = dict(
                test="Mann-Whitney " + method,
                U=stat,
                p=prob,
                cliffs_delta=delta(a, b),
                delta_boot=boot(delta, [a, b], p),
            )
            if counts is not None:
                est["p_ratio"] = counts
        else:
            test = {"anova": "pooled", "welch_anova": "welch"}.get(kind, kind)
            # Reuse the same decimal differences for the t statistic, dz and paired resampling.
            if test == "paired":
                a, b = diffs, np.zeros_like(diffs)
            est = md(a, b, test, alpha, len(pairs))
            est["dz_boot" if test == "paired" else "hedges_g_boot"] = standardized(a, b, test, p)
        estimates.append(dict(first=u, second=v, n1=len(a), n2=len(b), **est))
    for e, adj in zip(estimates, corrected(estimates, "holm")):
        e.update(p_holm=float(adj), reject_holm=rejected(adj, p))
        for key, item in e.items():
            if key.endswith("_boot") and item["ci"] is None:
                result.setdefault("issues", []).append(
                    f"{e['first']} vs {e['second']} {key}: " + item["reason"]
                )
    result["contrasts"] = estimates
