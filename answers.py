"""Resolve prespecified outcome roles independently of the output template.

Never guess what a named result field means from its spelling. Unknown roles are
errors; prose or fields outside the map stay explicitly unreviewed.
"""

import re
from pathlib import Path

from assurance import pointer
from check import parse, require, same, verify
from evidence import sha
from probabilities import corrected, rejected
from report import fmt, ci, probability, decision, simulation_note, rank_direction


def escaped(k):
    return k.replace("~", "~0").replace("/", "~1")


def parts(path):
    require(
        isinstance(path, str) and path.startswith("/") and not re.search(r"~(?![01])", path),
        "Expected a valid result JSON Pointer",
    )
    return [s.replace("~1", "/").replace("~0", "~") for s in path[1:].split("/")]


def set_value(result, path, value, fill):
    """Create missing object members. Lists are explicit in the caller's template."""
    keys = parts(path)
    node = result
    for i, k in enumerate(keys):
        if isinstance(node, list):
            require(
                re.fullmatch(r"0|[1-9][0-9]*", k) and int(k) < len(node),
                "Supply the original array shape in the template: " + path,
            )
            k = int(k)
        else:
            require(isinstance(node, dict), "Overlapping field paths: " + path)
            if k not in node:
                require(fill, "Missing verified answer: " + path)
                node[k] = value if i == len(keys) - 1 else {}
        node = node[k]
    require(same(node, value), "Answer differs from prespecified evidence: " + path)


def uncovered(value, seen, path=""):
    if path in seen:
        return []
    if isinstance(value, dict) and value:
        return [x for k, v in value.items() for x in uncovered(v, seen, path + "/" + escaped(k))]
    if isinstance(value, list) and value:
        return [x for i, v in enumerate(value) for x in uncovered(v, seen, path + "/" + str(i))]
    return [path]


def family_check(root, study, index):
    if "family" not in study:
        return None
    from family import evaluate

    spec = dict(study["family"], case_id=index["case_id"])
    for k in ("alpha", "reject_if"):
        if k in study.get("common", {}):
            spec.setdefault(k, study["common"][k])
    for filename, key in [
        ("family.json", "sha256"),
        ("family.md", "report_sha256"),
        ("family.csv", "table_sha256"),
    ]:
        require(sha(root / filename) == index["family"][key], "Study summary drift: " + filename)
    f = parse(root / "family.json")
    require(same(f, dict(evaluate(root, spec), spec=spec)), "Family conflicts with original plan")
    return f


def select(rule, plan, run):
    if "contrast" in rule:
        pair = rule["contrast"]
        require(isinstance(pair, list) and len(pair) == 2, "Use an ordered pair of group names")
        matches = [
            (i, node)
            for i, node in enumerate(run.get("contrasts", []))
            if [node["first"], node["second"]] == pair
        ]
        require(len(matches) == 1, "No unique comparison in the declared direction")
        i, node = matches[0]
        return "contrasts/" + str(i), node
    if "association" in run:
        require(plan["x"] == rule.get("x"), "Specify and verify the explanatory variable x")
        return "association", run["association"]
    if rule.get("omnibus") is True:
        return "omnibus", run["omnibus"]
    require(plan["method"] == "describe", "Specify contrast, x for association, or omnibus")
    if "group" in rule:
        return "by_group/" + escaped(rule["group"]), run["by_group"][rule["group"]]
    return "overall", run["overall"]


