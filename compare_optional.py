"""Reproducible engineering comparison. Never load these data as a case answer."""

import sqlite3
import sys
from pathlib import Path

from check import close, require, verify
from evidence import save, sha, writecsv
from run import run
from scipy.stats import linregress
from sklearn.datasets import load_diabetes


def compare(out):
    out.mkdir(parents=True, exist_ok=False)
    ds = load_diabetes()
    base = [(f"{i:04}", float(a[0]), float(b)) for i, (a, b) in enumerate(zip(ds.data, ds.target))]
    # Controlled export perturbations, independent of the measured values.
    rows = [(code, x, "-999" if i % 17 == 0 else y) for i, (code, x, y) in enumerate(base)]
    rows += rows[::13]
    header = ["record_id", "x", "response"]
    writecsv(out / "export.csv", header, rows)
    mirror = list(reversed(rows))
    mirror[1] = mirror[0]
    with sqlite3.connect(out / "mirror.db") as db:
        db.execute("create table readings(record_id text,x real,response real)")
        db.executemany("insert into readings values (?,?,?)", mirror)
    base_plan = {
        "case_id": "engineering-control",
        "method": "ols",
        "source": "export.csv",
        "duplicates": "collapse",
        "key": ["record_id"],
        "x": "x",
        "x_unit": "scaled",
        "y": "response",
        "unit": "source scale",
        "missing_by_field": {"response": ["-999"]},
        "basis": "Predeclared loss and replay indices; signed table takes priority",
        "compare": {"path": "mirror.db", "table": "readings", "numeric": ["x", "response"]},
    }
    save(out / "plan.json", base_plan)
    # A narrow control: exact-row deduplication + ordinary numeric parsing + row-count comparison.
    # It is explicitly missing the sentinel rule and the content check.
    basic = list(dict.fromkeys(rows))
    gold = [row for i, row in enumerate(base) if i % 17 != 0]

    def calculate(records):
        fit = linregress([float(v[1]) for v in records], [float(v[2]) for v in records])
        return dict(
            n=len(records),
            slope=float(fit.slope),
            intercept=float(fit.intercept),
            p=float(fit.pvalue),
        )

    naive = calculate(basic)
    naive.update(mirror_match=len(mirror) == len(rows))
    save(out / "control.json", naive)
    reference = calculate(gold)
    reference.update(mirror_match=False)
    save(out / "reference.json", reference)
    tested = run(out / "plan.json", out / "checked")
    verify(out / "checked")
    result = {k: tested["association"][k] for k in ("slope", "intercept", "p")}
    result.update(
        n=tested["overall"]["n"], mirror_match=tested["comparison"]["equal_on_projection"]
    )
    require(
        result["n"] == reference["n"] and not result["mirror_match"], "Selection or mirror mismatch"
    )
    for k in ("slope", "intercept", "p"):
        close(result[k], reference[k])
    summary = dict(
        source="scikit-learn load_diabetes; original row order; first input vs target, no domain inference",
        csv_sha256=sha(out / "export.csv"),
        rows=len(rows),
        control=naive,
        checked=result,
        reference=reference,
    )
    save(out / "comparison.json", summary)
    print(summary)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("compare_optional.py NEW_DIRECTORY")
    compare(Path(sys.argv[1]))
