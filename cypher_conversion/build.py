"""조건 블록 JSON을 Cypher와 파라미터로 바꾼다 (이슈 #6).

입력 형식: docs/condition_block_format.md. 값은 모두 질의 정규화를 마친 `status: confirmed`여야 한다.
그래프 이름: graph_load_standard.md (PARTICIPATED_IN, PRE_HIRE_SERVED, FOR_CLIENT, IN_DOMAIN, IN_PROGRAM).

    MATCH (p:Person)
    WHERE <블록 1> AND NOT (<블록 2>) ...
    RETURN ...

블록 하나는 사람 p에 대한 조건식 하나가 된다. 값은 문장에 넣지 않고 모두 $파라미터로 넘긴다.
오늘 날짜는 $today로 받는다. 정답을 만든 기준일(n_data 2026-12-01)로 고정해 비교할 수 있게 하기 위해서다.
"""
import math
import re
from datetime import date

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
    # 문자열 "ABC"는 p.id IN 'ABC'가 되어 실행 중에 타입 오류가 난다
    if not isinstance(value["codes"], list) or not all(isinstance(c, str) and c for c in value["codes"]):
        raise ValueError(f"codes는 비어 있지 않은 문자열 목록이어야 한다: {value['codes']!r}")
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


# 이력 기간에 빈 값이 올 수 있다.
# - 종료일이 없으면 진행 중으로 보고 오늘까지 친다.
# - 시작일이 없으면 기간을 알 수 없어 기간 합에서 빼고, 시작일이 필요한 비교("~까지")에서는 맞지 않는 것으로 본다.
# - 날짜가 둘 다 없는 이력(개월 수만 있음)은 날짜 조건에도 맞지 않는 것으로 본다.
# - 종료 예정일이 오늘 뒤인 이력은 기간 겹침에는 예정일을 쓰고, 기간 합은 오늘까지만 센다.
TODAY = "date($today)"
END = f"coalesce(r.end, {TODAY})"
HAS_START = "r.start IS NOT NULL"
HAS_DATE = "(r.start IS NOT NULL OR r.end IS NOT NULL)"
STARTED = f"{HAS_START} AND r.start <= {TODAY}"  # 기간 합에 넣을 줄. 아직 시작 안 한 예정 이력은 뺀다
SPAN = f"[r.start, CASE WHEN {END} > {TODAY} THEN {TODAY} ELSE {END} END]"


def months(years):
    """연수를 개월 수로 (반올림). 1.5년 = 18개월."""
    return round(years * 12)


def ago(years, params):
    """오늘에서 N년 전 (달력 기준, 소수 연수는 개월로)."""
    return f"{TODAY} - duration({{months: {params.add(months(years))}}})"


# 화면 기간 필터(kind filter, #184). 질문 정규화는 안 만들고 에이전트가 기간별 결과를 만들 때만 넣는다.
# 사내 이력은 프로젝트 날짜를 먼저 보고, 참여 날짜가 있는 사람은 참여 날짜도 겹쳐야 한다. 날짜가 없는 쪽은 안 본다.
# 둘 다 없으면 뺀다. 시작일만 있으면 기준일까지 진행 중, 끝 날짜만 있으면 끝 날짜가 기간 안이어야 한다.
# Text2Cypher 프롬프트(prompts/text2cypher_system.md)의 기간 필터 예시와 글자까지 같게 둔다. {since}, {until}은 기간 파라미터
FILTER_SPAN = ("({start} IS NULL AND {end} IS NULL"
               " OR ({start} IS NOT NULL AND coalesce({end}, date($today)) >= date({since}) AND {start} <= date({until}))"
               " OR ({start} IS NULL AND date({since}) <= {end} <= date({until})))")
FILTER_IN_HOUSE = ("(pj.start IS NOT NULL OR pj.end IS NOT NULL OR r.start IS NOT NULL OR r.end IS NOT NULL)"
                   " AND " + FILTER_SPAN.format(start="pj.start", end="pj.end", since="{since}", until="{until}") +
                   " AND " + FILTER_SPAN.format(start="r.start", end="r.end", since="{since}", until="{until}"))


def period_conditions(period, params, in_house=True):
    """이력 선 r의 기간이 주어진 기간과 하루라도 겹치는지 (2026-11-16 결정).
    current는 기준일에 진행 중인 줄: 시작일 ≤ 기준일 < 종료일 (#99). planned 표시가 아니라 날짜로 본다.
    종료일이 없는 줄은 위 규칙대로 진행 중으로 본다.
    filter는 화면 기간 필터(#184). in_house면 사내 이력(프로젝트 pj가 있음), 아니면 입사 전 이력이라 range와 같게 본다."""
    if period["kind"] == "filter" and in_house:
        return [FILTER_IN_HOUSE.format(since=params.add(period["from"]), until=params.add(period["to"]))]
    if period["kind"] == "current":
        return [HAS_START, f"r.start <= {TODAY}", f"(r.end IS NULL OR r.end > {TODAY})"]
    if period["kind"] == "recent_years":
        return [HAS_DATE, f"{END} >= {ago(period['value'], params)}"]
    out = []
    if period.get("from"):
        out += [HAS_DATE, f"{END} >= date({params.add(period['from'])})"]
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
    """(p)-[r:PRE_HIRE_SERVED]->(c:Client) 한 줄에 대한 조건. 사내 프로젝트, 사업 조건이 있으면 맞을 수 없다.
    진행 중(current)도 사내 참여만 보므로 입사 전 이력은 세지 않는다 (#99)."""
    if block.get("project") or block.get("program") or (block.get("period") or {}).get("kind") == "current":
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
        out += period_conditions(block["period"], params, in_house=False)
    return out