def fields_for(rule, plan, run, family, folder, population_review=False):
    if "alpha" in rule:
        require(
            type(rule["alpha"]) in (int, float) and rule["alpha"] == run["alpha"],
            "Wrong alpha for question",
        )
    if plan["method"] == "describe":
        require(
            not (set(rule) & {"x", "omnibus", "contrast", "member", "m", "adjust", "reject_if"}),
            "Unusable target or correction for descriptive statistics",
        )
    elif "x" in rule:
        require("association" in run, "x requires an association analysis")
    if "omnibus" in rule:
        require(rule["omnibus"] is True and "omnibus" in run, "No matching omnibus test")
    if "member" in rule:
        require(rule["scope"] == "family", "Member requires family scope")
    if rule.get("scope") in ("family", "within"):
        require(
            "m" in rule and "adjust" in rule, "Specify the correction method and number of tests"
        )
    name = rule["run"]
    base = name + "/stats.json#/"
    key, node = select(rule, plan, run)
    anchor = name + "#/" + key
    source = base + key
    values = {}

    def add(role, value, *origins):
        values[role] = (value, list(origins))

    add("unit", run["unit"], base + "unit")
    add("included", run["flow"]["included"], base + "flow/included")
    add("raw_rows", run["flow"]["raw"], base + "flow/raw")
    add("source", source)
    add("analysis_status", run["status"], base + "status")
    for k in (
        "n",
        "mean",
        "sd",
        "median",
        "q1",
        "q3",
        "iqr",
        "min",
        "max",
        "mean_t_ci",
        "n1",
        "n2",
        "first",
        "second",
        "test",
        "df",
        "t",
        "se",
        "U",
        "H",
        "F",
        "hedges_g",
        "dz",
        "r",
        "r2",
        "rho",
        "slope",
        "intercept",
        "cliffs_delta",
        "mean_diff",
        "fisher_r_ci",
        "slope_ci",
        "eta2_descriptive",
        "rank_eta2_H",
        "df1",
        "df2",
    ):
        if k in node:
            add(k, node[k], source + "/" + k)
    for k in ("hedges_g_boot", "dz_boot", "delta_boot", "rho_boot", "eta2_boot", "rank_eta2_boot"):
        if k in node:
            add(k + "_ci", node[k]["ci"], source + "/" + k + "/ci")
    if plan["method"] == "describe":
        require(rule["scope"] == "descriptive", "Use descriptive scope")
        return values, source
    require("p" in node and node["p"] is not None, "Unavailable test")
    alpha = run["alpha"]
    require(alpha == rule["alpha"], "Wrong alpha for question")
    raw = node["p"]
    add("p_raw", raw, source + "/p")
    members = [
        (k, e) for k, e in (family or {}).get("results", {}).items() if e["source"] == anchor
    ]
    if family and not members:
        from family import check_nonmember

        check_nonmember(folder, plan, run, node, family)
    scope = rule["scope"]
    require((scope == "family") == bool(members), "Check family membership and scope: " + anchor)
    review = run["status"] == "review"
    family_ref = None
    if scope == "family":
        require(len(members) == 1, "Non-unique family member")
        member, e = members[0]
        require(
            family["alpha"] == alpha and family["reject_if"] == run["reject_if"],
            "Family alpha or equality rule conflicts with analysis evidence",
        )
        require(
            same(e["p"], raw) and same(e.get("p_ratio"), node.get("p_ratio")),
            "Family raw probability differs from selected analysis",
        )
        require(
            rule["adjust"] == family["adjust"] and rule["m"] == family["m"],
            "Wrong family method or size",
        )
        if "member" in rule:
            require(rule["member"] == member, "Wrong family member")
        family_ref = "family.json#/results/" + escaped(member)
        rows = family["results"]
        exact = corrected(rows.values(), family["adjust"])[list(rows).index(member)]
        adjusted, reject = float(exact), rejected(exact, family)
        require(
            same(e["adjusted_p"], adjusted) and e["reject"] is reject,
            "Family adjusted probability or decision mismatch",
        )
        origins = [family_ref + "/adjusted_p", family_ref + "/reject"]
        method_name = {"holm": "Holm", "bh": "BH", "bonferroni": "Bonferroni"}[family["adjust"]]
        label = f"跨指标 {method_name}（m={family['m']}）"
        convention = family["reject_if"]
        review = review or family["status"] == "review"
        if "bonferroni_ci" in e:
            add("bonferroni_ci", e["bonferroni_ci"], family_ref + "/bonferroni_ci")
    elif scope == "within":
        require(
            "p_holm" in node and rule["adjust"] == "holm" and rule["m"] == len(run["contrasts"]),
            "Check within-outcome comparisons and Holm scope",
        )
        exact = corrected(run["contrasts"], "holm")[int(key.split("/")[1])]
        adjusted, reject = float(exact), rejected(exact, run)
        require(
            same(node["p_holm"], adjusted) and node["reject_holm"] is reject,
            "Within-outcome adjusted probability or decision mismatch",
        )
        origins = [source + "/p_holm", source + "/reject_holm"]
        label = f"终点内 Holm（m={rule['m']}）"
        convention = run["reject_if"]
        if "bonferroni_ci" in node:
            add("bonferroni_ci", node["bonferroni_ci"], source + "/bonferroni_ci")
    else:
        require(
            scope == "raw" and not any(k in rule for k in ("member", "m", "adjust")),
            "Invalid raw scope",
        )
        adjusted, reject = raw, rejected(node, run)
        origins = [source + "/p", source + "/p"]
        label = "未校正"
        convention = run["reject_if"]
    require(rule.get("reject_if", "<=") == convention, "Wrong equality rule")
    add("scope", scope)
    meta = "family.json#/" if family_ref else base
    add("alpha", alpha, meta + "alpha")
    add("reject_if", convention, meta + "reject_if")
    if scope != "raw":
        for k in ("adjust", "m"):
            add(k, rule[k], *([meta + k] if family_ref else []))
    add("reject", reject, origins[1] if scope != "raw" else source)
    if scope != "raw":
        add("p_adjusted", adjusted, origins[0])
    if "first" in node:
        first, second = node["first"], node["second"]
        for label_id, nkey in ((first, "n1"), (second, "n2")):
            add(
                "n:" + label_id,
                node[nkey],
                source + "/" + nkey,
                base + "by_group/" + escaped(label_id) + "/n",
            )
        paired = plan["method"] == "paired"
        sample = f"{node['n1']} 对" if paired else f"n={node['n1']}、{node['n2']}"
        if paired:
            add("pairs", node["n1"], source + "/n1")
        if "mean_diff" in node:
            metric, interval = "mean_diff", "ci"
            units = run["unit"]
            label_effect = f"{first} 减 {second} 的样本均值差"
        else:
            metric, interval = "cliffs_delta", "delta_boot/ci"
            units = ""
            names = plan.get("labels", {})
            label_effect = f"{names.get(first, first)}相对{names.get(second, second)}的 Cliff δ "
    else:
        sample = f"n={run['overall']['n']}"
        add("n", run["overall"]["n"], base + "overall/n")
        metric, interval, label_effect, units = {
            "ols": (
                "slope",
                "slope_ci",
                "回归斜率",
                run["unit"] + "/(" + str(plan.get("x_unit")) + ")",
            ),
            "pearson": ("r", "fisher_r_ci", "Pearson r", ""),
            "spearman": ("rho", "rho_boot/ci", "Spearman ρ", ""),
            "kruskal": ("rank_eta2_H", "rank_eta2_boot/ci", "总体秩效应 η²_H", ""),
        }.get(plan["method"], ("eta2_descriptive", "eta2_boot/ci", "总体描述性 η²", ""))
    estimate = node[metric]
    bounds = pointer(node, "/" + interval)
    add("estimate", estimate, source + "/" + metric)
    add("effect_unit", units or "1")
    add("pointwise_ci", bounds, source + "/" + interval)
    if family_ref:
        values["estimate"][1].append(family_ref + "/estimate")
        values["p_raw"][1].append(family_ref + "/p")
    ptext = f"原始 p {probability(raw, alpha)}"
    if scope != "raw":
        ptext += f"，{label}校正 p {probability(adjusted, alpha)}"
    conclusion = "拒绝" if reject else "未拒绝"
    outcome = (
        f"{plan['y']} 对 {plan['x']} 的回归"
        if plan["method"] == "ols"
        else f"{plan['y']} 与 {plan['x']}"
        if key == "association"
        else plan["y"]
    )
    text = (
        f"{outcome}（{sample}），{label_effect}为 {fmt(estimate)}{(' ' + units) if units else ''}，"
        f"点态 {100 * (1 - alpha):g}% 区间 {ci(bounds)}。{ptext}。按{'校正' if scope != 'raw' else '原始'} p {'≤' if convention == '<=' else '＜'} {alpha:g} 的规则，{conclusion}原假设。"
    )
    if "p_method" in node:
        text += f"检验方法为 {node['p_method']}。" + simulation_note(node)
    if metric == "cliffs_delta":
        text += rank_direction(node, plan, run)
        text += "Mann–Whitney 双侧秩检验依赖标签可交换性。Cliff δ 表示随机优势，不能直接解释为中位数差。"
    if "mc_interval99" in node and any("Monte Carlo" in s for s in run["issues"]):
        text += "模拟误差可能改变判决，需更精确复算，保留预定种子。"
    if metric == "r":
        text += "Fisher z 近似区间与双侧 t 检验不互为反演。"
        if bounds is not None and ((bounds[0] <= 0 <= bounds[1]) == rejected(node, run)):
            text += "本例的零点覆盖情况与未校正检验判决不一致，需复核样本量与分布假设。"
    if metric in ("rho", "cliffs_delta", "rank_eta2_H", "eta2_descriptive") and bounds is not None:
        text += "重抽区间不反演该检验，不能据此替代 p 值判决。"
    if metric == "rank_eta2_H" and estimate < 0:
        text += "校正的秩效应估计可为负，不能解释为负的方差比例。"
    if (
        metric == "rho"
        and bounds is not None
        and ((bounds[0] <= 0 <= bounds[1]) == rejected(node, run))
    ):
        text += "本例重抽区间与未校正检验对零点的判断不同，复核重抽稳定性和可交换性。"
    if metric == "rank_eta2_H" and bounds is not None and not bounds[0] <= estimate <= bounds[1]:
        text += "样本估计位于百分位区间外，需检查边界和重抽偏差，不能据此推断方向。"
    if scope != "raw" and rejected(node, run) != reject:
        text += "原始检验与校正后的判断不同，点态区间不代表同时覆盖。"
    if not reject:
        text += "未拒绝不能证明相同或等效。"
    if metric == "mean_diff" and bounds is not None:
        text += ("按点态区间评估。" if plan.get("threshold") else "") + decision(
            bounds, plan.get("threshold")
        )
    elif key == "association":
        text += "关联本身不能证明因果。"
    elif key == "omnibus":
        text += "总体检验无法定位具体组对。"
    if any("Direction reversed" in s for s in run["issues"]):
        text += "敏感性分析出现方向反转，结论依赖个别记录或处理规则，保留主分析并复核。"
    if any("Unit unresolved" in s for s in run["issues"]):
        text += "单位尚未确认，暂缓量级解释。"
    if run.get("constant_groups"):
        text += (
            "、".join(run["constant_groups"])
            + " 组内恒定。核实测量分辨率和标签可交换性。"
            + (
                "重抽区间不可估计，不能据此认为没有抽样误差。"
                if bounds is None
                else "重抽区间可能过窄。"
            )
        )
    if population_review:
        text += (
            f"分析保留 {run['flow']['included']} 条，筛选条件未独立确认。核实样本范围后再下结论。"
        )
    if family_ref:
        if member in family.get("mc_review", []):
            text += "Monte Carlo 误差可能改变该项校正判决，暂缓确定性结论。"
        for alt, info in family.get("sensitivity", {}).items():
            if member in info.get("changed", []):
                text += f"在 {alt} 备选分析下，调整后 p {probability(info['results'][member]['adjusted_p'], alpha)}，判决改变。"
            elif info["status"] == "partial":
                text += f"在 {alt} 备选分析下，完整检验族无法估计。"
    if review:
        text += "结果待复核，请同时检查诊断和敏感性分析。"
    add("summary", text, source, *([family_ref] if family_ref else []))
    if metric == "cliffs_delta":
        values["summary"][1].extend(
            base + "by_group/" + escaped(k) + "/median" for k in (first, second)
        )
    return values, source


