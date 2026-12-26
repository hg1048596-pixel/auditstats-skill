"""Offline synthetic stress test. Create into a new directory. No benchmark inputs."""

from pathlib import Path
from copy import deepcopy
import csv
import sqlite3
import sys
from math import isclose, sqrt
from scipy.stats import t
from check import parse, require
from deliver import create, publish, replay
from evidence import save


def demo(dst):
    home = Path(__file__).resolve().parent
    dst = Path(dst).resolve()
    dst.mkdir(parents=True, exist_ok=False)
    # Same caliper readings as the manual, adding two illustrative variables.
    with (home / "example/measure.csv").open(encoding="utf8") as f:
        rows = [
            [*r, (int(r[0][1:]) if r[0] != "b07" else "NA"), 1] for r in list(csv.reader(f))[1:]
        ]
    with (dst / "data.csv").open("w", newline="", encoding="utf8") as f:
        writer = csv.writer(f)
        writer.writerow(["specimen", "arm", "length", "width", "constant"])
        writer.writerows(rows)
    with sqlite3.connect(dst / "mirror.db") as db:
        db.execute(
            "CREATE TABLE caliper(specimen TEXT, arm TEXT, length TEXT, width TEXT, constant TEXT)"
        )
        db.executemany("INSERT INTO caliper VALUES(?,?,?,?,?)", rows[::-1])
    base = parse(home / "example/plan.json")
    del base["case_id"], base["y"]
    base["source"] = "data.csv"
    base["B"] = 500
    study = dict(
        common=base,
        analyses={
            "primary": dict(y="length", compare=dict(path="mirror.db", table="caliper")),
            "second": dict(y="width"),
        },
    )
    study["family"] = dict(
        adjust="holm",
        basis="Two prespecified indicators.",
        members={"length": "primary#/contrasts/0", "width": "second#/contrasts/0"},
    )
    case = dict(
        case_id="caliper-illustration",
        question="For length, return only the Holm-adjusted p value over both endpoints and its decision at alpha=0.05.",
        output_contract={"p_adjusted": "number", "reject": "boolean"},
    )
    role = dict(
        run="primary",
        method="welch",
        y="length",
        unit="mm",
        contrast=["B", "A"],
        population=dict(group="arm", levels=["B", "A"], where={}, accept={}),
        scope="family",
        m=2,
        adjust="holm",
        alpha=0.05,
        basis=case["question"],
        fields={"/p_adjusted": "p", "/reject": "reject"},
    )
    study["answers"] = [role]
    results = {}

    def execute(label, question, plan, expect=None):
        c, s = dst / (label + "-case.json"), dst / (label + "-study.json")
        save(c, question)
        save(s, plan)
        work = dst / (label + "-work")
        try:
            create(c, s, None, work)
        except ValueError as exc:
            require(expect and expect in str(exc) and not (work / "result.json").exists(), str(exc))
            results[label] = {"stopped": str(exc)}
            return
        require(expect is None, "Unexpected acceptance: " + label)
        tag = publish(work, dst / label)
        results[label] = dict(status=tag["status"], answer=parse(dst / label / "result.json"))
        return results[label]["answer"]

    answer = execute("valid", case, study)
    # Six independent observations per arm, sample variance 3.5 each.
    raw = float(2 * t.sf(3 / sqrt(7 / 6), 10))
    require(
        isclose(answer["p_adjusted"], 2 * raw)
        and answer["reject"] is True
        and 2 * raw < 0.05 < 3 * raw,
        "Incorrect family inference",
    )
    results["analytic_control"] = dict(raw=raw, planned=2 * raw, if_counted_twice=3 * raw)
    wrong = deepcopy(study)
    wrong["answers"][0]["fields"]["/p_adjusted"] = "p_raw"
    execute("wrong_field", case, wrong, "Wrong probability")
    wrong = deepcopy(study)
    wrong["analyses"]["alias"] = dict(y="length", source="mirror.db", table="caliper")
    wrong["family"]["members"]["duplicate"] = "alias#/contrasts/0"
    wrong["answers"][0]["m"] = 3
    execute("duplicate", case, wrong, "Repeated hypothesis")
    independent = deepcopy(study)
    del independent["family"]
    independent["analyses"]["second"]["y"] = "constant"
    case["question"] = (
        "Independent endpoints. Report length B minus A. Use null if the secondary p cannot be estimated."
    )
    case["output_contract"] = {"difference": "number", "secondary_p": {"type": ["number", "null"]}}
    common = dict(role, scope="raw", basis=case["question"])
    del common["adjust"], common["m"]
    independent["answers"] = [
        dict(common, fields={"/difference": "estimate"}),
        dict(common, run="second", y="constant", fields={"/secondary_p": "p"}),
    ]
    answer = execute("independent", case, independent)
    require(
        results["independent"]["status"] == "partial"
        and answer["secondary_p"] is None
        and answer["difference"] == 3,
        "Lost or fabricated result",
    )
    require(replay(dst / "independent", dst / "repeat"), "Replay differs")
    save(dst / "controls.json", results)
    print("PASS. Inspect controls.json and the underlying evidence in", dst)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("verify_example.py NEW_DIRECTORY")
    demo(sys.argv[1])
