"""Bind a case-specific JSON template to actual evidence. No expressions or shell."""

import os
import sys
import tempfile
from pathlib import Path

from check import contract, parse, require, same, verify, verify_model
from evidence import save, sha


def assemble(case_file, template_file, dest):
    dest = Path(dest).resolve()
    root = dest.parent
    case = parse(case_file)
    template = parse(template_file)
    refs = []
    cache = {}
    reviewed = {}
    models = {}
    primary = set()

    def model_guard(path):
        if path.parent not in models:
            models[path.parent] = verify_model(path.parent, root, case["case_id"])
        require(path.name in parse(path.parent / "sha256.json"), "Untracked model evidence")

    def guard(path):
        primary.add(path.parent)
        if path.parent not in reviewed:
            verify(path.parent)
            manifest = parse(path.parent / "sha256.json")
            owner = parse(path.parent / "stats.json")
            require(same(owner.get("case_id"), case["case_id"]), "Wrong case in " + path.name)
            require(
                owner.get("status") in ("computed", "review"),
                "Use explicit partial handling for " + path.name,
            )
            reviewed[path.parent] = manifest
        require(path.name in reviewed[path.parent], "Untracked evidence " + path.name)

    def bind(obj, at):
        if isinstance(obj, list):
            return [bind(v, at + "/" + str(i)) for i, v in enumerate(obj)]
        if not isinstance(obj, dict):
            return obj
        if set(obj) == {"$file"}:
            name = obj["$file"]
            path = (root / name).resolve()
            require(
                not Path(name).is_absolute()
                and root in path.parents
                and path != dest
                and path.is_file()
                and path.stat().st_size > 0,
                "Expected nonempty evidence file inside output: " + name,
            )
            if (path.parent / "stats.json").is_file():
                guard(path)
            elif (path.parent / "adjusted.json").is_file() and path.name != "sha256.json":
                model_guard(path)
            refs.append(dict(target=at, source=name, sha256=sha(path)))
            return name
        if set(obj) == {"$text"}:
            parts = obj["$text"]
            require(
                isinstance(parts, list) and parts, "Supply nonempty list of literals and references"
            )
            text = []
            fragments = []
            prefix = ""
            for part in parts:
                if isinstance(part, str):
                    text.append(part)
                    prefix += part
                else:
                    require(
                        isinstance(part, dict)
                        and "$from" in part
                        and set(part) <= {"$from", "digits"},
                        "Expected text or number pointer",
                    )
                    value = bind({"$from": part["$from"]}, at)
                    precision = part.get("digits", 6)
                    require(type(precision) is int and 1 <= precision <= 15, "digits must be 1..15")
                    require(
                        isinstance(value, str) or type(value) in (float, int),
                        "Expected scalar text or number",
                    )
                    refs[-1]["text"] = dict(
                        index=len(fragments), digits=precision, prefix=prefix, suffix=""
                    )
                    fragments.append(refs[-1]["text"])
                    prefix = ""
                    text.append(
                        format(value, "." + str(precision) + "g")
                        if isinstance(value, float)
                        else str(value)
                    )
            if fragments:
                fragments[-1]["suffix"] = prefix
            return "".join(text)
        if set(obj) == {"$from"}:
            ref = obj["$from"]
            name, sep, ptr = ref.partition("#")
            require(sep and (not ptr or ptr.startswith("/")), "Use file.json#/key/index")
            path = (root / name).resolve()
            require(
                root in path.parents and path != dest and not Path(name).is_absolute(),
                "Expected relative evidence path in output",
            )
            if path not in cache:
                if path.name in (
                    "stats.json",
                    "profile.json",
                    "sensitivity.json",
                    "plan.json",
                    "findings.json",
                ):
                    guard(path)
                cache[path] = (parse(path), sha(path))
                if path.name == "adjusted.json":
                    model_guard(path)
                if isinstance(cache[path][0], dict) and "case_id" in cache[path][0]:
                    require(
                        same(cache[path][0]["case_id"], case["case_id"]), "Wrong case in " + name
                    )
                if path.name == "family.json":
                    from family import evaluate

                    actual = cache[path][0]
                    require(same(actual["case_id"], case["case_id"]), "Wrong family case")
                    require(
                        same(
                            {**evaluate(path.parent, actual["spec"]), "spec": actual["spec"]},
                            actual,
                        ),
                        "Family changed; rebuild",
                    )
                    for member in actual["spec"]["members"].values():
                        primary.add((path.parent / member.partition("#")[0]).resolve())
            value, digest = cache[path]
            for token in ptr.split("/")[1:]:
                token = token.replace("~1", "/").replace("~0", "~")
                if isinstance(value, list):
                    require(token.isdecimal(), "List index must be non-negative")
                    value = value[int(token)]
                elif isinstance(value, dict):
                    value = value[token]
                else:
                    raise ValueError("Pointer beyond leaf " + ref)
            refs.append(dict(target=at, source=ref, sha256=digest))
            return value
        return {
            k: bind(v, at + "/" + k.replace("~", "~0").replace("/", "~1")) for k, v in obj.items()
        }

    result = bind(template, "")
    dependencies = []
    for folder, parent in models.items():
        require(
            not primary or parent in primary,
            "Model came from an unreferenced analysis. Confirm the chosen version and explicitly "
            "link each distinct parent stats.json when combining analysis sets.",
        )
        dependencies.append(
            dict(
                path=folder.relative_to(root).as_posix(),
                parent=parent.relative_to(root).as_posix(),
                manifest=sha(folder / "sha256.json"),
            )
        )
    require(isinstance(result, dict), "Expected top-level object")
    result.setdefault("case_id", case["case_id"])
    from answers import audit

    assessment = audit(root, case_file, result, refs, fill=True)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        f = Path(tmp) / "candidate.json"
        save(f, result)
        contract(case_file, f, _shape_only=True)
        save(
            root / (dest.stem + ".sources.json"),
            dict(
                case_sha256=sha(case_file),
                template_sha256=sha(template_file),
                result_sha256=sha(f),
                bindings=refs,
                assessment=assessment,
                models=dependencies,
            ),
        )
        os.replace(f, dest)
    print("Wrote", dest, "| verified roles:", len(assessment["fields"]), "|", assessment["status"])
    if assessment["unverified"]:
        print("Requires review:", assessment["unverified"])
    return assessment


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit("assemble.py CASE.json TEMPLATE.json RESULT.json")
    assemble(*sys.argv[1:])