def population_check(spec, plan, run, warnings):
    """Independently compare the question's population to the analysis plan."""
    allowed = {
        "where",
        "accept",
        "group",
        "levels",
        "pair",
        "key",
        "x_unit",
        "observation_unit",
        "duplicates",
    }
    required = spec.get("population", {})
    require(isinstance(required, dict) and set(required) <= allowed, "Unknown population rule")
    if "population" in spec:
        require(bool(required), "Empty population rule")

    def normalize(field, value):
        if field in ("where", "accept"):
            require(
                isinstance(value, dict)
                and all(
                    isinstance(a, list) and a and all(isinstance(x, str) for x in a)
                    for a in value.values()
                ),
                "Invalid population filter",
            )
            return {k: sorted(set(a)) for k, a in value.items()}
        if field in ("key", "pair") and isinstance(value, str):
            return [value]
        return value

    for k in ("where", "accept"):
        if plan.get(k) and k not in required:
            warnings.append(f"Confirm the {k} filter against the question for {spec['run']}")
    excluded = run["flow"]["all_reasons_overlap"].get("outside_levels", 0)
    if excluded and "levels" not in required:
        warnings.append(
            f"{spec['run']} 的 levels 排除了 {excluded} 条记录。对照原问题核查各组与总体分母。"
        )
    for k, value in required.items():
        actual = plan.get(k, {} if k in ("where", "accept") else None)
        if k == "levels" and actual is None and plan.get("group"):
            actual = list(run["by_group"])
        require(normalize(k, value) == normalize(k, actual), "Question population differs on " + k)
    population = {k: plan[k] for k in sorted(allowed) if k in plan}
    if plan.get("group"):
        population["levels"] = list(run["by_group"])
    return population


