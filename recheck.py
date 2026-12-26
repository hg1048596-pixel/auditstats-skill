"""Replay from input using this trusted installation. Never import scripts from the run being examined."""

import argparse
import json
import math
import tempfile
from pathlib import Path

from check import parse, require, same, verify
from evidence import sha


def equivalent(x, y):
    if isinstance(x, dict) and isinstance(y, dict):
        return x.keys() == y.keys() and all(equivalent(x[k], y[k]) for k in x)
    if isinstance(x, list) and isinstance(y, list):
        return len(x) == len(y) and all(equivalent(a, b) for a, b in zip(x, y))
    if isinstance(x, float) and isinstance(y, float):
        return math.isclose(x, y, rel_tol=1e-10, abs_tol=1e-15)
    return same(x, y)


def compact(obj):
    obj.pop("environment", None)
    obj["source"].pop("original", None)
    return obj


def compare(old, new):
    """Keep changed pictures separate from scientific mismatches across renderers."""
    findings = []
    for name in ("ledger.csv", "clean.csv", "pairs.csv", "audit.csv", "summary.csv", "audit.sql"):
        a, b = old / name, new / name
        if a.exists() != b.exists() or (a.exists() and sha(a) != sha(b)):
            findings.append(name)
    for name in (
        "stats.json",
        "figure.data.json",
        "sensitivity.json",
        "plan.json",
        "findings.json",
    ):
        if (old / name).is_file() != (new / name).is_file():
            findings.append(name)
        elif (old / name).is_file():
            x, y = parse(old / name), parse(new / name)
            if name == "stats.json":
                x, y = compact(x), compact(y)
            if not equivalent(x, y):
                findings.append(name)
    a, b = (parse(root / "figure.qa.json") for root in (old, new))
    if a["extent_checks"] != b["extent_checks"] or not a["boxes_px_bottom_left"]:
        findings.append("missing or inconsistent render checks")
    if a["svg_text"] != b["svg_text"]:
        findings.append("visible SVG text")
    pictures = []
    for name in ("figure.png", "figure.svg", "diagnostics.png", "diagnostics.svg"):
        x, y = old / name, new / name
        if x.exists() != y.exists() or (x.exists() and sha(x) != sha(y)):
            pictures.append(name)
    if findings:
        raise ValueError("Recomputed values or displayed labels differ: " + ", ".join(findings))
    return pictures


def replay(root, manifest=None, source=None, mirror=None, plan=None):
    root = Path(root).resolve()
    require(not (root / "sha256.json").is_symlink(), "Unexpected manifest link")
    initial = sha(root / "sha256.json")
    if manifest is not None:
        require(initial == manifest, "Manifest differs from external receipt")
    bound = parse(root / "sha256.json")
    p = parse(root / "plan.json")
    inputs = [p["source"]]
    if p.get("compare"):
        inputs.append(p["compare"]["path"])
    for k in inputs:
        require(
            Path(k).name == k and k in bound and not (root / k).is_symlink(),
            "Missing local snapshot. Investigate incomplete source comparison.",
        )
    if source is not None:
        require(sha(source) == bound[inputs[0]], "Primary source differs")
    if mirror is not None:
        require(len(inputs) == 2 and sha(mirror) == bound[inputs[1]], "Mirror differs")
    if plan is not None:
        require(sha(plan) == bound["plan.json"], "Archived plan differs")
    verify(root)
    with tempfile.TemporaryDirectory(prefix="recheck-") as tmp:
        import matplotlib as mpl
        from run import run

        new = Path(tmp) / "rebuilt"
        # Restrict replay to data snapshots under the chosen directory.
        with mpl.rc_context():
            result = run(root / "plan.json", new)
        require(
            result["status"] in ("computed", "review"),
            "Recomputation failed: " + str(result["issues"]),
        )
        verify(new)
        pictures = compare(root, new)
        require(
            sha(root / "sha256.json") == initial
            and all(sha(root / k) == v for k, v in bound.items()),
            "Run changed during verification",
        )
        return dict(
            manifest=initial,
            external_manifest=bool(manifest),
            primary_compared=source is not None,
            plan_compared=plan is not None,
            mirror_compared=mirror is not None,
            numerical_replay="agrees",
            graphic_byte_differences=pictures,
            review_required=bool(pictures or result["issues"] or result["warnings"]),
            limitations="The same pipeline was rerun. Check the design, source authority, figure and interpretation separately.",
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir")
    parser.add_argument(
        "--manifest", help="SHA-256 of sha256.json recorded independently at run time"
    )
    parser.add_argument("--source", type=Path, help="Original primary data")
    parser.add_argument("--mirror", type=Path, help="Original SQLite mirror")
    parser.add_argument("--plan", type=Path, help="Independently retained normalized plan.json")
    args = parser.parse_args()
    res = replay(args.run_dir, args.manifest, args.source, args.mirror, args.plan)
    print(json.dumps(res, ensure_ascii=False))
    if res["graphic_byte_differences"]:
        raise SystemExit(3)
