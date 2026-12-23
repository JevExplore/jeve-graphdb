"""ready 응답에 붙는 context, people, evidence, follow_ups (#77). 칸 뜻은 jeve-server docs/search-agent-api.md 2절."""
from collections import Counter

from neo4j.exceptions import ClientError

from cypher_conversion.build import WORK_PLACES, Params, and_blocks, codes, months, shared_matches
from cypher_conversion.evidence import empty, graph
from cypher_conversion.graph_format import as_date, nodes, ym
from cypher_conversion.run import run_cypher
from query_normalization.matching import value_objects
from text2cypher.answer import query_failure

TRUNCATED = "결과가 많아 관계 그래프는 일부만 보여 드려요."
TIMED_OUT = "관계 그래프를 불러오는 데 시간이 너무 오래 걸려 사람만 보여 드려요."
ROLE_QUESTION = "이 중 {} 역할을 맡은 사람"
SKILL_QUESTION = "이 중 {} 기술을 보유한 사람"
HISTORY_BLOCKS = {"participation", "pre_hire", "program_all_stages"}
NO_ROLE_QUESTION = {"role", "min_count", "min_years", "max_years"}  # 역할을 더하면 그대로거나 "PL로 5번 이상"처럼 너무 좁아지는 조건

# 프로젝트가 하나뿐인 사업은 단계가 없는 것으로 본다. {lines}는 그 사업의 참여 선 r, 프로젝트 pj, 단계 s를 잇는 MATCH
PROGRAM_WORK = """{lines}
RETURN p.id AS id, COLLECT {{ MATCH (o:Role) WHERE o.id IN r.role_ids RETURN o.name ORDER BY o.id }} AS roles,
       CASE WHEN COUNT {{ (:Project)-[:IN_PROGRAM]->(g) }} > 1 THEN s.order END AS phase ORDER BY s.order"""
ALL_STAGES = "MATCH (p:Person)-[r:PARTICIPATED_IN]->(pj:Project)-[s:IN_PROGRAM]->(g:Program {id: $program}) WHERE p.id IN $ids"
# 같이 일한 사업이면 블록에 맞는 상대와 같이 한 선만 (#162). 같은 선이 상대(동명이인 후보)마다, 블록마다 나오지 않게 한 번씩
SHARED_STAGES = ("MATCH (p:Person) WHERE p.id IN $ids CALL (p) {{ {matches} }} "
                 "MATCH (pj)-[s:IN_PROGRAM]->(g:Program {{id: $program}})")


def details(result, ids, today):
    """({context, people, evidence, follow_ups}, 안내). ids는 답에 나온 사람. 사람이 없는 답이면 context 말고는 비어 있다."""
    found = context(result, today)
    evidence, notes = related(result, ids, today) if ids else (empty(), [])
    del evidence["truncated"]
    together = partners(result, found["program"]) if ids else []  # 카드에 사람이 없으면 상대를 읽지 않는다
    return {"context": found, "people": people(ids, evidence, found["program"], together), "evidence": evidence,
            "follow_ups": follow_ups(result, evidence) if ids else []}, notes


def related(result, ids, today, excluded=()):
    """(근거 그래프, 안내). 시간이 초과되면 검색 결과까지 버리지 않게 사람 노드만 준다."""
    try:
        found = graph(result, ids, today, excluded=excluded) if excluded else graph(result, ids, today)
        return found, [TRUNCATED] if found["truncated"] else []
    except ClientError as e:
        if query_failure(e) != "timeout":
            raise
    return {**empty(), "nodes": nodes(ids, today), "paths": {i: [] for i in ids}}, [TIMED_OUT]


def context(result, today):
    """답인 사람 모두에게 맞는 조건만 본다. "또는" 묶음(#142)은 사람마다 맞은 쪽이 달라 뺀다.
    비교 블록(#129)은 left 쪽만 본다. 답인 사람은 모두 left 이력이 있지만 right 이력은 없을 수 있다."""
    blocks = [b for b in and_blocks(result["blocks"]) if not b.get("negate")]
    together = any(b["type"] == "worked_with" for b in blocks)
    met = [b["left"] if b["type"] == "compare" else b for b in blocks]
    codes = {field: only({c for kind, v in value_objects(met) if kind == field for c in v["codes"]})
             for field in ("program", "client")}
    names = {n["id"]: n["name"] for n in nodes(filter(None, codes.values()), today)}
    return {**{field: {"code": code, "name": names[code]} if code in names else None for field, code in codes.items()},
            "criteria": "collab" if together else "program" if any(b.get("program") for b in met) else None,
            "period": period(met, today)}


def only(values):
    """하나로 정해졌을 때만 그 값. 여럿이면 화면 제목, 필터에 하나만 골라 쓸 수 없어 None."""
    return next(iter(values)) if len(values) == 1 else None


def period(blocks, today):
    """이력 기간 조건 → {from, to}. 끝이 없으면 기준일까지로 보고, 시작이 없으면 None.
    화면 기간 필터(kind filter, #184)는 질문에 있던 기간이 아니라 안 본다."""
    asked = only({tuple(b["period"].items()) for b in blocks
                  if b.get("period") and b.get("type") != "hire_period" and b["period"].get("kind") != "filter"})
    if not asked:
        return None
    asked, today = dict(asked), str(as_date(today))
    start, end = asked.get("from"), asked.get("to")
    if asked["kind"] == "current":
        start = today
    elif asked["kind"] == "recent_years":
        year, month = divmod(int(today[:4]) * 12 + int(today[5:7]) - 1 - months(asked["value"]), 12)
        start = f"{year}-{month + 1:02}-01"
    return {"from": ym(start), "to": ym(end or max(start, today))} if start else None