def field_schema(schema, path):
    """Follow the original result contract, including list-style fields and array items."""
    for key in parts(path):
        if isinstance(schema, dict):
            if isinstance(schema.get("properties"), dict):
                schema = schema["properties"]
            elif key.isdecimal() and "items" in schema:
                schema = schema["items"]
                continue
            else:
                for k in ("required_fields", "fields", "required"):
                    if isinstance(schema.get(k), list):
                        schema = schema[k]
                        break
        if isinstance(schema, list):
            schema = {f.get("name", f.get("key")) if isinstance(f, dict) else f: f for f in schema}
        if not isinstance(schema, dict) or key not in schema:
            return None
        schema = schema[key]
    return schema


def cues(text):
    """Hints only. A method mentioned in the question need not govern every endpoint."""
    s = re.sub(r"[_-]", " ", text.casefold())
    s = re.sub(r"(?<=[a-z])(?=[\u4e00-\u9fff])|(?<=[\u4e00-\u9fff])(?=[a-z])", " ", s)
    s = re.sub(
        r"\braw\s+(?:data|file|measurement|records?|counts?)\b|原始(?:记录|数据|文件|读数|表格)",
        " ",
        s,
    )
    methods = {
        k
        for k, token in (
            ("holm", r"\bholm\b|霍尔姆"),
            ("bh", r"\bbh\b|benjamini\s+hochberg"),
            ("bonferroni", r"\bbonferroni\b|邦费罗尼"),
        )
        if re.search(token, s)
    }
    # Resolve temporal modifiers before searching for a correction method.
    # "p before Holm adjustment" may legitimately accompany the adjusted decision.
    method = r"(?:holm|bh|bonferroni|霍尔姆|邦费罗尼)"
    s = re.sub(
        rf"(?:{method}\s*)?(?:校正|调整|修正)(?:之)?前(?!后)|"
        rf"(?:在\s*)?(?:未|不|无)(?:经|做|作|进行|经过)?\s*(?:{method}\s*)?(?:校正|调整|修正)|"
        rf"\b(?:before|prior\s+to|pre)\s+(?:the\s+)?(?:{method}\s*)?(?:correction|adjustment|adjusting)\b|"
        rf"\b(?:before|prior\s+to|pre)\s+{method}\b",
        " raw ",
        s,
    )
    raw = re.search(
        r"\b(raw|unadjusted|uncorrected|nominal)\b|原始|(?:未|不|无)(?:经|做)?(?:校正|调整)", s
    )
    adjusted = re.search(method, s) or re.search(
        r"\b(adj|adjusted|corrected|correction|adjustment|fdr)\b|校正|调整后|修正后",
        re.sub(r"(?:未|不|无)(?:经|做)?(?:校正|调整)", "", s),
    )
    return {k for k, found in (("p_raw", raw), ("p_adjusted", adjusted)) if found}, methods


