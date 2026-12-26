"""One-command study, template binding, integrity check and offline replay."""

import argparse
import importlib
import json
import math
import os
import platform
import shutil
import sys
from pathlib import Path

from check import contract, parse, require, same, verify
from evidence import save, sha

MANIFEST = "delivery.json"
READ_FIRST = "READ_FIRST.txt"


def reading_note(root, assessment, status):
    """Keep questions and caveats next to numeric-only contracts, without adding result keys."""
    from assurance import pointer

    def quoted(value):
        return json.dumps(value, ensure_ascii=False, allow_nan=False)

    case, answers = parse(root / "case.json"), parse(root / "result.json")
    first = (
        "待复核 · 确认下列问题前请勿采用结论"
        if status == "review"
        else "核对完成 · 请确认题意与研究设计"
    )
    if status == "partial":
        first = "部分交付 · 独立结果已保留。空值无法估计，不代表零或不显著。详见 partial.json"
    lines = [first, "案例 " + quoted(case["case_id"]), ""]
    for k in ("question", "instructions"):
        if case.get(k):
            lines.append("原题摘录  " + quoted(case[k]))
    lines += ["完整要求见 case.json 和原任务附件。以下对照基于预先声明，原题含义需要人工确认。", ""]
    lines += ["需检查  " + item for item in assessment["warnings"]]
    lines += ["未核实  " + quoted(item) for item in assessment["unverified"]]
    for name in parse(root / "index.json")["runs"]:
        r = parse(root / name / "stats.json")
        f = r["flow"]
        if r["status"] == "partial":
            lines += ["", f"【{name}】 无法估计，见 {name}/error.log", *r["issues"]]
            continue
        lines += [
            "",
            f"【{name}】 {r['method']}    见 {name}/report.md",
            f"原始 {f['raw']} 条，范围内 {f['in_scope']} 条，最终纳入 {f['included']} 条。",
        ]
        if "differences" in r:
            lines.append(f"以 {r['differences']['n']} 个完整配对为分析单位。")
        if r.get("flow_by_label"):
            lines.append(
                "分组（纳入数 / 原始数）  "
                + "，".join(
                    f"{quoted(label)}  {c['included']}/{c['raw']}"
                    for label, c in r["flow_by_label"].items()
                )
            )
        if f["excluded"]:
            lines.append("剔除或不在范围内的首要原因  " + quoted(f["first_reason"]))
        lines += ["需检查  " + str(item) for item in r["issues"] + r.get("warnings", [])]
    if (root / "family.json").is_file():
        family = parse(root / "family.json")
        lines += [
            "",
            f"跨指标校正  {family['adjust']}，m={family['m']}，请按 family.md 核对判决和备选结果。",
        ]
    if assessment["fields"]:
        lines += ["", "答卷字段与证据"]
    last = None
    for path, field in assessment["fields"].items():
        if last != field["answer"]:
            last = field["answer"]
            lines += [
                "",
                "题意依据  " + quoted(field["basis"]),
                "实际口径  " + quoted(field["population"]),
                "预先声明并核对的范围条件  " + quoted(field["population_checks"]),
            ]
        lines.append(
            f"{quoted(path)} = {quoted(pointer(answers, path))}    {field['role']} · {field['scope']}    {field['source']}"
        )
    lines += ["", "逐项来源见 result.sources.json。未经核实的文字和字段不能视作已验证。"]
    return "\n".join(lines) + "\n"


