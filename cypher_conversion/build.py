"""조건 블록 JSON을 Cypher와 파라미터로 바꾼다 (이슈 #6).

입력 형식: docs/condition_block_format.md. 값은 모두 질의 정규화를 마친 `status: confirmed`여야 한다.
그래프 이름: graph_load_standard.md (PARTICIPATED_IN, PRE_HIRE_SERVED, FOR_CLIENT, IN_DOMAIN, IN_PROGRAM).

    MATCH (p:Person)
    WHERE <블록 1> AND NOT (<블록 2>) ...
    RETURN ...

블록 하나는 사람 p에 대한 조건식 하나가 된다. 값은 문장에 넣지 않고 모두 $파라미터로 넘긴다.
"""

DAYS_PER_YEAR = 365


class Params:
    """조건식에 쓸 값을 모아 $v0, $v1 ... 이름을 붙인다."""

    def __init__(self):
        self.values = {}

    def add(self, value):
        name = f"v{len(self.values)}"
        self.values[name] = value
        return f"${name}"


def codes(value):
    """값 객체의 확정 코드. 확정 전 값이 오면 멈춘다 (되묻기는 앞 단계에서 끝내기로 했다)."""
    if value.get("status") != "confirmed" or not value.get("codes"):
        raise ValueError(f"확정되지 않은 값: {value}")
    return value["codes"]


def value_list(field, test, params):
    """값 목록 {"match", "values"}을 조건식으로. any는 코드를 모두 합쳐 한 번, all은 값마다 한 번 확인한다.

    test(param)은 '$param 안의 코드 중 하나와 맞는다'는 조건식을 돌려준다.
    """
    values = field["values"]
    if field.get("match") == "all":
        return [test(params.add(codes(v))) for v in values]
    return [test(params.add(sorted({c for v in values for c in codes(v)})))]


def has_any(list_expr):
    """목록 속성(role_ids, tech_ids)에 코드가 하나라도 있는지."""
    return lambda param: f"any(x IN {list_expr} WHERE x IN {param})"


def period_conditions(period, params):
    """이력 선 r의 기간이 주어진 기간과 하루라도 겹치는지 (2026-11-16 결정)."""
    if period["kind"] == "recent_years":
        return [f"r.end >= date() - duration({{years: {params.add(period['value'])}}})"]
    out = []
    if period.get("from"):
        out.append(f"r.end >= date({params.add(period['from'])})")
    if period.get("to"):
        out.append(f"r.start <= date({params.add(period['to'])})")
    return out


# ---------------------------------------------------------------- 참여 (사내 이력, 입사 전 이력)

def in_house_conditions(block, params):
    """(p)-[r:PARTICIPATED_IN]->(pj:Project) 한 줄에 대한 조건."""
    out = []
    if block.get("project"):
        out.append(f"pj.id IN {params.add(codes(block['project']))}")
    if block.get("program"):
        out.append(f"EXISTS {{ (pj)-[:IN_PROGRAM]->(g:Program) WHERE g.id IN {params.add(codes(block['program']))} }}")
    if block.get("client"):
        out += value_list(block["client"], lambda v: f"EXISTS {{ (pj)-[:FOR_CLIENT]->(c:Client) WHERE c.id IN {v} }}", params)
    if block.get("domain"):
        out += value_list(block["domain"], lambda v: f"EXISTS {{ (pj)-[:IN_DOMAIN]->(d:Domain) WHERE d.id IN {v} }}", params)
    if block.get("role"):
        out += value_list(block["role"], has_any("r.role_ids"), params)
    if block.get("tech"):
        out += value_list(block["tech"], has_any("r.tech_ids"), params)
    if block.get("period"):
        out += period_conditions(block["period"], params)
    return out


def pre_hire_conditions(block, params):
    """(p)-[r:PRE_HIRE_SERVED]->(c:Client) 한 줄에 대한 조건. 사내 프로젝트, 사업 조건이 있으면 맞을 수 없다."""
    if block.get("project") or block.get("program"):
        return None
    out = []
    if block.get("client"):
        out += value_list(block["client"], lambda v: f"c.id IN {v}", params)
    if block.get("domain"):
        out += value_list(block["domain"], lambda v: f"r.domain_id IN {v}", params)
    if block.get("role"):
        out += value_list(block["role"], has_any("r.role_ids"), params)
    if block.get("tech"):
        out += value_list(block["tech"], has_any("r.tech_ids"), params)
    if block.get("period"):
        out += period_conditions(block["period"], params)
    return out