def question_rules(case):
    text = "\n".join(
        case[k]
        for k in ("question", "instructions", "task", "prompt", "description")
        if isinstance(case.get(k), str)
    )
    intent, methods = cues(text)
    decimal = r"(?:(?:\d+(?:\.\d+)?|\.\d+)%|0?\.\d+)"
    alphas = re.findall(
        rf"(?:α|\balpha\b|显著性水平|significance level)\s*(?:[=:：为]|of)?\s*({decimal})",
        text,
        re.I,
    )
    alphas += re.findall(rf"({decimal})\s*(?:的)?(?:显著性)?水平", text)
    comparators = re.findall(
        rf"(?<![a-z])p(?:\s*值)?\s*(<=|≤|<|＜)\s*(?:α|alpha|{decimal})", text, re.I
    )
    sizes = re.findall(r"(?<![a-z])m\s*=\s*(\d+)(?![.\d])", text, re.I)
    counts = re.findall(
        r"(?<![一二两三四五六七八九十百\d])([一二两三四五六七八九十]|\d+)\s*(?:项|个(?:终点|指标|比较|假设))\s*(?:做|进行|统一|的)?\s*(?:Holm|BH|Bonferroni|校正)",
        text,
        re.I,
    )
    digits = dict(zip("一二三四五六七八九十两", [*range(1, 11), 2]))
    return dict(
        intent=intent,
        adjust=methods,
        text=text,
        alpha={float(a[:-1]) / 100 if a.endswith("%") else float(a) for a in alphas},
        m={int(digits.get(n, n)) for n in sizes + counts},
        reject_if={"<=" if op in ("<=", "≤") else "<" for op in comparators},
    )