def environment():
    failures = {}
    record = {"python": platform.python_version()}
    for name in ("numpy", "scipy", "matplotlib"):
        try:
            record[name] = importlib.import_module(name).__version__
        except Exception as exc:
            failures[name] = str(exc)
    if sys.version_info < (3, 10):
        failures["python"] = "Use Python 3.10+ for the study runner."
    if failures:
        print("Interpreter:", sys.executable, file=sys.stderr)
        print(json.dumps(failures, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(
            "Check another installed Python or prepare requirements.txt before this run."
        )
    return record


def manifest(root):
    record = {}
    for file in sorted(root.rglob("*")):
        require(not file.is_symlink(), "Unexpected symlink " + file.name)
        if (
            file.is_file()
            and file != root / MANIFEST
            and "__pycache__" not in file.relative_to(root).parts
        ):
            record[file.relative_to(root).as_posix()] = sha(file)
    return record


def check(root):
    root = Path(root).resolve()
    tag = parse(root / MANIFEST)
    files = manifest(root)
    drift = sorted(
        k for k in files.keys() | tag["files"].keys() if files.get(k) != tag["files"].get(k)
    )
    require(not drift, "Delivery changed: " + str(drift[:8]))
    index = parse(root / "index.json")
    require(index["status"] in ("computed", "review", "partial"), "Study incomplete")
    require(same(index["case_id"], tag["case_id"]), "Wrong delivery")
    require(index["case_sha256"] == files["case.json"], "Case changed")
    require(index["study_sha256"] == files["study.json"], "Plan changed")
    plan = parse(root / "replay.json")
    require(plan["analyses"].keys() == index["runs"].keys(), "Missing replay jobs")
    for name, job in plan["analyses"].items():
        folder = (root / name).resolve()
        require(folder.parent == root and folder.name == name, "Invalid run directory")
        require(files[name + "/sha256.json"] == index["runs"][name]["manifest"], "Run changed")
        if index["runs"][name]["status"] != "partial":
            verify(folder)
        for rel in [job["source"]] + ([job["compare"]["path"]] if job.get("compare") else []):
            require(
                not Path(rel).is_absolute()
                and rel in files
                and (root / rel).resolve().parent == folder,
                "Replay lacks its own local snapshot: " + rel,
            )
    from answers import family_check

    spec = parse(root / "study.json")
    if "family" in spec and not spec.get("answers"):
        family_check(root, spec, index)
    assessment = contract(root / "case.json", root / "result.json")
    expected = index["status"]
    if expected == "partial":
        from partial import limits

        require(
            same(
                parse(root / "partial.json"),
                limits(root, index, parse(root / "result.json"), assessment),
            ),
            "Partial status or evidence changed",
        )
    elif (
        assessment["status"] == "review"
        or tag["view"]
        and parse(root / "overview.json")["status"] == "review"
    ):
        expected = "review"
    require(
        tag["status"] == expected and tag.get("role_audit") == assessment["status"],
        "Delivery status conflicts with review",
    )
    require(
        parse(root / "result.sources.json")["template_sha256"] == files["template.json"],
        "Inconsistent template",
    )
    note = reading_note(root, assessment, expected)
    require(
        (root / READ_FIRST).read_text(encoding="utf-8") == note,
        "Reading note differs from checked evidence",
    )
    print(READ_FIRST, "|", note.splitlines()[0])
    print("Verified", len(files), "files |", tag["status"], "|", root)
    return tag


def create(casefile, studyfile, template, dest, view=None, prepare=None):
    """prepare(root) is optional case code supplied directly by a reviewed Python caller."""
    from assemble import assemble

    root = Path(dest).resolve()
    require(not root.exists(), "Choose a new output directory")
    os.environ.setdefault("MPLCONFIGDIR", str(root.parent / ".mplcache"))
    env = environment()
    from study import study

    if template is not None:
        parse(template)
    else:
        require(
            parse(studyfile).get("answers"), "solve requires prespecified answers in study.json"
        )
    if view:
        parse(view)
    idx = study(casefile, studyfile, root)
    incomplete = idx["status"] == "partial"
    if incomplete:
        problems = [
            f"{k}: {v.get('error') or v.get('issues') or v.get('status')}"
            for k, v in idx["runs"].items()
            if v["status"] not in ("computed", "review")
        ]
        if idx.get("family_error"):
            problems.append("family: " + idx["family_error"])
        from partial import eligible

        save(
            root / "partial.json",
            dict(
                case_id=idx["case_id"],
                status="partial",
                problems=problems,
                retained=[
                    n for n, r in idx["runs"].items() if r["status"] in ("computed", "review")
                ],
            ),
        )
        try:
            eligible(root, idx)
        except ValueError as exc:
            raise ValueError(
                "Study incomplete. Inspect index.json and execution.log. " + " | ".join(problems)
            ) from exc
        if view:
            print("Skipped optional overview of incomplete analyses. Inspect partial.json")
            view = None
    for script in ("deliver.py", "overview.py", "requirements.txt"):
        shutil.copyfile(Path(__file__).with_name(script), root / "code" / script)
    if template is None:
        save(root / "template.json", {})
    else:
        shutil.copyfile(template, root / "template.json")
    if view:
        from overview import render

        shutil.copyfile(view, root / "view.json")
        render(root, parse(root / "view.json"))
    if prepare:
        prepare(root)
    if incomplete:
        from partial import limits

        candidate = root / "partial-answer.json"
        assessment = assemble(root / "case.json", root / "template.json", candidate)
        # Never promote a provisional file until nullability and retained evidence are checked.
        os.replace(root / "partial-answer.sources.json", root / "result.sources.json")
        save(root / "partial.json", limits(root, idx, parse(candidate), assessment))
        os.replace(candidate, root / "result.json")
    else:
        assessment = assemble(root / "case.json", root / "template.json", root / "result.json")
    status = idx["status"]
    if assessment["status"] == "review":
        status = "review"
    if view and parse(root / "overview.json")["status"] == "review":
        status = "review"
    if incomplete:
        status = "partial"
    (root / READ_FIRST).write_text(reading_note(root, assessment, status), encoding="utf-8")
    tag = dict(
        case_id=idx["case_id"],
        status=status,
        role_audit=assessment["status"],
        environment=env,
        custom=prepare is not None,
        view=bool(view),
        files=manifest(root),
    )
    save(root / MANIFEST, tag)
    check(root)
    print("Delivery manifest SHA-256", sha(root / MANIFEST))
    return root


def equal(a, b):
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(equal(x, y) for x, y in zip(a, b))
    if type(a) is float and type(b) is float:
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12)
    return same(a, b)


def result_view(root):
    """Compare intact family members by checked identity, preserving every delivered byte."""
    result = parse(root / "result.json")
    if not (root / "family.json").is_file():
        return result, []
    family = parse(root / "family.json")
    validated = {}
    used = []
    for name, row in family["results"].items():
        folder = (root / row["source"].partition("#")[0]).resolve()
        require(
            folder.parent == root and sha(folder / "stats.json") == row["sha256"],
            "Invalid per-run digest in family",
        )
        validated[row["source"]] = (name, row)

    def clean(value):
        if isinstance(value, list):
            return [clean(x) for x in value]
        if not isinstance(value, dict):
            return value
        ref = value.get("source")
        if isinstance(ref, str) and ref in validated:
            name, row = validated[ref]
            if same(value, row):
                used.append(name)
                return {k: v for k, v in value.items() if k != "sha256"}
        return {k: clean(v) for k, v in value.items()}

    return clean(result), sorted(used)


def compare(src, new):
    """Source paths, file digests and platform metadata may differ even on a valid replay."""
    left, right = parse(src / "index.json"), parse(new / "index.json")
    for field in ("role_audit", "status"):
        require(
            parse(src / MANIFEST)[field] == parse(new / MANIFEST)[field], "Review status changed"
        )
    require(
        same(left["case_id"], right["case_id"]) and left["runs"].keys() == right["runs"].keys(),
        "Replay changes case identity or run scope",
    )
    require(left["status"] == right["status"], "Analysis status changed")
    for name in left["runs"]:
        old, fresh = src / name, new / name
        for f in ["ledger.csv", "clean.csv", "pairs.csv"]:
            require((old / f).is_file() == (fresh / f).is_file(), "Missing table: " + f)
            if (old / f).is_file():
                require(sha(old / f) == sha(fresh / f), "Table drift: " + name + "/" + f)

        def stats(folder):
            values = parse(folder / "stats.json")
            values.pop("environment", None)
            values["source"].pop("original", None)
            return values

        require(equal(stats(old), stats(fresh)), "Statistics changed in " + name)

        def alternatives(folder):
            return (
                parse(folder / "sensitivity.json")
                if (folder / "sensitivity.json").is_file()
                else None
            )

        require(
            equal(alternatives(old), alternatives(fresh)), "Sensitivity results changed in " + name
        )

    def family(root):
        if (root / "family.json").is_file():
            f = parse(root / "family.json")
            for member in f["results"].values():
                del member["sha256"]
            return f

    require(equal(family(src), family(new)), "Family changed")
    print("Replay agrees on checked tables, statistics and family decisions.")
    if not equal(parse(src / "result.json"), parse(new / "result.json")):
        a, before = result_view(src)
        b, after = result_view(new)
        if before and before == after and equal(a, b):
            print(
                "Checked family digests differ across source locations. All other result fields agree",
                "within tolerance. Untouched original and replay provenance retained for",
                before,
            )
        else:
            print(
                "Result differs. Inspect provenance, text and bound fields before use.",
                file=sys.stderr,
            )
            return False
    else:
        print("Result fields agree within tolerance.")
    return True


def replay(src, dest, prepare=None):
    src, dest = Path(src).resolve(), Path(dest).resolve()
    require(src not in dest.parents and src != dest, "Replay into a separate, new directory")
    tag = check(src)
    require(tag["custom"] == (prepare is not None), "Use the case-specific replay entry point")
    for path in (src / "code").glob("*.py"):
        require(
            sha(path) == sha(Path(__file__).with_name(path.name)), "Use matching code: " + path.name
        )
    create(
        src / "case.json",
        src / "replay.json",
        src / "template.json",
        dest,
        src / "view.json" if tag["view"] else None,
        prepare,
    )
    return compare(src, dest)


def publish(folder, destination):
    """Copy only verified artifacts, completing the handoff with result.json. Never overwrite."""
    src, target = Path(folder).resolve(), Path(destination)
    require(not target.is_symlink(), "Do not publish to a symlink")
    target = target.resolve()
    require(
        src != target and src not in target.parents and target not in src.parents,
        "Use disjoint work and final directories",
    )
    tag = check(src)
    target.mkdir(exist_ok=True, parents=True)
    require(
        not any(target.iterdir()), "Keep existing outputs. Publish into a new or empty directory."
    )
    paths = sorted(set(tag["files"]) - {"result.json"}) + [MANIFEST, "result.json"]
    import tempfile

    for path in paths:
        out = target / path
        out.parent.mkdir(exist_ok=True, parents=True)
        if path == "result.json":
            with tempfile.TemporaryDirectory(dir=target) as scratch:
                temp = Path(scratch) / "candidate"
                shutil.copyfile(src / path, temp)
                require(tag["files"][path] == sha(temp), "Unverified result")
                require(not out.exists() and not out.is_symlink(), "Destination changed")
                os.replace(temp, out)
        else:
            with (src / path).open("rb") as original, out.open("xb") as copy:
                shutil.copyfileobj(original, copy)
        require(sha(src / path) == sha(out), "Copy failed for " + path)
    require(same(tag, check(target)), "Final delivery differs from working copy")
    print("Final result", target / "result.json", "|", tag["status"])
    return tag


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(required=True, dest="mode")
    modes.add_parser("env")
    transfer = modes.add_parser(
        "publish", help="Verify, copy into a new or empty final folder, then recheck."
    )
    transfer.add_argument("folder")
    transfer.add_argument("destination")
    audit = modes.add_parser("check")
    audit.add_argument("folder")
    audit.add_argument("--strict", action="store_true", help="Exit 4 if review is required.")
    repeat = modes.add_parser("replay")
    repeat.add_argument("folder")
    repeat.add_argument("new_folder")
    build = modes.add_parser("run")
    solve = modes.add_parser(
        "solve", help="Derive result fields directly from prespecified answer roles."
    )
    for key in ("case", "study", "new_folder"):
        solve.add_argument(key)
    solve.add_argument("--view")
    for key in ("case", "study", "template", "new_folder"):
        build.add_argument(key)
    build.add_argument(
        "--view", help="Optional common-axis mean contrasts. Use {} in the JSON for defaults."
    )
    for sub in (build, solve):
        sub.add_argument(
            "--publish",
            metavar="FINAL",
            help="Verify and transfer the result and evidence to an empty final directory.",
        )
    args = parser.parse_args()
    if args.mode == "env":
        print(sys.executable, environment())
    elif args.mode in ("solve", "run", "publish"):
        if args.mode == "publish":
            tag = publish(args.folder, args.destination)
        else:
            root = create(
                args.case, args.study, getattr(args, "template", None), args.new_folder, args.view
            )
            tag = publish(root, args.publish) if args.publish else parse(root / MANIFEST)
        if tag["status"] == "partial":
            print(
                "Partial result available. Inspect partial.json and READ_FIRST.txt.",
                file=sys.stderr,
            )
            raise SystemExit(2)
    elif args.mode == "check":
        tag = check(args.folder)
        if args.strict and tag["status"] != "computed":
            raise SystemExit(4)
    elif not replay(args.folder, args.new_folder):
        raise SystemExit(3)


if __name__ == "__main__":
    main()