def own_roles(evidence):
    """사람마다 근거 이력에서 맡은 역할. 같이 일한 상대의 참여 선도 근거에 있어서(#144) 본인 선만 본다."""
    edges = {e["id"]: e for e in evidence["edges"]}
    return {i: [r for edge in path if edges[edge]["source"] == i for r in edges[edge]["attrs"].get("roles", [])]
            for i, path in evidence["paths"].items()}


def partners(result, program):
    """사업이 같이 일한 곳(#144)으로 온 함께 일함 블록들. 없으면 빈 목록.
    "홍길동이랑 B사업에서 Java로 같이 일한"이면 카드에 홍길동과 같이 하고 Java를 쓴 단계만 보여 준다 (#162)."""
    if not program:
        return []
    return [b for b in and_blocks(result["blocks"])
            if b["type"] == "worked_with" and not b.get("negate") and b.get("program")
            and program["code"] in codes(b["program"])]


def people(ids, evidence, program, together=()):
    """사업을 물었으면 그 사업에서 맡은 역할과 단계, 아니면 근거 이력에서 맡은 역할.
    together(같이 일한 사업의 함께 일함 블록)가 있으면 블록 조건에 맞게 그 사람들과 같이 한 단계만."""
    persons = {n["id"]: n for n in evidence["nodes"]}
    found = own_roles(evidence)
    # ids는 기간별 결과 사람까지 들어 있어 근거 그래프에 담는 100명(SHOW_ROWS)보다 많을 수 있다
    roles = {i: [r["name"] for r in found.get(i, [])] for i in ids}
    phases = {i: [] for i in ids}
    if program and ids:
        roles = {i: [] for i in ids}
        params = Params()
        lines = (SHARED_STAGES.format(matches=" UNION ".join(f"{shared_matches(b, params)} RETURN DISTINCT r, pj" for b in together))
                 if together else ALL_STAGES)
        for row in run_cypher(PROGRAM_WORK.format(lines=lines), {**params.values, "ids": ids, "program": program["code"]}):
            roles[row["id"]] += row["roles"]
            phases[row["id"]] += [f"{row['phase']}차"] if row["phase"] else []
    return [person(persons[i], roles[i], phases[i]) for i in ids if i in persons]


def person(node, roles, phases):
    attrs = node["attrs"]
    return {"person_id": node["id"], "name": node["name"], "years": attrs["career_years"],
            "roles": list(dict.fromkeys(roles)), "phases": list(dict.fromkeys(phases)),
            "skills": [s["name"] for s in attrs["top_skills"]],
            "project_count": attrs["project_count"], "colleague_count": attrs["colleague_count"]}


def follow_ups(result, evidence):
    """결과를 좁히는 질문. 조건에 맞은 이력의 역할 하나와 보유 기술 둘로 만든다.
    이력 조건이 여럿이면 역할이 어느 이력에 붙을지 몰라 0명이 나올 수 있어서 기술로만 만든다.
    top_n은 조건을 더하면 순위를 다시 매겨 결과에 없던 사람이 나와서 만들지 않는다."""
    if result["answer_shape"]["type"] != "find":
        return []
    asked = {code for _, value in value_objects(result["blocks"]) for code in value["codes"]}
    found = own_roles(evidence)
    persons = [n for n in evidence["nodes"] if n["id"] in found]
    roles = [found[n["id"]] for n in persons]
    skills = [n["attrs"]["top_skills"] for n in persons]
    history = [b for b in result["blocks"] if b["type"] in HISTORY_BLOCKS]
    # "또는" 묶음 안 이력에 역할을 더하면, 묶음의 다른 쪽으로 답한 사람은 역할과 상관없이 남아서 만들지 않는다
    one = len(history) == 1 and history[0] in and_blocks(result["blocks"]) and not NO_ROLE_QUESTION & history[0].keys()
    # 같이 일한 곳이 있으면 근거에 그 곳의 참여 선도 있어서, 그 곳에서만 맡은 역할이 이력 블록 질문으로 나갈 수 있다 (#162)
    one = one and not any(placed(b) for b in result["blocks"])
    by_role = dividing(roles, asked)[:1] if one else []
    return ([ROLE_QUESTION.format(name) for name in by_role]
            + [SKILL_QUESTION.format(name) for name in dividing(skills, asked)[:2]])


def placed(block):
    """같이 일한 곳(#144)이 있는 함께 일함 블록. 근거에 그 곳의 참여 선이 함께 그려진다."""
    return block["type"] == "worked_with" and not block.get("negate") and any(block.get(k) for k in WORK_PLACES)


def dividing(refs, asked):
    """사람별 {id, name} 목록에서 일부만 가진 것의 이름. 사람을 반으로 나누는 것에 가까운 순. 질문에 나온 코드는 뺀다."""
    names = {r["id"]: r["name"] for found in refs for r in found if r["name"]}
    counts = Counter(code for found in refs for code in {r["id"] for r in found} & names.keys() - asked)
    return [names[code] for code in sorted(counts, key=lambda c: (abs(2 * counts[c] - len(refs)), c)) if counts[code] < len(refs)]