IN_HOUSE = "(p)-[r:PARTICIPATED_IN]->(pj:Project)"
PRE_HIRE = "(p)-[r:PRE_HIRE_SERVED]->(c:Client)"


def where(conditions):
    return f" WHERE {' AND '.join(conditions)}" if conditions else ""


def merged_days(intervals):
    """[시작, 끝] 목록을 겹치는 구간끼리 합친 뒤 날수를 센다 (시작일, 종료일 포함).

    정렬 없이 하나씩 넣으며 겹치는 구간을 합친다. acc는 늘 서로 겹치지 않는 구간 목록이다.
    """
    apart = "m[1] < iv[0] OR m[0] > iv[1]"
    touching = f"[m IN acc WHERE NOT ({apart})]"
    merged = (f"reduce(acc = [], iv IN {intervals} | [m IN acc WHERE {apart}] + "
              f"[[reduce(s = iv[0], m IN {touching} | CASE WHEN m[0] < s THEN m[0] ELSE s END), "
              f"reduce(e = iv[1], m IN {touching} | CASE WHEN m[1] > e THEN m[1] ELSE e END)]])")
    return f"reduce(n = 0, m IN {merged} | n + duration.inDays(m[0], m[1]).days + 1)"


def participation(block, params):
    in_house = in_house_conditions(block, params)
    exists = f"EXISTS {{ MATCH {IN_HOUSE}{where(in_house)} }}"
    out = [exists]

    if block.get("min_count"):
        # 한 사람이 같은 프로젝트를 두 줄 가진 경우가 없어 줄 수 = 프로젝트 수지만, 뜻대로 프로젝트를 센다
        out.append(f"size(COLLECT {{ MATCH {IN_HOUSE}{where(in_house)} RETURN DISTINCT pj.id }}) >= {params.add(block['min_count'])}")

    if block.get("min_years") is not None or block.get("max_years") is not None:
        # 기간 합: 겹친 기간은 한 번만, 입사 전 이력 포함, 1년 = 365일 (4-1, 2026-11-16 결정)
        intervals = f"COLLECT {{ MATCH {IN_HOUSE}{where(in_house)} RETURN [r.start, r.end] }}"
        pre = pre_hire_conditions(block, params)
        if pre is not None:
            intervals += f" + COLLECT {{ MATCH {PRE_HIRE}{where(pre)} RETURN [r.start, r.end] }}"
        days = merged_days(f"({intervals})")
        if block.get("min_years") is not None:
            out.append(f"{days} >= {params.add(block['min_years'] * DAYS_PER_YEAR)}")
        if block.get("max_years") is not None:
            out.append(f"{days} <= {params.add(block['max_years'] * DAYS_PER_YEAR)}")
    return " AND ".join(out)


# ---------------------------------------------------------------- 나머지 블록

PROFICIENCY_RANK = {"상": 3, "중": 2, "하": 1}


def has_skill(block, params):
    """보유 기술 선 HAS_SKILL. 숙련도, 프로젝트 수 조건은 그 기술 선 하나에 함께 건다."""
    edge = []
    if block.get("min_proficiency"):
        edge.append(f"h.proficiency_rank >= {params.add(PROFICIENCY_RANK[block['min_proficiency']])}")
    if block.get("max_proficiency"):
        edge.append(f"h.proficiency_rank <= {params.add(PROFICIENCY_RANK[block['max_proficiency']])}")
    if block.get("min_project_count") is not None:
        edge.append(f"h.project_count >= {params.add(block['min_project_count'])}")
    if block.get("max_project_count") is not None:
        edge.append(f"h.project_count <= {params.add(block['max_project_count'])}")

    def skill(param):
        return f"EXISTS {{ MATCH (p)-[h:HAS_SKILL]->(s:Skill){where([f's.id IN {param}', *edge])} }}"

    if not block.get("tech"):
        return f"EXISTS {{ MATCH (p)-[h:HAS_SKILL]->(s:Skill){where(edge)} }}"
    return " AND ".join(value_list(block["tech"], skill, params))


def worked_with(block, params):
    """함께 일함 선 WORKED_WITH. 한 방향으로만 적재돼 있어 방향 없이 찾는다."""
    conditions = [f"o.id IN {params.add(codes(block['person']))}"]
    if block.get("min_shared_projects") is not None:
        conditions.append(f"w.shared_project_count >= {params.add(block['min_shared_projects'])}")
    return f"EXISTS {{ MATCH (p)-[w:WORKED_WITH]-(o:Person){where(conditions)} }}"


