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


def simulation(hits, total, seed, label):
    """The interval is for the simulation tail probability, not for an effect."""
    prob = (hits + 1) / (total + 1)
    interval = st.binomtest(int(hits), total).proportion_ci(confidence_level=0.99, method="exact")
    return dict(
        p=prob,
        p_method=label,
        p_ratio=[int(hits) + 1, total + 1],
        permutations=total,
        extreme=int(hits),
        seed=seed,
        mc_se_approx=math.sqrt(prob * (1 - prob) / total),
        mc_interval99=[float(interval.low), float(interval.high)],
    )


def allocation_counts(ranks, k, observed, budget=600000):
    """Number of label allocations, including the multiplicity of tied ranks."""
    from collections import Counter

    n = len(ranks)
    if n > 4096:
        return None
    blocks = sorted(Counter(map(int, ranks)).items(), key=lambda z: z[1])
    # Leave the largest tie block for last, when its allocation is fixed.
    states = {(0, 0): 1}
    left = n
    for value, size in blocks:
        left -= size
        nxt = {}
        choices = {}
        for (used, total), weight in states.items():
            lo = max(0, k - used - left)
            hi = min(k - used, size)
            budget -= hi - lo + 1
            if budget < 0:
                return None
            for j in range(lo, hi + 1):
                if j not in choices:
                    choices[j] = math.comb(size, j)
                key = used + j, total + j * value
                nxt[key] = nxt.get(key, 0) + weight * choices[j]
        states = nxt
    count = math.comb(n, k)
    if sum(states.values()) != count:
        raise ArithmeticError("Rank allocation count mismatch")
    hits = sum(weight for (used, total), weight in states.items() if abs(total) >= observed)
    return [hits, count]