def check_intent(case, question, spec, path, role, warnings):
    """Compare independent field descriptions and prompt to the selected evidence.

    Field names alone never force a result type. Surface mismatches for review
    if several incompatible readings of the original contract remain possible.
    """
    schema = field_schema(case["output_contract"], path)
    desc = (
        " ".join(str(schema.get(k, "")) for k in ("description", "title", "role", "meaning"))
        if isinstance(schema, dict)
        else str(schema or "")
    )
    key = parts(path)[-1]
    if key.isdecimal() and len(parts(path)) > 1:
        key = parts(path)[-2]
    label = re.sub(r"([a-z])([A-Z])", r"\1 \2", key).casefold().replace("_", " ")
    pname = r"(?<![a-z])p(?![a-z])|pvalue|p值|概率"
    dname = r"reject|拒绝|判决|decision|significant|是否显著"
    p_field = bool(re.search(pname, desc.casefold()) or re.search(pname, label))
    decision = bool(re.search(dname, label) or re.search(dname, desc.casefold()))
    p_role = role in ("p_adjusted", "p_raw")
    if not (p_role or role == "reject" or decision or p_field):
        return

    def review(reason):
        warnings.append(path + " 待核：" + reason)

    intent, methods = cues(desc)
    hint, label_methods = cues(label)
    requested = question["intent"]
    direct = len(intent) == 1
    evidence = intent if direct else hint or requested
    if schema is None:
        review("在原始契约中未定位到该字段")
    if decision and role != "reject" and not p_field:
        review("请核对判决字段及其来源")
    if p_field and not p_role and not decision:
        if direct or (hint and hint <= requested):
            raise ValueError("Original contract asks for a probability at " + path)
        review("核对该字段是否要求 p 值")
    if not (p_role or role == "reject"):
        return
    if p_role and direct:
        require(role in intent, "Wrong probability for field description: " + path)
    elif p_role and hint and hint <= requested and len(hint) == 1:
        require(role in hint, "Wrong probability for original question: " + path)
    elif p_role and len(requested) == 1 and p_field and not hint - requested:
        require(role in requested, "Wrong probability for original question: " + path)
    elif p_role and (not direct and (len(evidence) != 1 or not requested or hint - requested)):
        review("原始与校正 p 的对应关系不明确，请核对字段定义")
    if (
        p_role
        and not p_field
        and not direct
        and not (
            label_methods
            and label_methods == question["adjust"]
            and hint == {"p_adjusted"}
            and "p_adjusted" in requested
            and role == "p_adjusted"
        )
    ):
        review("请确认原题中该字段代表的 p 值")
    if spec["scope"] == "raw":
        if direct and intent == {"p_adjusted"} or requested == {"p_adjusted"} and not direct:
            require(False, "Question requires adjusted inference: " + path)
        if "p_adjusted" in requested or "p_adjusted" in hint:
            review("核对该项是否应按多重比较校正")
    else:
        if role == "reject" and evidence == {"p_raw"}:
            review("核对该项判决依据原始 p 还是校正 p")
        if role == "p_raw" and requested == {"p_adjusted"} and not direct:
            require(False, "Question requires adjusted p: " + path)
        if not requested and not direct:
            review("原问题未明确校正口径")
        if role == "p_adjusted" and requested == {"p_raw"} and not direct:
            review("核对是否要求未校正 p")
        if len(methods) == 1:
            require(spec["adjust"] in methods, "Field correction differs: " + path)
        elif label_methods and spec["adjust"] not in label_methods:
            review("校正方法与字段名提示不同")


