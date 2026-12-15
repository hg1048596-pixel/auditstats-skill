"""Local source inventory, row provenance, and SQLite reconciliation. Python 3.9+."""

import csv
import hashlib
import json
import math
import re
import shutil
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from decimal import Decimal, InvalidOperation
from pathlib import Path

DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def number(value):
    text = str(value).strip()
    if not DECIMAL.fullmatch(text):
        raise ValueError("Expected decimal number")
    v = float(text)
    if not math.isfinite(v) or (v == 0 and Decimal(text) != 0):
        raise ValueError("Out of range")
    return v


def save(file, value):
    temp = file.with_suffix(file.suffix + ".tmp")
    temp.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf8"
    )
    temp.replace(file)


def load(path):
    return Path(path).read_text(encoding="utf-8-sig")


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def writecsv(file, header, rows):
    with open(file, "w", encoding="utf8", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def dbopen(path):
    conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    conn.execute("PRAGMA query_only=ON")
    conn.execute("PRAGMA trusted_schema=OFF")
    return closing(conn)


def quote(s):
    return '"' + s.replace('"', '""') + '"'


def schema(path):
    with dbopen(path) as db:
        tables = {}
        for name, sql in db.execute(
            "SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ):
            tables[name] = dict(
                ddl=sql,
                columns=list(db.execute("PRAGMA table_info(" + quote(name) + ")")),
                rows=db.execute("SELECT COUNT(*) FROM " + quote(name)).fetchone()[0],
            )
        return tables


def read(path, table=None, delimiter=None, encoding="utf-8-sig"):
    if table:
        sql = "SELECT * FROM " + quote(table)
        with dbopen(path) as db:
            cur = db.execute(sql)
            fields = [x[0] for x in cur.description]
            rows = cur.fetchall()
    else:
        sql = None
        with open(path, encoding=encoding, newline="") as f:
            r = csv.reader(
                f, delimiter=delimiter or ("\t" if path.suffix.lower() == ".tsv" else ","), strict=True
            )
            fields = next(r, [])
            rows = list(r)
    if not fields or len(fields) != len(set(fields)) or any(not k.strip() for k in fields):
        raise ValueError("Missing, empty or duplicate column names")
    for i, row in enumerate(rows, 1):
        if len(row) != len(fields):
            raise ValueError(f"width mismatch at record {i}")
    return fields, [dict(zip(fields, r)) for r in rows], sql


def missing_rule(fields, plan):
    # Match typed numeric sentinels without altering text IDs or the raw mirror comparison.
    local = plan.get("missing_by_field", {})
    if not isinstance(local, dict) or set(local) - set(fields):
        raise ValueError("missing_by_field must use exact input field names")
    if any(
        not isinstance(codes, list) or any(not isinstance(c, str) for c in codes)
        for codes in local.values()
    ):
        raise ValueError("Each missing_by_field entry must be a list of strings")
    common = {""} | set(plan.get("missing", []))
    literals = {k: common | set(local.get(k, [])) for k in fields}
    numeric = {
        k: {Decimal(c) for c in literals[k] if DECIMAL.fullmatch(c)}
        for k in fields
        if k in (plan.get("x"), plan.get("y"))
    }

    def absent(k, v):
        if v is None:
            return True
        token = str(v).strip()
        if token in literals[k]:
            return True
        return bool(numeric.get(k) and DECIMAL.fullmatch(token) and Decimal(token) in numeric[k])

    return absent


def profile(fields, rows, missing, plan=None):
    absent = missing_rule(fields, plan or {"missing": list(missing)})
    result = {}
    for k in fields:
        vals = [str(row[k]) for row in rows if not absent(k, row[k])]
        nums = []
        for x in vals:
            try:
                nums.append(number(x))
            except ValueError:
                pass
        result[k] = dict(
            missing=len(rows) - len(vals),
            distinct=len(set(vals)),
            finite_numeric=len(nums),
            minimum=min(nums, default=None),
            maximum=max(nums, default=None),
            top=Counter(vals).most_common(5),
        )
    freq = Counter(tuple(r.values()) for r in rows)
    return dict(
        n=len(rows),
        excess_full_duplicates=len(rows) - len(freq),
        repeated_patterns=sum(n > 1 for n in freq.values()),
        records_in_repeats=sum(n for n in freq.values() if n > 1),
        columns=result,
    )


def inventory(root):
    result = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        item = result[str(path.relative_to(root))] = dict(bytes=path.stat().st_size, sha256=sha(path))
        try:
            with open(path, "rb") as f:
                magic = f.read(16)
            if magic == b"SQLite format 3\x00" or path.suffix.lower() in (".sqlite", ".sqlite3", ".db"):
                item["tables"] = schema(path)
            elif path.suffix.lower() in (".csv", ".tsv"):
                fields, rows, _ = read(path)
                item["profile"] = profile(fields, rows, {""})
            elif path.name == "case.json":
                obj = json.loads(load(path))
                item.update(
                    keys=list(obj), case_id=obj.get("case_id"), contract=obj.get("output_contract")
                )
        except Exception as e:
            item["inspection_error"] = str(e)
    return result


def snapshot(src, out, name):
    src = Path(src).resolve()
    if not src.is_file():
        raise FileNotFoundError(str(src))
    for suffix in ("-wal", "-journal"):
        side = Path(str(src) + suffix)
        if side.exists() and side.stat().st_size:
            raise ValueError("Need consistent SQLite backup before snapshot")
    dest = out / (name + src.suffix)
    shutil.copyfile(src, dest)
    if sha(src) != sha(dest):
        raise ValueError("source changed during copy")
    return dest


def reconcile(fields, rows, dbfile, spec, missing):
    cols, other, sql = read(dbfile, spec["table"])
    locators = None
    # Alias the true rowid only when SQLite exposes one. Never infer it from row order.
    candidate = next(
        (c for c in ["_rowid_", "rowid", "oid"] if c not in {name.lower() for name in cols}), None
    )
    if candidate:
        try:
            statement = (
                "SELECT " + candidate + ", * FROM " + quote(spec["table"]) + " ORDER BY " + candidate
            )
            with dbopen(dbfile) as db:
                returned = db.execute(statement).fetchall()
            ids = [row[0] for row in returned]
            if all(type(i) is int for i in ids) and len(set(ids)) == len(ids):
                locators = ids
                other = [dict(zip(cols, row[1:])) for row in returned]
                sql = statement
        except sqlite3.OperationalError:
            pass
    mapping = spec.get("map", {k: k for k in fields})
    if (
        not mapping
        or not set(mapping) <= set(fields)
        or not set(mapping.values()) <= set(cols)
        or len(set(mapping.values())) != len(mapping)
    ):
        raise ValueError("Supply a one-to-one source -> DB column map")
    numeric = set(spec.get("numeric", []))
    if not numeric <= set(mapping):
        raise ValueError("numeric must be mapped source fields")

    def norm(k, x):
        if x is None or str(x) == "":
            return ("missing", "")
        if k in numeric and DECIMAL.fullmatch(str(x).strip()):
            try:
                v = Decimal(str(x))
                if v.is_finite():
                    return ("number", v)
            except InvalidOperation:
                pass
        return ("text", str(x))

    def index(data, isdb):
        ret = defaultdict(list)
        for i, r in enumerate(data, 1):
            ret[tuple(norm(k, r[v if isdb else k]) for k, v in mapping.items())].append(i)
        return ret

    a, b = index(rows, False), index(other, True)

    def excess(x, y):
        return sorted(i for key, ids in x.items() for i in ids[len(y.get(key, [])) :])

    left, right = excess(a, b), excess(b, a)
    return dict(
        sql=sql,
        db_only_rowids=[locators[i - 1] for i in right] if locators is not None else None,
        table=spec["table"],
        schema=schema(dbfile),
        map=mapping,
        numeric=sorted(numeric),
        source_n=len(rows),
        db_n=len(other),
        source_only_records=left,
        db_only_records=right,
        equal_on_projection=not (left or right),
        full_projection=len(mapping) == len(fields) == len(cols),
        db_only_examples=[other[i - 1] for i in right[:10]],
        source_only_examples=[rows[i - 1] for i in left[:10]],
        locator="1-based data record in snapshot / returned query order; duplicate matches interchangeable",
    )


def clean(fields, rows, p):
    y, g = p["y"], p.get("group")
    key = p.get("key", [])
    uc = p.get("unit_column")
    match = p.get("pair", [])
    if isinstance(match, str):
        match = [match]
    scope = p.get("where", {})
    quality = p.get("accept", {})
    required = set(key + match + list(scope) + list(quality) + [x for x in (y, g, uc, p.get("x")) if x])
    if not required <= set(fields):
        raise ValueError("Unknown columns: " + str(required - set(fields)))
    if p["duplicates"] not in ["retain", "collapse"]:
        raise ValueError("choose retain or collapse")
    absent = missing_rule(fields, p)
    num = number

    def scope_ok(r):
        return all(not absent(k, r[k]) and str(r[k]) in options for k, options in scope.items())

    keys = defaultdict(set)
    for r in rows:
        if not scope_ok(r):
            continue
        if key and not any(absent(k, r[k]) for k in key):
            keys[tuple(r[k] for k in key)].add(tuple(r.values()))
    seen = {}
    log = []
    for i, r in enumerate(rows, 1):
        raw = tuple(r.values())
        first = seen.setdefault(raw, i)
        reasons = []
        if not scope_ok(r):
            reasons.append("outside_scope")
        if first != i and p["duplicates"] == "collapse":
            reasons.append("full_duplicate")
        if any(absent(k, r[k]) for k in key):
            reasons.append("missing_key")
        elif key and len(keys[tuple(r[k] for k in key)]) > 1:
            reasons.append("conflicting_key")
        if any(absent(k, r[k]) or str(r[k]) not in codes for k, codes in quality.items()):
            reasons.append("failed_qc")
        group = str(r[g]) if g else "all"
        if g and absent(g, r[g]):
            reasons.append("missing_group")
        elif "levels" in p and group not in p["levels"]:
            reasons.append("outside_levels")
        pair = None
        if match:
            if any(absent(k, r[k]) for k in match):
                reasons.append("missing_pair")
            else:
                pair = (
                    str(r[match[0]])
                    if len(match) == 1
                    else json.dumps(
                        [str(r[k]) for k in match], ensure_ascii=False, separators=(",", ":")
                    )
                )
        factor = 1.0
        if uc:
            if absent(uc, r[uc]) or str(r[uc]) not in p["factors"]:
                reasons.append("unknown_unit")
                factor = None
            else:
                factor = num(p["factors"][str(r[uc])])
                if factor <= 0:
                    raise ValueError("Invalid scale")
        vals = {}
        for label, k in [("y", y), ("x", p.get("x"))]:
            if not k:
                continue
            vals[label] = None
            if absent(k, r[k]):
                reasons.append("missing_" + label)
            elif any(
                str(r[k]).strip().startswith(prefix)
                for prefix in p.get("censor_prefixes", {}).get(k, [])
            ):
                reasons.append("censored_" + label)
            else:
                try:
                    scale = factor if label == "y" else 1
                    value = num(r[k])
                    if scale is not None:
                        vals[label] = num(Decimal(str(r[k]).strip()) * Decimal(str(scale)))
                        if value and not vals[label]:
                            raise ValueError("Conversion underflow")
                        lo, hi = p.get("bounds", {}).get(k, [None, None])
                        if (lo is not None and vals[label] < lo) or (
                            hi is not None and vals[label] > hi
                        ):
                            reasons.append("outside_range_" + label)
                except (ValueError, TypeError, OverflowError):
                    reasons.append("invalid_" + label)
        if "outside_scope" in reasons:
            reasons = ["outside_scope"]
        log.append(
            dict(
                record=i,
                group=group,
                pair=pair,
                **vals,
                factor=factor,
                duplicate_of=first if first != i else None,
                reasons=reasons,
                flag_iqr=False,
                used=not reasons,
            )
        )
    if p.get("pair"):
        cells = Counter((e["pair"], e["group"]) for e in log if e["used"])
        for e in log:
            if not e["used"]:
                continue
            counts = [cells[e["pair"], level] for level in p["levels"]]
            if max(counts) > 1 or min(counts) == 0:
                e["reasons"].append("ambiguous_pair" if max(counts) > 1 else "incomplete_pair")
                e["used"] = False
    return log


if __name__ == "__main__":
    root = Path(sys.argv[1])
    if not root.is_dir():
        raise SystemExit("Expected input directory")
    save(Path(sys.argv[2]), inventory(root))
