"""Exact finite-sample counts, multiplicity and explicit equality conventions (standard library)."""

import math
from fractions import Fraction


def as_ratio(value):
    """Use declared decimal values or exact counts, never a tolerance around alpha."""
    if isinstance(value, dict):
        p = value["p"]
        if "p_ratio" in value:
            num, den = value["p_ratio"]
            if type(num) is not int or type(den) is not int or not 0 < num <= den:
                raise ValueError("Invalid tail counts")
            r = Fraction(num, den)
            if float(r) != p:
                raise ValueError("p does not match recorded counts")
            return r
        value = p
    r = value if isinstance(value, Fraction) else Fraction(str(value))
    if not 0 <= r <= 1:
        raise ValueError("Probability out of range")
    return r


def decision_rule(plan):
    rule = plan.get("reject_if", "<=")
    if rule not in ("<=", "<"):
        raise ValueError("Use reject_if <= or <")
    return rule


def rejected(value, plan):
    p, alpha = as_ratio(value), as_ratio(plan["alpha"])
    return p <= alpha if decision_rule(plan) == "<=" else p < alpha


def corrected(values, method):
    """Return fractions in input order. Round only when serializing a probability."""
    ps = [as_ratio(e) for e in values]
    m = len(ps)
    one = Fraction(1)
    if method == "bonferroni":
        return [min(one, p * m) for p in ps]
    order = sorted(range(m), key=ps.__getitem__)
    out = [one] * m
    if method == "holm":
        bound = Fraction(0)
        for i, j in enumerate(order):
            bound = max(bound, min(one, ps[j] * (m - i)))
            out[j] = bound
    elif method == "bh":
        bound = one
        for i in reversed(range(m)):
            j = order[i]
            bound = min(bound, ps[j] * m / (i + 1))
            out[j] = bound
    else:
        raise ValueError("Unsupported adjustment")
    return out


def inference_notes(plan, record):
    notes = []
    contrasts = record.get("contrasts", [])
    if contrasts:
        risky = simulation_risk(
            {str(i): row for i, row in enumerate(contrasts)}, dict(plan, adjust="holm")
        )
        for index in risky:
            node = contrasts[int(index)]
            notes.append(
                f"Monte Carlo 误差可能改变 {node['first']} 对 {node['second']} 的终点内 Holm 判决。"
            )
    for row in [record.get("association", {}), record.get("omnibus", {}), *contrasts]:
        if "mc_interval99" in row:
            lo, hi = row["mc_interval99"]
            if rejected(lo, plan) != rejected(hi, plan):
                notes.append("Monte Carlo 误差可能改变原始判决，须增加模拟精度或按原设计精确复算。")
        if row.get("delta_boot", {}).get("ci"):
            lo, hi = row["delta_boot"]["ci"]
            if (lo <= 0 <= hi) == rejected(row, plan):
                notes.append(
                    f"{row['first']} 对 {row['second']} 的 Cliff δ 重抽区间与秩检验判断不同，须复核。"
                )
        if row.get("fisher_r_ci") is not None:
            lo, hi = row["fisher_r_ci"]
            if (lo <= 0 <= hi) == rejected(row, plan):
                notes.append(
                    "Fisher z 近似区间覆盖零与双侧 t 检验的判断不一致，二者不互为反演，须复核小样本与分布假设。"
                )
        if row.get("rho_boot", {}).get("ci"):
            lo, hi = row["rho_boot"]["ci"]
            if (lo <= 0 <= hi) == rejected(row, plan):
                notes.append(
                    "Spearman 重抽区间覆盖零与双侧检验判断不同，区间并不反演检验，需复核。"
                )
        if "rank_eta2_H" in row:
            bounds = row["rank_eta2_boot"]["ci"]
            if row["rank_eta2_H"] < 0 or (
                bounds and not bounds[0] <= row["rank_eta2_H"] <= bounds[1]
            ):
                notes.append(
                    "秩效应估计为负或落在重抽区间外，须复核边界与重抽偏差，不能当作方差解释比例。"
                )
    return notes


def simulation_risk(rows, spec):
    if not any("mc_interval99" in e for e in rows.values()):
        return []
    decision = dict(alpha=spec.get("alpha", 0.05), reject_if=decision_rule(spec))

    def envelope(j):
        values = [
            row["mc_interval99"][j] if "mc_interval99" in row else row for row in rows.values()
        ]
        return corrected(values, spec.get("adjust", "holm"))

    return [
        name
        for name, lo, hi in zip(rows, envelope(0), envelope(1))
        if rejected(lo, decision) != rejected(hi, decision)
    ]


def mw_counts(n, m, u):
    """Two-sided tail for untied U. Coefficients of the Gaussian binomial count rank allocations."""
    k, large = sorted((n, m))
    tail = min(u, n * m - u)
    total = math.comb(n + m, k)
    if 2 * tail >= n * m - 1:
        return [total, total]
    if tail > 1_000_000:
        raise ValueError("Exact U support too large for this implementation")
    counts = [1] + [0] * tail
    # Multiply by (1-z**(large+j))/(1-z**j), truncating after the observed tail.
    for j in range(1, k + 1):
        for i in range(j, tail + 1):
            counts[i] += counts[i - j]
        for i in range(tail, large + j - 1, -1):
            counts[i] -= counts[i - large - j]
    return [2 * sum(counts), total]