def check_question(question, specs, warnings):
    """Apply a unique global requirement only across comparable targets."""
    relevant = [
        s
        for s in specs
        if set(s["fields"].values()) & {"p_raw", "p_adjusted", "p", "reject", "summary"}
    ]
    scopes = {s["scope"] for s in relevant}
    for s in relevant:
        for k in ("adjust", "m", "alpha", "reject_if"):
            choices = question[k]
            if k not in ("alpha", "reject_if") and s["scope"] == "raw":
                continue
            if choices and (len(choices) > 1 or len(scopes) > 1):
                warnings.append(f"{s['run']} 待核：逐问确认 {k} 的适用范围")
            elif choices:
                require(s.get(k, "<=") in choices, "Original question differs on " + k)
    # A requested p and its decision must come from the same test, even
    # if separate declarations happen to give the same numerical answer.
    paired = {}
    for s in relevant:
        for path, role in s["fields"].items():
            if role in ("p", "p_raw", "p_adjusted", "reject"):
                paired.setdefault(path.rpartition("/")[0], []).append((s, role))
    for prefix, fields in paired.items():
        ids = {
            (s["run"], tuple(s.get("contrast", [])), s.get("x"), s.get("omnibus"), s["scope"])
            for s, _ in fields
        }
        if len(ids) > 1 and any(role == "reject" for _, role in fields):
            warnings.append(f"{prefix or '/'} 待核：同层 p 与判决含不同检验，逐项确认配对")