IN_HOUSE ="(p)-[r:PARTICIPATED_IN]->(pj:Project)"
PRE_HIRE = "(p)-[r:PRE_HIRE_SERVED]->(c:Client)"


def where(conditions):
    return f" WHERE {' AND '.join(conditions)}" if conditions else ""


def project_count(in_house, pre):
    """사내 프로젝트 수 + 입사 전 이력 줄 수. pre가 None이면 입사 전 이력은 세지 않는다."""
    out = f"size(COLLECT {{ MATCH {IN_HOUSE}{where(in_house)} RETURN DISTINCT pj.id }})"
    if pre is not None:
        out += f" + COUNT {{ MATCH {PRE_HIRE}{where(pre)} }}"
    return out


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


def participation(block, params, pre_hire_too=False, started=False):
    """사내 이력이 하나 이상 있어야 맞는다. pre_hire_too면 입사 전 이력만 있어도 맞는다 (재는 질문의 기준 블록, #150).
    started면 그 입사 전 이력은 기간 합에 드는 줄(시작한 이력)이어야 한다 (기간을 재는 질문)."""
    in_house = in_house_conditions(block, params)
    counted = block.get("min_count") is not None
    timed = block.get("min_years") is not None or block.get("max_years") is not None
    pre = pre_hire_conditions(block, params) if counted or timed or pre_hire_too else None

    exists = f"EXISTS {{ MATCH {IN_HOUSE}{where(in_house)} }}"
    if pre_hire_too and pre is not None:
        exists = f"({exists} OR EXISTS {{ MATCH {PRE_HIRE}{where([*pre, STARTED] if started else pre)} }})"
    out = [exists]

    if counted:
        # 프로젝트 수: 사내 프로젝트 + 입사 전 이력 줄 (입사 전은 코드가 없지만 한 줄이 프로젝트 하나, 2026-11-23 합의)
        out.append(f"{project_count(in_house, pre)} >= {params.add(block['min_count'])}")

    if timed:
        # 기간 합: 겹친 기간은 한 번만, 입사 전 이력 포함, 1년 = 365일 (4-1, 2026-11-16 결정). 한 번만 계산해 d로 비교한다
        limits = []
        if block.get("min_years") is not None:
            limits.append(f"d >= {params.add(block['min_years'] * DAYS_PER_YEAR)}")
        if block.get("max_years") is not None:
            limits.append(f"d <= {params.add(block['max_years'] * DAYS_PER_YEAR)}")
        days = merged_days(f"({intervals_expr(in_house, pre)})")
        out.append(f"all(d IN [{days}] WHERE {' AND '.join(limits)})")
    return " AND ".join(out)


# ---------------------------------------------------------------- 나머지 블록

PROFICIENCY_RANK = {"상": 3, "중": 2, "하": 1}


def skill_edge_conditions(block, params, *first):
    """기술 보유 선 h 하나에 거는 숙련도, 프로젝트 수 조건 (앞에 first 조건을 붙여 WHERE 뒤 문장으로)."""
    return " AND ".join([*first, *skill_edge(block, params)]) or "true"


def skill_edge(block, params):
    edge = []
    if block.get("min_proficiency"):
        edge.append(f"h.proficiency_rank >= {params.add(PROFICIENCY_RANK[block['min_proficiency']])}")
    if block.get("max_proficiency"):
        edge.append(f"h.proficiency_rank <= {params.add(PROFICIENCY_RANK[block['max_proficiency']])}")
    if block.get("min_project_count") is not None:
        edge.append(f"h.project_count >= {params.add(block['min_project_count'])}")
    if block.get("max_project_count") is not None:
        edge.append(f"h.project_count <= {params.add(block['max_project_count'])}")
    return edge


def has_skill(block, params):
    """보유 기술 선 HAS_SKILL. 숙련도, 프로젝트 수 조건은 그 기술 선 하나에 함께 건다."""
    edge = skill_edge(block, params)

    def skill(param):
        return f"EXISTS {{ MATCH (p)-[h:HAS_SKILL]->(s:Skill){where([f's.id IN {param}', *edge])} }}"

    if not block.get("tech"):
        return f"EXISTS {{ MATCH (p)-[h:HAS_SKILL]->(s:Skill){where(edge)} }}"
    return " AND ".join(value_list(block["tech"], skill, params))


WORK_PLACES = ("project", "program", "client", "domain", "tech")  # 같이 일한 곳 (#144). tech는 찾는 사람이 그 프로젝트에서 쓴 기술


def shared_scope(block, params):
    """같이 한 프로젝트(w.project_ids) 중 같이 일한 곳 조건에 맞는 프로젝트의 조건. 곳 조건이 없으면 빈 목록.
    참여 블록과 같은 조건 함수를 쓴다 (프로젝트 한 줄이 모든 칸에 맞아야 한다)."""
    return in_house_conditions({k: block[k] for k in WORK_PLACES if block.get(k)}, params)


# 찾는 사람의 참여 선 r과 상대 o의 같은 프로젝트 참여 선 r2가 하루라도 겹친다. WORKED_WITH 적재 기준과 같다
# (graph_load/rules.py worked_with, 시작일·종료일이 다 있는 선만). 같은 프로젝트에 다시 투입된 기간은 같이 일한 게 아니다 (#161)
# 적재기는 max(시작일) <= min(종료일)로 보니, 시작일이 종료일보다 늦은 선은 겹친 것으로 보지 않는다
OVERLAP = "r.start <= r.end AND r2.start <= r2.end AND r.start <= r2.end AND r2.start <= r.end"
OVERLAPPING = f"EXISTS {{ MATCH (o)-[r2:PARTICIPATED_IN]->(pj) WHERE {OVERLAP} }}"