def rank_pair_tail(a, b, seed):
    """Two-sided absolute centered rank sum. Test labels are exchangeable under the null."""
    n = len(a) + len(b)
    k = min(len(a), len(b))
    ranks = (2 * st.rankdata(np.r_[a, b]) - n - 1).astype(np.int64)
    score = int(ranks[: len(a)].sum())
    stat = (score + len(a) * len(b)) / 2
    observed = abs(score)
    labels, freq = np.unique(ranks, return_counts=True)
    if len(labels) == n and ((k <= 8 and min(stat, len(a) * len(b) - stat) <= 1000000) or n <= 120):
        counts = mw_counts(len(a), len(b), int(stat))
        method = "exact U distribution"
    else:
        counts = allocation_counts(ranks, k, observed) if len(labels) < n else None
        method = "exact tied-rank allocation"
    if counts is not None:
        return stat, dict(p=counts[0] / counts[1], p_ratio=counts, p_method=method)
    if len(labels) < n:
        rng = np.random.default_rng(seed)
        draws = 9999
        hits = 0
        batch = max(1, min(256, 100000 // len(freq)))
        for start in range(0, draws, batch):
            size = min(batch, draws - start)
            if n < 1000000000:
                samples = rng.multivariate_hypergeometric(freq, k, size=size, method="marginals")
                hits += int(np.count_nonzero(np.abs(samples @ labels) >= observed))
            else:
                raise ValueError(
                    "Rank allocation too large. Use an audited external implementation."
                )
        return stat, simulation(hits, draws, seed, "Monte Carlo tied-rank allocation (+1)")
    p = st.mannwhitneyu(a, b, alternative="two-sided", method="asymptotic").pvalue
    return stat, dict(p=p, p_method="normal approximation with continuity correction")


def rank_table_tail(ranks, sizes, weights, observed):
    """Count distinct allocations to labelled slots. Equal ranks share a block."""
    values, freq = np.unique(ranks, return_counts=True)
    if len(ranks) > 2048 or len(values) > 12 or len(sizes) > 12:
        return None
    blocks = sorted(zip(freq.tolist(), values.tolist()))
    expected, slots = 1, len(ranks)
    for count, _ in blocks:
        expected *= math.comb(slots, count)
        slots -= count
    counts = list(sizes)
    sums = [0] * len(sizes)
    hits = total = work = 0

    class BudgetExceeded(Exception):
        pass

    def visit(block, col, left, ways):
        nonlocal hits, total, work
        work += 1
        if work > 100000:
            raise BudgetExceeded
        value = blocks[block][1]
        if block == len(blocks) - 1:
            statistic = sum((s + value * rem) ** 2 * w for s, rem, w in zip(sums, counts, weights))
            total += ways
            if statistic >= observed:
                hits += ways
            return
        capacity = counts[col]
        lo = max(0, left - sum(counts[col + 1 :]))
        for take in range(lo, min(left, capacity) + 1):
            counts[col] -= take
            sums[col] += value * take
            mult = ways * math.comb(capacity, take)
            if left == take:
                visit(block + 1, 0, blocks[block + 1][0], mult)
            else:
                visit(block, col + 1, left - take, mult)
            counts[col] += take
            sums[col] -= value * take

    try:
        visit(0, 0, blocks[0][0], 1)
    except BudgetExceeded:
        return None  # Never combine partial enumeration with simulation.
    if total != expected or not 0 < hits <= total:
        raise ArithmeticError("Rank table count mismatch")
    return [hits, total]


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
    counts = rank_table_tail(ranks, sizes, weights, observed)
    if counts is not None:
        return dict(p=counts[0] / counts[1], p_ratio=counts, p_method="exact rank-table allocation")
    rng = np.random.default_rng(seed)
    total = 9999
    hits = sum(score(rng.permutation(ranks)) >= observed for _ in range(total))
    return simulation(hits, total, seed, "Monte Carlo allocation permutation (+1)")


def omnibus(groups, kind, p):
    k = len(groups)
    n = sum(map(len, groups))
    sizes = np.array(list(map(len, groups)))
    means = np.array([a.mean() for a in groups])
    vs = np.array([a.var(ddof=1) for a in groups])
    if kind == "kruskal":
        h, prob = st.kruskal(*groups)
        if k == 2:
            _, tail = rank_pair_tail(groups[0], groups[1], p.get("seed", 1729))
        else:
            tail = rank_omnibus_tail(groups, p.get("seed", 1729))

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
    if n <= 12:
        # Count all permutations by the assigned positions and integer dot product.
        # Tied observations remain distinct exchangeable labels.
        partial = {0: {0: 1}}
        ranks = b.tolist()
        for x_i in a.tolist():
            next_layer = {}
            for used, hist in partial.items():
                for j, y_j in enumerate(ranks):
                    if used & (1 << j):
                        continue
                    new = next_layer.setdefault(used | (1 << j), {})
                    delta = x_i * y_j
                    for value, weight in hist.items():
                        v = value + delta
                        new[v] = new.get(v, 0) + weight
            partial = next_layer
        full = partial[(1 << n) - 1]
        hits = sum(weight for value, weight in full.items() if abs(value) >= observed)
        total = math.factorial(n)
        if sum(full.values()) != total:
            raise ArithmeticError("Permutation count mismatch")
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
        return simulation(hits, total, seed, "Monte Carlo permutation (+1)")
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
    calculate(log, p, result)
    from probabilities import inference_notes

    notes = inference_notes(p, result)
    if notes:
        result.setdefault("issues", []).extend(notes)


def calculate(log, p, result):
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
    if kind in ("mannwhitney", "kruskal"):
        values = np.unique(np.concatenate(list(groups.values())))
        if len(values) <= 12:
            result["grade_counts"] = {
                k: [[float(v), int((a == v).sum())] for v in values] for k, a in groups.items()
            }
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
        constant = [name for name, a in groups.items() if np.ptp(a) == 0]
        if constant:
            if kind not in ("mannwhitney", "kruskal"):
                raise ValueError("Constant group; inspect measurement/assumptions")
            if np.ptp(np.concatenate(arrays)) == 0:
                raise ValueError("All ranks identical. Inspect resolution and report counts only.")
            result["constant_groups"] = constant
            result.setdefault("issues", []).append(
                "组内恒定（"
                + "、".join(constant)
                + "）。合并后有变异，保留秩检验。复核测量分辨率、编码和可交换性。"
                "不报告方差齐性诊断，组内重抽无法反映恒定组的抽样误差。"
            )
        else:
            lev, lp = st.levene(*arrays, center="median")
            result["brown_forsythe"] = dict(
                F=scalar(lev), p=scalar(lp), df1=k - 1, df2=len(used) - k
            )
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
            if np.ptp(np.r_[a, b]) == 0:
                # This pair belongs to a larger family. Preserve the fixed family size.
                stat = len(a) * len(b) / 2
                tail = dict(
                    p=1.0, p_ratio=[1, 1], p_method="exact permutation (all allocations tied)"
                )
                result.setdefault("issues", []).append(
                    f"{u} 与 {v} 合并后完全同值，所有置换统计量相同，尾部概率为 1。"
                    "保留预定比较数，不据此判断相同或等效。"
                )
            else:
                stat, tail = rank_pair_tail(a, b, p.get("seed", 1729))
            est = dict(
                test="Mann-Whitney " + tail["p_method"],
                U=stat,
                cliffs_delta=delta(a, b),
                delta_boot=boot(delta, [a, b], p),
                **tail,
            )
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