def audit(root, case_file, result, bindings, fill=False):
    root = Path(root).resolve()
    study, index = {}, {}
    fields, seen, warnings = {}, {"/case_id"}, []
    if (root / "study.json").is_file() and (root / "index.json").is_file():
        study, index = parse(root / "study.json"), parse(root / "index.json")
    specs = study.get("answers", [])
    require(isinstance(specs, list), "answers must be an array")
    if specs:
        require(
            index["case_sha256"] == sha(case_file)
            and index["study_sha256"] == sha(root / "study.json"),
            "Case or study changed since analysis",
        )
        if index["status"] == "partial":
            from partial import partition

            specs = partition(root, study, index, case_file, specs, result, fill, warnings, seen)
        else:
            require(index["status"] in ("computed", "review"), "Incomplete study")
        case = parse(case_file)
        question = question_rules(case)
        family = family_check(root, study, index)
        if index["status"] == "review" or family and family["status"] == "review":
            warnings.append("See analysis diagnostics and family sensitivity results")
        checked = {}
        for spec in specs:
            require(
                isinstance(spec, dict) and spec.get("fields") and isinstance(spec["fields"], dict),
                "Each answer needs a fields mapping",
            )
            require(
                set(spec)
                <= {
                    "run",
                    "y",
                    "unit",
                    "method",
                    "contrast",
                    "x",
                    "omnibus",
                    "group",
                    "scope",
                    "member",
                    "m",
                    "adjust",
                    "alpha",
                    "reject_if",
                    "fields",
                    "basis",
                    "population",
                },
                "Unknown answer declaration",
            )
            name = spec["run"]
            require(
                name in index["runs"]
                and (root / name).resolve().parent == root
                and Path(name).name == name,
                "Unknown answer source",
            )
            folder = root / name
            if name not in checked:
                verify(folder)
                require(
                    sha(folder / "sha256.json") == index["runs"][name]["manifest"], "Run changed"
                )
                checked[name] = parse(folder / "plan.json"), parse(folder / "stats.json")
            plan, run = checked[name]
            require(same(run["case_id"], index["case_id"]), "Wrong study identity")
            require(
                all(spec[k] == plan.get(k) for k in ("y", "unit", "method")),
                "Wrong endpoint, method or unit",
            )
            require(
                run["method"] == plan["method"] and run["unit"] == plan["unit"],
                "Statistics and study disagree",
            )
            if spec["method"] != "describe":
                require(
                    type(spec.get("alpha")) in (float, int) and 0 < spec["alpha"] < 1,
                    "Declare alpha in answer plan",
                )
            if "m" in spec:
                require(type(spec["m"]) is int and spec["m"] >= 1, "Declare integer size of family")
            if "group" in spec:
                require(plan["method"] == "describe", "group requires a descriptive analysis")
            require(
                sum(k in spec for k in ("contrast", "x", "omnibus", "group")) <= 1,
                "Overlapping analysis targets",
            )
            require(
                isinstance(spec.get("basis"), str) and spec["basis"].strip(),
                "Cite the original question in basis",
            )
            before = len(warnings)
            population = population_check(spec, plan, run, warnings)
            values, source = fields_for(spec, plan, run, family, folder, len(warnings) > before)
            for at, role in spec["fields"].items():
                if role == "p":
                    role = "p_raw" if spec["scope"] == "raw" else "p_adjusted"
                check_intent(case, question, spec, at, role, warnings)
                require(role in values, "Unsupported role for this analysis: " + str(role))
                require(
                    not any(
                        at == k or at.startswith(k + "/") or k.startswith(at + "/") for k in seen
                    ),
                    "Duplicated or overlapping answer targets: " + at,
                )
                expected, origins = values[role]
                if role == "mean_t_ci" and "alpha" not in spec:
                    warnings.append("Confirm the confidence level for " + at)
                if expected is None:
                    warnings.append("Unavailable estimate or interval at " + at)
                set_value(result, at, expected, fill)
                for binding in bindings:
                    k = binding["target"]
                    if k == at or at.startswith(k + "/") or k.startswith(at + "/"):
                        require(
                            k == at and binding["source"] in origins and "text" not in binding,
                            "Wrong source for " + at + " (" + role + ")",
                        )
                fields[at] = dict(
                    role=role,
                    answer=next(
                        j for j, declared in enumerate(study["answers"]) if declared is spec
                    ),
                    source=source,
                    evidence=origins,
                    basis=spec["basis"],
                    scope=spec["scope"],
                    population=population,
                    population_checks=sorted(spec.get("population", {})),
                )
                if "p_raw" in values:
                    fields[at]["inference"] = {
                        k: values[k][0]
                        for k in (
                            "p_raw",
                            "p_adjusted",
                            "reject",
                            "alpha",
                            "reject_if",
                            "scope",
                            "m",
                            "adjust",
                        )
                        if k in values
                    }
                seen.add(at)
        check_question(question, specs, warnings)
    else:
        warnings.append(
            "No prespecified answer roles. Review the original question and all values."
        )
    # Template-only evidence still has a known scope when it addresses a probability directly.
    # Do not promote a numeric citation in an interpolated sentence to a verified result.
    for binding in bindings:
        path = binding["target"]
        if not path or path in seen or "text" in binding:
            continue
        file, _, ptr = binding["source"].partition("#/")
        if not ptr or Path(file).name not in ("stats.json", "family.json"):
            continue
        metric = ptr.rsplit("/", 1)[-1]
        if metric not in ("p", "p_holm", "adjusted_p"):
            continue
        case = parse(case_file)
        original = question_rules(case)
        if metric == "p":
            role, spec = "p_raw", {"scope": "raw"}
        elif metric == "p_holm":
            role, spec = "p_adjusted", {"scope": "within", "adjust": "holm"}
        else:
            role, spec = "p_adjusted", {"scope": "family", "adjust": parse(root / file)["adjust"]}
        check_intent(case, original, spec, path, role, warnings)
    missing = uncovered(result, seen)
    if missing:
        warnings.append("Unmapped fields or free prose require human review")

    def schema_limits(s):
        if isinstance(s, list):
            return any(schema_limits(v) for v in s)
        if not isinstance(s, dict):
            return False
        if set(s).intersection(
            {
                "oneOf",
                "anyOf",
                "allOf",
                "$ref",
                "pattern",
                "format",
                "if",
                "not",
                "exclusiveMinimum",
                "exclusiveMaximum",
                "multipleOf",
                "contains",
                "patternProperties",
                "dependentRequired",
                "prefixItems",
                "propertyNames",
                "minProperties",
                "maxProperties",
                "unevaluatedProperties",
            }
        ):
            return True
        if isinstance(s.get("additionalProperties"), dict):
            return True
        return any(schema_limits(v) for v in s.values())

    if schema_limits(parse(case_file)["output_contract"]):
        warnings.append(
            "Unverified advanced contract constraints. Validate against the original schema."
        )
    return dict(
        status="review" if warnings else "checked",
        fields=fields,
        unverified=missing,
        warnings=warnings,
        study_sha256=index.get("study_sha256") if specs else None,
    )