def shared_count(scope):
    """같이 한 프로젝트 수. 곳 조건이 있으면 그 곳의 프로젝트만 센다.
    기술 조건은 찾는 사람의 참여 선(r)을 봐서 선부터 잇는다. 그 선은 상대와 기간이 겹친 선이어야 한다 (#161).
    같은 프로젝트에 두 번 참여하면 선이 둘이라 프로젝트 코드로 센다."""
    if not scope:
        return "w.shared_project_count"
    return (f"size(COLLECT {{ MATCH (p)-[r:PARTICIPATED_IN]->(pj:Project) WHERE pj.id IN w.project_ids "
            f"AND {' AND '.join(scope)} AND {OVERLAPPING} RETURN DISTINCT pj.id }})")


def partner_conditions(block, params):
    """WORKED_WITH 선 w와 상대 o에 대한 조건. "OO님이랑 하이닉스에서 같이 일한"은 같이 한 하이닉스 프로젝트가 하나 이상."""
    conditions = [f"o.id IN {params.add(codes(block['person']))}"]
    scope = shared_scope(block, params)
    minimum = block.get("min_shared_projects")
    if scope and not minimum:  # 곳이 있으면 그 곳 프로젝트가 하나 이상. 최소 횟수 0이어도 곳 조건이 빠지지 않게 (#144)
        conditions.append(f"{shared_count(scope)} >= 1")
    elif minimum is not None:
        conditions.append(f"{shared_count(scope)} >= {params.add(minimum)}")
    return conditions


def worked_with(block, params):
    """함께 일함 선 WORKED_WITH. 한 방향으로만 적재돼 있어 방향 없이 찾는다."""
    return f"EXISTS {{ MATCH (p)-[w:WORKED_WITH]-(o:Person){where(partner_conditions(block, params))} }}"


def program_all_stages(block, params):
    """사업에 속한 프로젝트 중 이 사람이 빠진 것이 하나도 없다. 프로젝트가 하나도 없는 사업에는 아무도 맞지 않는다."""
    staged = "EXISTS { MATCH (:Project)-[:IN_PROGRAM]->(g) }"
    missing = "EXISTS { MATCH (pj:Project)-[:IN_PROGRAM]->(g) WHERE NOT (p)-[:PARTICIPATED_IN]->(pj) }"
    return (f"EXISTS {{ MATCH (g:Program) WHERE g.id IN {params.add(codes(block['program']))} "
            f"AND {staged} AND NOT {missing} }}")


def pre_hire(block, params):
    """입사 전 이력 선 PRE_HIRE_SERVED 하나에서 모든 칸이 함께 맞는다."""
    conditions = pre_hire_conditions(block, params)
    if conditions is None:  # 사내 프로젝트, 사업 조건은 입사 전 이력에 걸 수 없다. 조건을 빼고 실행하지 않는다
        raise ValueError(f"입사 전 이력 블록에 사내 프로젝트, 사업 조건이 있다: {block}")
    return f"EXISTS {{ MATCH {PRE_HIRE}{where(conditions)} }}"


def person(block, params):
    return f"p.id IN {params.add(codes(block['person']))}"


HIRE_BASIS = {"hire": "p.ax_start_year", "career": "p.start_year"}


def hire_period(block, params):
    """입사일(hire) 또는 경력 시작일(career). N년 이상 = 그 날짜가 오늘에서 N년 전이거나 그 전.

    날짜가 없는 사람은 조건에 맞지 않는 것으로 본다. NOT이면 ("연차 20년 넘는 사람 제외") 남는다.
    연수는 달력 기준이고 소수면 개월로 바꾼다 (1.5년 = 18개월). 경력 기간 합(1년 = 365일)과는 다른 기준이다.
    """
    day = HIRE_BASIS[block.get("basis") or "hire"]
    out = [f"{day} IS NOT NULL"]
    period = block.get("period")
    if period and period["kind"] == "recent_years":
        out.append(f"{day} >= {ago(period['value'], params)}")
    elif period:
        if period.get("from"):
            out.append(f"{day} >= date({params.add(period['from'])})")
        if period.get("to"):
            out.append(f"{day} <= date({params.add(period['to'])})")
    if block.get("min_years") is not None:
        out.append(f"{day} <= {ago(block['min_years'], params)}")
    if block.get("max_years") is not None:
        out.append(f"{day} >= {ago(block['max_years'], params)}")
    return " AND ".join(out)


SIDES = ("left", "right")
METRICS = {"days", "count"}


def side_size(side, metric, params):
    """비교 블록 한쪽의 크기. days는 min_years, count는 min_count와 같은 기준이다 (입사 전 이력 포함, 겹친 기간은 한 번).
    그 쪽 이력이 없으면 0이다."""
    in_house, pre = in_house_conditions(side, params), pre_hire_conditions(side, params)
    if metric == "count":
        return project_count(in_house, pre)
    return merged_days(f"({intervals_expr(in_house, pre)})")


def compare(block, params):
    """한 사람의 두 경험 비교 (#129). left가 right보다 큰 사람이다. 같으면 빠지고, right 이력이 없으면 0으로 센다."""
    left, right = (side_size(block[side], block["metric"], params) for side in SIDES)
    return f"{left} > {right}"


BLOCKS = {
    "participation": participation,
    "has_skill": has_skill,
    "worked_with": worked_with,
    "program_all_stages": program_all_stages,
    "pre_hire": pre_hire,
    "person": person,
    "hire_period": hire_period,
    "compare": compare,
}