def program_all_stages(block, params):
    """사업에 속한 프로젝트 중 이 사람이 빠진 것이 하나도 없다."""
    missing = "EXISTS { MATCH (pj:Project)-[:IN_PROGRAM]->(g) WHERE NOT (p)-[:PARTICIPATED_IN]->(pj) }"
    return f"EXISTS {{ MATCH (g:Program) WHERE g.id IN {params.add(codes(block['program']))} AND NOT {missing} }}"


def pre_hire(block, params):
    """입사 전 이력 선 PRE_HIRE_SERVED 하나에서 모든 칸이 함께 맞는다."""
    return f"EXISTS {{ MATCH {PRE_HIRE}{where(pre_hire_conditions(block, params))} }}"


def person(block, params):
    return f"p.id IN {params.add(codes(block['person']))}"


HIRE_BASIS = {"hire": "p.ax_start_year", "career": "p.start_year"}


def hire_period(block, params):
    """입사일(hire) 또는 경력 시작일(career). N년 이상 = 그 날짜가 오늘에서 N년 전이거나 그 전."""
    day = HIRE_BASIS[block.get("basis") or "hire"]
    out = []
    period = block.get("period")
    if period and period["kind"] == "recent_years":
        out.append(f"{day} >= date() - duration({{years: {params.add(period['value'])}}})")
    elif period:
        if period.get("from"):
            out.append(f"{day} >= date({params.add(period['from'])})")
        if period.get("to"):
            out.append(f"{day} <= date({params.add(period['to'])})")
    if block.get("min_years") is not None:
        out.append(f"{day} <= date() - duration({{years: {params.add(block['min_years'])}}})")
    if block.get("max_years") is not None:
        out.append(f"{day} >= date() - duration({{years: {params.add(block['max_years'])}}})")
    return " AND ".join(out) or "true"


BLOCKS = {
    "participation": participation,
    "has_skill": has_skill,
    "worked_with": worked_with,
    "program_all_stages": program_all_stages,
    "pre_hire": pre_hire,
    "person": person,
    "hire_period": hire_period,
}

# 블록 종류별로 받는 칸 (docs/condition_block_format.md 4절). 모르는 칸은 조건이 빠진 채 실행되지 않게 멈춘다.
FIELDS = {
    "participation": {"project", "program", "client", "domain", "role", "tech", "period",
                      "min_count", "min_years", "max_years"},
    "has_skill": {"tech", "min_proficiency", "max_proficiency", "min_project_count", "max_project_count"},
    "worked_with": {"person", "min_shared_projects"},
    "program_all_stages": {"program"},
    "pre_hire": {"client", "domain", "role", "tech", "period"},
    "person": {"person"},
    "hire_period": {"basis", "period", "min_years", "max_years"},
}
COMMON_FIELDS = {"type", "negate"}


# ---------------------------------------------------------------- 조합과 답 모양

def block_condition(block, params):
    build = BLOCKS.get(block["type"])
    if build is None:
        raise NotImplementedError(f"아직 만들지 않은 블록: {block['type']}")
    unknown = set(block) - COMMON_FIELDS - FIELDS[block["type"]]
    if unknown:
        raise ValueError(f"{block['type']} 블록에 모르는 칸: {sorted(unknown)}")
    condition = build(block, params)
    return f"NOT ({condition})" if block.get("negate") else f"({condition})"


RETURNS = {
    "find": "RETURN p.id AS id, p.name AS name ORDER BY id",
    "count": "RETURN count(p) AS count",
}


def build_cypher(query):
    """조건 블록 결과 → (cypher, params). fallback이 있는 질문은 Text2Cypher 몫이라 받지 않는다."""
    if query.get("fallback"):
        raise ValueError(f"fallback 질문은 Text2Cypher로 처리한다: {query['fallback']}")
    shape = query["answer_shape"]["type"]
    if shape not in RETURNS:
        raise NotImplementedError(f"아직 만들지 않은 답 모양: {shape}")
    params = Params()
    conditions = [block_condition(b, params) for b in query["blocks"]]
    lines = ["MATCH (p:Person)"]
    if conditions:
        lines.append("WHERE " + "\n  AND ".join(conditions))
    lines.append(RETURNS[shape])
    return "\n".join(lines), params.values
