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