# 블록 종류별로 받는 칸 (docs/condition_block_format.md 4절). 모르는 칸은 조건이 빠진 채 실행되지 않게 멈춘다.
FIELDS = {
    "participation": {"project", "program", "client", "domain", "role", "tech", "period",
                      "min_count", "min_years", "max_years"},
    "has_skill": {"tech", "min_proficiency", "max_proficiency", "min_project_count", "max_project_count"},
    "worked_with": {"person", "min_shared_projects", *WORK_PLACES},
    "program_all_stages": {"program"},
    "pre_hire": {"client", "domain", "role", "tech", "period"},
    "person": {"person"},
    "hire_period": {"basis", "period", "min_years", "max_years"},
    "compare": {"left", "right", "metric"},
}
COMMON_FIELDS = {"type", "negate", "or_group"}
REQUIRED = {"worked_with": {"person"}, "program_all_stages": {"program"}, "person": {"person"},
            "compare": {"left", "right", "metric"}}
SIDE_FIELDS = {"project", "program", "client", "domain", "role", "tech", "period"}  # 비교 블록 한쪽. 참여 블록의 조건 칸

ONE_VALUE = {"project", "program", "person"}           # 값 객체 하나
VALUE_LIST = {"client", "domain", "role", "tech"}      # {"match", "values"}
NUMBERS = {"min_count", "min_years", "max_years", "min_project_count", "max_project_count", "min_shared_projects"}
CHOICES = {"min_proficiency": set(PROFICIENCY_RANK), "max_proficiency": set(PROFICIENCY_RANK), "basis": set(HIRE_BASIS),
           "metric": METRICS}
PERIOD_KINDS = {"recent_years", "range", "current", "filter"}
CURRENT_BLOCKS = {"participation"}  # 진행 중은 사내 참여만. 입사 전 이력, 입사 시기에는 필요 없다 (#88)
# 연수가 너무 크면 Neo4j duration 범위를 넘어 실행 중에 오류가 난다. top_n.n은 그대로 LIMIT이 된다
YEARS = {"min_years", "max_years"}
MAX_YEARS = 100
MAX_TOP_N = 1000


def one_of(x, options):
    return isinstance(x, str) and x in options


