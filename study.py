"""Run several analysis plans with shared settings; record failures before continuing."""

import contextlib
import os
import re
import shutil
import sys
import tempfile
import traceback
from pathlib import Path

from check import parse, require, same, verify
from evidence import save, sha
from family import build
from run import run


def study(casefile, planfile, out):
    casefile, planfile, out = map(lambda x: Path(x).resolve(), [casefile, planfile, out])
    case, spec = parse(casefile), parse(planfile)
    case_id = case["case_id"]
    jobs = spec["analyses"]
    require(isinstance(jobs, dict) and jobs, "analyses must be a nonempty object")
    require(set(spec) <= {"common", "analyses", "family", "answers"}, "Unknown study key")
    for name in jobs:
        require(
            re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,62}", name)
            and name.casefold() not in ("code", "inputs", "plans"),
            "Use unique short directory names",
        )
    require(len({k.casefold() for k in jobs}) == len(jobs), "Case-insensitive name collision")
    out.mkdir(parents=True, exist_ok=False)
    os.environ.setdefault("MPLCONFIGDIR", str(out.parent / ".mplcache"))
    tracker = dict(
        case_id=case_id,
        status="partial",
        case_sha256=sha(casefile),
        study_sha256=sha(planfile),
        runs={},
    )
    save(out / "index.json", tracker)
    shutil.copyfile(casefile, out / "case.json")
    shutil.copyfile(planfile, out / "study.json")
    tools = out / "code"
    tools.mkdir()
    for module in (
        "run",
        "evidence",
        "check",
        "assemble",
        "answers",
        "estimates",
        "probabilities",
        "sensitivity",
        "assurance",
        "figures",
        "figuredata",
        "recheck",
        "family",
        "study",
        "partial",
        "report",
        "adjusted",
    ):
        shutil.copyfile(Path(__file__).with_name(module + ".py"), tools / (module + ".py"))
    replay = {"analyses": {}}
    if "answers" in spec:
        replay["answers"] = spec["answers"]
    with (
        tempfile.TemporaryDirectory(dir=out) as scratch,
        (out / "execution.log").open("w", encoding="utf8") as log,
    ):
        for name, job in jobs.items():
            target = out / name
            entry = tracker["runs"][name] = {"status": "failed"}
            try:
                p = {**spec.get("common", {}), **job}
                require(
                    same(p.get("case_id", case_id), case_id), "Plan conflicts with original case_id"
                )
                p["case_id"] = case_id
                if "family" in spec:
                    p["family_member"] = any(
                        isinstance(ref, str)
                        and (out / ref.partition("#")[0]).resolve() == target.resolve()
                        for ref in spec["family"].get("members", {}).values()
                    )
                    if p["family_member"]:
                        for k in ("alpha", "reject_if"):
                            if k in spec["family"]:
                                p.setdefault(k, spec["family"][k])
                p["source"] = str((planfile.parent / p["source"]).resolve())
                if p.get("compare"):
                    p["compare"] = {
                        **p["compare"],
                        "path": str((planfile.parent / p["compare"]["path"]).resolve()),
                    }
                f = Path(scratch) / (name + ".json")
                save(f, p)
                with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
                    print("RUN", name)
                    r = run(f, target)
                    if r["status"] in ("review", "computed"):
                        verify(target)
                entry.update(
                    status=r["status"],
                    issues=r["issues"],
                    warnings=r["warnings"],
                    stats=name + "/stats.json",
                    manifest=sha(target / "sha256.json"),
                )
                if (target / "plan.json").exists():
                    local = parse(target / "plan.json")
                    local["source"] = name + "/" + local["source"]
                    if (
                        local.get("compare")
                        and (target / local["compare"]["path"]).is_file()
                        and not Path(local["compare"]["path"]).is_absolute()
                    ):
                        local["compare"]["path"] = name + "/" + local["compare"]["path"]
                    replay["analyses"][name] = local
            except Exception as e:
                entry.update(status="failed", error=str(e))
                traceback.print_exc(file=log)
            print(name, entry["status"])
            log.flush()
            save(out / "index.json", tracker)
        if "family" in spec:
            try:
                require(same(spec["family"].get("case_id", case_id), case_id), "Wrong family case")
                family = {**spec["family"], "case_id": case_id}
                for k in ("alpha", "reject_if"):
                    if k in spec.get("common", {}):
                        family.setdefault(k, spec["common"][k])
                replay["family"] = family
                save(out / "family.plan.json", family)
                with contextlib.redirect_stdout(log):
                    build(out / "family.plan.json", out / "family.json")
                tracker["family"] = {
                    "status": parse(out / "family.json")["status"],
                    "file": "family.json",
                    "report": "family.md",
                    "table": "family.csv",
                    "sha256": sha(out / "family.json"),
                    "report_sha256": sha(out / "family.md"),
                    "table_sha256": sha(out / "family.csv"),
                }
            except Exception as e:
                tracker["family_error"] = str(e)
                traceback.print_exc(file=log)
    states = {d["status"] for d in tracker["runs"].values()}
    if "family" in tracker:
        states.add(tracker["family"]["status"])
    if not states - {"computed", "review"} and "family_error" not in tracker:
        tracker["status"] = "review" if "review" in states else "computed"
    if set(replay["analyses"]) == set(jobs):
        save(out / "replay.json", replay)
    save(out / "index.json", tracker)
    return tracker


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit("study.py CASE.json STUDY.json NEW_OUTPUT")
    sys.exit(2 if study(*sys.argv[1:])["status"] == "partial" else 0)