def is_number(x):
    """inf는 months()의 round에서 OverflowError, nan은 크기 비교가 늘 False라 검사를 지나가므로 막는다."""
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def is_date(x):
    """YYYY-MM-DD 형식의 있는 날짜인지. "2024", "작년", "2024-02-30"은 Neo4j date()에서 실행 중에 터지므로 미리 막는다."""
    if not isinstance(x, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", x):
        return False
    try:
        date.fromisoformat(x)
    except ValueError:
        return False
    return True


def check_value(name, value):
    if not isinstance(value, dict):
        raise ValueError(f"{name}의 값 모양이 아니다: {value!r}")
    codes(value)


def check_period(period):
    if not isinstance(period, dict) or not one_of(period.get("kind"), PERIOD_KINDS):
        raise ValueError(f"기간 kind는 {sorted(PERIOD_KINDS)} 중 하나여야 한다: {period!r}")
    if period["kind"] == "current" and set(period) != {"kind"}:
        raise ValueError(f"current 기간은 kind 말고 다른 칸이 없어야 한다: {period!r}")
    if period["kind"] == "filter" and (set(period) != {"kind", "from", "to"} or period["from"] is None or period["to"] is None):
        raise ValueError(f"filter 기간은 from, to가 다 있어야 한다: {period!r}")
    if period["kind"] == "recent_years" and not (is_number(period.get("value")) and 0 < period["value"] <= MAX_YEARS):
        raise ValueError(f"recent_years의 value는 0보다 크고 {MAX_YEARS} 이하인 수여야 한다: {period!r}")
    for key in ("from", "to"):
        if period.get(key) is not None and not is_date(period[key]):
            raise ValueError(f"기간 {key}는 YYYY-MM-DD 날짜여야 한다: {period!r}")
    # YYYY-MM-DD는 글자 비교가 날짜 비교와 같다
    if period.get("from") is not None and period.get("to") is not None and period["from"] > period["to"]:
        raise ValueError(f"기간 from이 to보다 늦다: {period!r}")


def check_block(block):
    """블록 모양 검사. 잘못된 블록은 조건이 빠지거나 KeyError로 새지 않게 ValueError로 멈춘다."""
    if not isinstance(block, dict) or "type" not in block:
        raise ValueError(f"블록 종류(type)가 없다: {block!r}")
    kind = block["type"]
    if not one_of(kind, BLOCKS):
        raise ValueError(f"모르는 블록 종류: {kind!r}")
    unknown = set(block) - COMMON_FIELDS - FIELDS[kind]
    if unknown:
        raise ValueError(f"{kind} 블록에 모르는 칸: {sorted(unknown)}")
    missing = {f for f in REQUIRED.get(kind, ()) if not block.get(f)}
    if missing:
        raise ValueError(f"{kind} 블록에 꼭 있어야 하는 칸이 없다: {sorted(missing)}")
    # 문자열 "false"는 참으로 읽혀 조건이 조용히 뒤집힌다
    if "negate" in block and not isinstance(block["negate"], bool):
        raise ValueError(f"negate는 true/false여야 한다: {block['negate']!r}")
    group = block.get("or_group")
    if group is not None and (not isinstance(group, int) or isinstance(group, bool) or group < 1):
        raise ValueError(f"or_group은 1 이상의 정수여야 한다: {group!r}")
    for name, field in block.items():
        if field is None or name in COMMON_FIELDS:
            continue
        if name in ONE_VALUE:
            check_value(name, field)
        elif name in VALUE_LIST:
            if (not isinstance(field, dict) or not one_of(field.get("match", "any"), ("any", "all"))
                    or not isinstance(field.get("values"), list) or not field["values"]):
                raise ValueError(f"{name}은 match(any/all)와 값이 하나 이상인 values가 있어야 한다: {field!r}")
            for value in field["values"]:
                check_value(name, value)
        elif name in NUMBERS:
            if not is_number(field) or field < 0:
                raise ValueError(f"{name}은 0 이상의 수여야 한다: {field!r}")
            if name in YEARS and field > MAX_YEARS:
                raise ValueError(f"{name}은 {MAX_YEARS} 이하여야 한다: {field!r}")
        elif name in CHOICES:
            if not one_of(field, CHOICES[name]):
                raise ValueError(f"{name}은 {sorted(CHOICES[name])} 중 하나여야 한다: {field!r}")
        elif name in SIDES:
            check_side(name, field)
        elif name == "period":
            check_period(field)
            if field["kind"] == "current" and kind not in CURRENT_BLOCKS:
                raise ValueError(f"current 기간은 {sorted(CURRENT_BLOCKS)} 블록에서만 쓴다: {kind}")
    check_ranges(block)


def check_side(name, side):
    """비교 블록 한쪽. 참여 블록의 조건 칸만 받고, 비어 있으면 이력 전체를 비교하게 되어 멈춘다."""
    if not isinstance(side, dict) or not any(v is not None for v in side.values()):
        raise ValueError(f"compare {name}에 조건이 하나 이상 있어야 한다: {side!r}")
    unknown = set(side) - SIDE_FIELDS
    if unknown:
        raise ValueError(f"compare {name}에 모르는 칸: {sorted(unknown)}")
    try:
        check_block({"type": "participation", **side})
    except ValueError as e:
        raise ValueError(f"compare {name}: {e}") from None
    period = side.get("period") or {}
    if period.get("kind") == "range" and period.get("from") is None and period.get("to") is None:
        raise ValueError(f"compare {name}의 range 기간에 from이나 to가 있어야 한다 (없으면 이력 전체를 잰다): {period!r}")


# 아래가 위보다 크면 조용히 0명이 나와 "해당자 없음"과 구분되지 않는다
RANGES = [("min_years", "max_years"), ("min_project_count", "max_project_count")]


def check_ranges(block):
    for lo, hi in RANGES:
        if block.get(lo) is not None and block.get(hi) is not None and block[lo] > block[hi]:
            raise ValueError(f"{lo}가 {hi}보다 크다: {block!r}")
    lo, hi = block.get("min_proficiency"), block.get("max_proficiency")
    if lo is not None and hi is not None and PROFICIENCY_RANK[lo] > PROFICIENCY_RANK[hi]:
        raise ValueError(f"min_proficiency가 max_proficiency보다 높다: {block!r}")


def check_shape(query):
    shape = query.get("answer_shape")
    if not isinstance(shape, dict) or not one_of(shape.get("type"), SHAPES):
        raise ValueError(f"모르는 결과 형태: {shape!r}")
    kind = shape["type"]
    if kind == "group_count" and not one_of(shape.get("by"), GROUP_KEYS):
        raise ValueError(f"group_count의 by는 {sorted(GROUP_KEYS)} 중 하나여야 한다: {shape.get('by')!r}")
    if kind == "top_n":
        n = shape.get("n")
        if not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= MAX_TOP_N:
            raise ValueError(f"top_n의 n은 1 이상 {MAX_TOP_N} 이하의 정수여야 한다: {n!r}")
        if shape.get("by") is not None and not one_of(shape["by"], MEASURES):
            raise ValueError(f"top_n의 by는 {MEASURES} 중 하나여야 한다: {shape['by']!r}")
    if kind == "aggregate" and (shape.get("field") != "days" or not one_of(shape.get("func"), AGGREGATES)):
        raise ValueError(f"모르는 계산: {shape}")


ANYONE = {"min_count": 1, "min_project_count": 1, "min_years": 0}  # 이 값까지는 이력이 하나라도 있으면 다 맞아 조건이 아니다
OPEN_BLOCKS = {"participation", "has_skill", "hire_period"}  # 칸이 비면 거의 모든 사람이 맞는 블록. 입사 전 이력은 있는지만으로도 조건이다


def narrows(block):
    """사람을 좁히는 블록인지. 부정("프로젝트 이력이 없는 사람")은 칸이 비어도 조건이다."""
    if block.get("negate") or block["type"] not in OPEN_BLOCKS:
        return True
    fields = {k: v for k, v in block.items() if k not in COMMON_FIELDS and k != "basis"}  # basis는 입사일·경력 중 무엇을 볼지일 뿐
    period = fields.get("period") or {}
    if period.get("kind") in ("range", "filter") and not period.get("from") and not period.get("to"):
        fields.pop("period")
    return any(v is not None and not (k in ANYONE and isinstance(v, (int, float)) and v <= ANYONE[k]) for k, v in fields.items())


def unconditional(query):
    """조건이 없어 거의 모든 사람이 나오는 사람 찾기인지 (#209). 인원 세기, 순위처럼 답이 정해지는 모양은 아니다.
    "또는" 묶음은 하나라도 비면 모두 맞으므로 묶음 전체를 조건으로 치지 않는다."""
    if query.get("fallback") or query["answer_shape"]["type"] != "find":
        return False
    groups = or_groups(query["blocks"]).values()
    return not any(map(narrows, and_blocks(query["blocks"]))) and not any(all(map(narrows, g)) for g in groups)


def check_query(query):
    if not isinstance(query, dict):
        raise ValueError(f"조건 블록 결과가 아니다: {query!r}")
    if query.get("fallback"):
        raise ValueError(f"fallback 질문은 Text2Cypher로 처리한다: {query['fallback']}")
    if not isinstance(query.get("blocks"), list):
        raise ValueError(f"blocks 목록이 없다: {query.get('blocks')!r}")
    for b in query["blocks"]:
        check_block(b)
    check_shape(query)
    # 재는 블록(anchor)이 "또는" 묶음에 들면, 묶음의 다른 블록으로 답이 된 사람도 그 블록 기준으로 잰다
    if query["answer_shape"]["type"] in MEASURED_SHAPES and or_groups(query["blocks"]):
        raise ValueError(f"\"또는\" 묶음이 있는 {query['answer_shape']['type']} 질문은 Text2Cypher로 처리한다")
    if unconditional(query):
        raise ValueError(f"조건이 없는 사람 찾기는 거의 모든 사람이 나와 검색하지 않는다: {query['blocks']!r}")


# ---------------------------------------------------------------- 조합과 결과 형태
#
# 블록끼리는 AND다. or_group 번호가 같은 블록끼리만 OR로 묶는다 (#142).
# "SKT 해본 사람 중에 PM이나 자바" → SKT(번호 없음), PM(1), 자바(1) → SKT AND (PM OR 자바)
# 번호가 같은 블록이 하나뿐이면 묶을 게 없어 AND로 본다.

MEASURED_SHAPES = {"top_n", "group_count", "aggregate"}


def or_groups(blocks):
    """{or_group 번호: 블록 목록}. 블록이 둘 이상인 묶음만."""
    groups = {}
    for b in blocks:
        if b.get("or_group") is not None:
            groups.setdefault(b["or_group"], []).append(b)
    return {k: g for k, g in groups.items() if len(g) > 1}


def and_blocks(blocks):
    """답인 사람 모두에게 맞는 블록. "또는" 묶음에 든 블록은 뺀다."""
    grouped = or_groups(blocks)
    return [b for b in blocks if b.get("or_group") not in grouped]


def block_condition(block, params, measured=False, started=False):
    """블록 하나 → 조건식. 블록 검사는 build_cypher의 check_query가 먼저 한다.
    measured는 재는 질문의 기준 참여 블록 (measured_anchor). 입사 전 이력만 있는 사람도 후보에 든다.
    started는 기간을 재는 질문 (measures_days). 그때 입사 전 이력은 시작한 것만 본다."""
    if measured:
        condition = participation(block, params, pre_hire_too=True, started=started)
    else:
        condition = BLOCKS[block["type"]](block, params)
    return f"NOT ({condition})" if block.get("negate") else f"({condition})"


def measured_anchor(query):
    """순위, 항목별 세기, 평균에서 재는 기준 참여 블록. 재는 값에 입사 전 이력이 들어가므로(2026-11-23 합의)
    입사 전 이력만 있는 사람도 후보로 둔다 (#150). 일반 검색의 참여 블록은 지금처럼 사내 이력이 있어야 한다.
    협업 횟수 순위는 함께 일함 선을 재고 참여 블록은 거르기만 하니 예외로 두지 않는다."""
    shape = query["answer_shape"]
    if shape["type"] not in MEASURED_SHAPES:
        return None
    if shape["type"] == "top_n" and shape.get("by") == "shared_project_count":
        return None
    b = anchor(query)
    return b if b is not None and b["type"] == "participation" else None


def measures_days(query):
    """기간을 재는 질문 (기간 순위, 평균·합). 기간 합에는 시작한 이력만 들어가서, 시작일이 없거나 아직 시작 안 한
    입사 전 이력만 있는 사람은 0일로 끼지 않게 후보에서 뺀다. 근거에서도 그 입사 전 이력은 그리지 않는다."""
    shape = query["answer_shape"]
    return shape["type"] == "aggregate" or (shape["type"] == "top_n" and shape.get("by") == "days")


def combined_conditions(blocks, params, measured=None, started=False):
    """블록 순서대로 조건식 목록. "또는" 묶음은 처음 나온 자리에 OR로 묶은 식 하나로 들어간다."""
    grouped, out, done = or_groups(blocks), [], set()
    for b in blocks:
        group = b.get("or_group")
        if group not in grouped:
            out.append(block_condition(b, params, measured=b is measured, started=started))
        elif group not in done:
            done.add(group)
            out.append("(" + " OR ".join(block_condition(g, params) for g in grouped[group]) + ")")
    return out


# ---------------------------------------------------------------- 결과 형태
#
# group_count, top_n, aggregate는 "무엇을 재는지"가 필요하다. 첫 번째 블록(NOT 아닌 참여 또는 기술 보유)의
# 조건에 맞는 이력 줄을 잰다. 예: "SKT 참여자 역할별" → SKT 프로젝트에서 맡은 역할, "자바 제일 오래" → 자바를 쓴 이력 기간.
# 그런 블록이 없으면 그 사람의 이력 전체를 잰다.

def tech_codes(block):
    return sorted({c for v in block["tech"]["values"] for c in codes(v)})


def anchor(query):
    """재는 기준 블록. 없으면 None."""
    for b in query["blocks"]:
        if b.get("negate"):
            continue
        if b["type"] == "participation" or (b["type"] == "has_skill" and b.get("tech")):
            return b
    return None


def shared_matches(block, params):
    """함께 일함 블록에 맞는 상대와 같이 한 프로젝트의 찾는 사람 참여 선 r, 프로젝트 pj를 잇는 MATCH (#162).
    상대는 블록 조건(같이 일한 곳, 최소 횟수)을 다 채운 사람만이고, 선은 그 곳에 맞고 상대와 기간이 겹친 것만 (#161).
    동명이인 후보 둘 중 최소 횟수를 못 채운 쪽과 같이 한 프로젝트는 넣지 않는다.
    같이 한 프로젝트는 사내 프로젝트라 입사 전 이력은 없다. 상대가 여럿이면 같은 선이 여러 번 나온다."""
    lines = [*shared_scope(block, params), "pj.id IN w.project_ids", OVERLAPPING]
    return (f"MATCH (p)-[w:WORKED_WITH]-(o:Person){where(partner_conditions(block, params))} "
            f"MATCH {IN_HOUSE}{where(lines)}")


def shared_partners(query):
    """항목별 세기에서 같이 한 프로젝트로 셀 함께 일함 블록들. 빈 목록이면 기준 블록이나 전체 이력으로 센다.
    참여, 기술 보유 기준 블록이 있으면 그쪽을 센다. 함께 일함 블록이 여럿이면 블록마다 센 값을 합친다
    ("민수와 A, B 사업에서 모두 같이 일한 사람 사업별"은 A, B 둘 다).
    입사 전 이력 블록이 있으면 입사 전 이력도 세야 해서 같이 한 프로젝트(사내)로 좁히지 않고 전과 같이 전체 이력을 센다.
    사업별은 입사 전 이력에 사업이 없어 그대로 같이 한 프로젝트에서 센다."""
    shape = query["answer_shape"]
    if anchor(query) is not None or shape["type"] != "group_count":
        return []
    if shape["by"] != "program" and any(b["type"] == "pre_hire" and not b.get("negate") for b in query["blocks"]):
        return []
    return [w for w in query["blocks"] if w["type"] == "worked_with" and not w.get("negate")]


def field_codes(field):
    """값 하나 또는 값 목록 칸의 코드 전체."""
    return sorted({c for v in field["values"] for c in codes(v)}) if "values" in field else codes(field)


def measured_rows(query, params):
    """(사내 이력 조건, 입사 전 이력 조건 또는 None). 입사 전 이력도 함께 잰다 (2026-11-23 합의).
    순위, 평균은 기준 블록이 없으면 그 사람 전체 이력을 잰다. "홍길동이랑 같이 일한 사람 중 프로젝트 제일 많이 한 3명"은
    같이 일한 사람 중에서 전체 프로젝트 수로 매긴다 (같이 한 수로 매기는 건 by: shared_project_count).
    항목별 세기의 함께 일함 기준은 group_count가 shared_partners, shared_matches로 센다 (#162)."""
    b = anchor(query)
    if b is None:
        return [], []
    if b["type"] == "participation":
        return in_house_conditions(b, params), pre_hire_conditions(b, params)
    # 기술 보유: 그 기술을 쓴 이력. 보유 선의 project_count(숙련도 기준)와 같은 기준이다
    used = has_any("r.tech_ids")(params.add(tech_codes(b)))
    return [used], [used]


def intervals_expr(in_house, pre):
    """기간을 아는 이력 줄의 [시작일, 오늘까지 자른 종료일] 목록. pre가 None이면 입사 전 이력은 넣지 않는다."""
    out = f"COLLECT {{ MATCH {IN_HOUSE}{where([*in_house, STARTED])} RETURN {SPAN} }}"
    if pre is not None:
        out += f" + COLLECT {{ MATCH {PRE_HIRE}{where([*pre, STARTED])} RETURN {SPAN} }}"
    return out


MEASURES = ("project_count", "days", "shared_project_count")

LATEST = "reduce(m = null, x IN iv | CASE WHEN m IS NULL OR x[1] > m THEN x[1] ELSE m END)"


def measure(query, by, params):
    """사람마다 잴 값. (WITH 줄 목록, 값 이름 value, 둘째 정렬 기준 latest)."""
    if by == "shared_project_count":
        b = next((b for b in query["blocks"] if b["type"] == "worked_with" and not b.get("negate")), None)
        if b is None:
            raise ValueError("shared_project_count는 함께 일함 블록이 있어야 잴 수 있다")
        # 같이 일한 곳이 있으면 그 곳에서 같이 한 프로젝트만 센다 (#144)
        shared = (f"COLLECT {{ MATCH (p)-[w:WORKED_WITH]-(o:Person) WHERE o.id IN {params.add(codes(b['person']))} "
                  f"RETURN {shared_count(shared_scope(b, params))} }}")
        return [f"WITH p, reduce(m = 0, x IN {shared} | CASE WHEN x > m THEN x ELSE m END) AS value, null AS latest"]
    in_house, pre = measured_rows(query, params)
    lines = [f"WITH p, {intervals_expr(in_house, pre)} AS iv"]
    if by == "days":
        value = merged_days("iv")
    elif by == "project_count":
        value = project_count(in_house, pre)
    else:
        raise ValueError(f"모르는 기준: {by}")
    lines.append(f"WITH p, {value} AS value, {LATEST} AS latest")
    return lines


# by마다 (사내 이력 줄에서 값 꺼내기, 입사 전 이력 줄에서 값 꺼내기 또는 None, 이름을 찾을 노드)
GROUP_KEYS = {
    "role": ("UNWIND r.role_ids AS key", "UNWIND r.role_ids AS key", "Role"),
    "tech": ("UNWIND r.tech_ids AS key", "UNWIND r.tech_ids AS key", "Skill"),
    "client": ("MATCH (pj)-[:FOR_CLIENT]->(k0:Client) WITH k0.id AS key", "WITH c.id AS key", "Client"),
    # 입사 전 이력은 도메인이 속성이라 빈 값이 올 수 있다. 사내 쪽(MATCH)처럼 빼서 key가 null인 줄을 만들지 않는다
    "domain": ("MATCH (pj)-[:IN_DOMAIN]->(k0:Domain) WITH k0.id AS key",
               "WITH r.domain_id AS key WHERE key IS NOT NULL", "Domain"),
    "program": ("MATCH (pj)-[:IN_PROGRAM]->(k0:Program) WITH k0.id AS key", None, "Program"),  # 입사 전 이력엔 사업이 없다
}


def group_count(query, params):
    """기준 블록에 맞는 이력 줄(입사 전 포함)에서 by 값을 꺼내 값마다 사람 수를 센다. 한 사람이 여러 값에 들어갈 수 있다.

    기준 블록이 그 칸을 조건으로 가졌으면 ("Java나 Python 쓴 사람 기술별") 그 값들만 보여 준다.
    함께 일함 기준도 같이 일한 곳 칸으로 같다 ("홍길동이랑 Java나 Python으로 같이 일한 사람 기술별", #162).
    """
    by = query["answer_shape"]["by"]
    in_key, pre_key, label = GROUP_KEYS[by]
    b = anchor(query)
    if b is not None and b["type"] == "has_skill" and by == "tech":
        # 기술 보유 기준을 기술별로: 보유 선 조건(숙련도 등)에 맞는 그 기술들
        lines = [f"MATCH (p)-[h:HAS_SKILL]->(s:Skill) WHERE {skill_edge_conditions(b, params, 's.id IN ' + params.add(tech_codes(b)))}",
                 "WITH p, s.id AS key"]
        return lines + group_tail(label)
    if partners := shared_partners(query):
        # 기준 블록 없이 함께 일함만 있으면 같이 한 프로젝트의 참여 줄에서 센다 (#162).
        # "홍길동이랑 공공 프로젝트에서 같이 일한 사람 고객사별"은 그 사람의 전체 이력이 아니라 같이 한 공공 프로젝트에서.
        # 블록의 같이 일한 곳 칸으로 묶으면 그 블록에서 센 값은 그 칸의 값만
        branches = []
        for w in partners:
            branch = f"{shared_matches(w, params)} {in_key}"
            if w.get(by):
                branch += f" WITH key WHERE key IN {params.add(field_codes(w[by]))}"
            branches.append(f"{branch} RETURN key")
        return [f"CALL (p) {{ {' UNION '.join(branches)} }}"] + group_tail(label)
    keep = field_codes(b[by]) if b is not None and b["type"] == "participation" and b.get(by) else None
    # top_n, aggregate와 같은 이력 줄 (참여 기준이면 그 조건, 기술 보유 기준이면 그 기술을 쓴 이력)
    in_house, pre = measured_rows(query, params)
    keys = f"MATCH {IN_HOUSE}{where(in_house)} {in_key} RETURN key"
    if pre is not None and pre_key is not None:
        keys += f" UNION MATCH {PRE_HIRE}{where(pre)} {pre_key} RETURN key"
    lines = [f"CALL (p) {{ {keys} }}"]
    if keep is not None:
        lines.append(f"WITH p, key WHERE key IN {params.add(keep)}")
    return lines + group_tail(label)


def group_tail(label):
    """칸 이름은 group_id, group_name, count (프론트 안내 기준). 무엇으로 묶었는지는 answer_shape.by로 안다."""
    return ["WITH key, count(DISTINCT p) AS count",
            f"OPTIONAL MATCH (k:{label} {{id: key}})",
            "RETURN key AS group_id, k.name AS group_name, count ORDER BY count DESC, group_id"]


# 값이 큰 순, 같으면 최근에 한 사람 먼저, 그래도 같으면 사람 코드 순 (5절).
# 기간을 아는 이력이 없어 latest가 없으면 동점 중 맨 뒤 (Neo4j는 DESC에서 null을 맨 앞에 두므로 따로 건다).
TOP_ORDER = "value DESC, latest IS NULL, latest DESC, person_id"


def top_n(query, params):
    shape = query["answer_shape"]
    return measure(query, shape.get("by") or "project_count", params) + [
        f"RETURN p.id AS person_id, p.name AS person_name, value ORDER BY {TOP_ORDER} LIMIT {params.add(shape['n'])}"]


AGGREGATES = {"avg": "avg", "sum": "sum"}


def aggregate(query, params):
    """사람마다 잰 값(field)의 평균이나 합. 지금 field는 days(참여 기간 합, 4-1 기준)뿐이다."""
    shape = query["answer_shape"]
    # 대상이 없으면 avg는 null, sum은 0이 나온다. 둘 다 null로 맞춘다 ("해당자 없음"과 "합이 0"을 구분)
    value = f"{AGGREGATES[shape['func']]}(value)"
    return measure(query, "days", params) + [
        f"RETURN CASE WHEN count(p) = 0 THEN null ELSE {value} END AS value, count(p) AS people"]


SHAPES = {
    "find": lambda query, params: ["RETURN p.id AS person_id, p.name AS person_name ORDER BY person_id"],
    "count": lambda query, params: ["RETURN count(p) AS count"],
    "group_count": group_count,
    "top_n": top_n,
    "aggregate": aggregate,
}


def build_cypher(query, today=None):
    """조건 블록 결과 → (cypher, params). fallback이 있는 질문은 Text2Cypher 몫이라 받지 않는다.

    today는 오늘로 볼 날짜('YYYY-MM-DD' 또는 date). 없으면 실제 오늘. 쿼리에 날짜 계산이 있을 때만 넘긴다.

    모양이 잘못된 입력은 실행 전에 모두 ValueError로 멈춘다 (호출부는 ValueError 하나만 잡으면 된다).
    """
    check_query(query)
    shape = query["answer_shape"]["type"]
    params = Params()
    conditions = combined_conditions(query["blocks"], params, measured_anchor(query), measures_days(query))
    lines = ["MATCH (p:Person)"]
    if conditions:
        lines.append("WHERE " + "\n  AND ".join(conditions))
    lines += SHAPES[shape](query, params)
    cypher = "\n".join(lines)
    if "$today" in cypher:
        params.values["today"] = str(today or date.today())
    return cypher, params.values
