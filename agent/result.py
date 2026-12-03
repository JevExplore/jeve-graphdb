"""ready 응답에 붙는 context, people, evidence (#77). 칸 뜻은 jeve-server docs/search-agent-api.md 2절."""
from cypher_conversion.evidence import empty, graph
from cypher_conversion.graph_format import as_date, nodes, ym
from cypher_conversion.run import run_cypher
from query_normalization.matching import value_objects

TRUNCATED = "결과가 많아 관계 그래프는 일부만 보여 드려요."

# 프로젝트가 하나뿐인 사업은 단계가 없는 것으로 본다
PROGRAM_WORK = """MATCH (p:Person)-[r:PARTICIPATED_IN]->(:Project)-[s:IN_PROGRAM]->(g:Program {id: $program}) WHERE p.id IN $ids
RETURN p.id AS id, COLLECT { MATCH (o:Role) WHERE o.id IN r.role_ids RETURN o.name ORDER BY o.id } AS roles,
       CASE WHEN COUNT { (:Project)-[:IN_PROGRAM]->(g) } > 1 THEN s.order END AS phase ORDER BY s.order"""


def details(result, ids, today):
    """(context, people, evidence, 안내). ids는 답에 나온 사람. 사람이 없는 답이면 people과 evidence는 비어 있다."""
    found = context(result, today)
    evidence = graph(result, ids, today) if ids else empty()
    notes = [TRUNCATED] if evidence.pop("truncated") else []
    return {"context": found, "people": people(ids, evidence, found["program"]), "evidence": evidence}, notes


def context(result, today):
    blocks = [b for b in result["blocks"] if not b.get("negate")]
    together = any(b["type"] == "worked_with" for b in blocks)
    codes = {field: only({c for kind, v in value_objects(blocks) if kind == field for c in v["codes"]})
             for field in ("program", "client")}
    names = {n["id"]: n["name"] for n in nodes(filter(None, codes.values()), today)}
    return {**{field: {"code": code, "name": names[code]} if code else None for field, code in codes.items()},
            "criteria": "collab" if together else "program" if any(b.get("program") for b in blocks) else None,
            "period": period(blocks, today)}


def only(values):
    """하나로 정해졌을 때만 그 값. 여럿이면 화면 제목, 필터에 하나만 골라 쓸 수 없어 None."""
    return next(iter(values)) if len(values) == 1 else None


def period(blocks, today):
    """이력 기간 조건 → {from, to}. 끝이 없으면 기준일까지로 보고, 시작이 없으면 None."""
    asked = only({tuple(b["period"].items()) for b in blocks if b.get("period") and b["type"] != "hire_period"})
    if not asked:
        return None
    asked, today = dict(asked), str(as_date(today))
    start, end = asked.get("from"), asked.get("to")
    if asked["kind"] == "current":
        start = today
    elif asked["kind"] == "recent_years":
        start = f"{int(today[:4]) - asked['value']}{today[4:7]}-01"
    return {"from": ym(start), "to": ym(end or max(start, today))} if start else None


def people(ids, evidence, program):
    """사업을 물었으면 그 사업에서 맡은 역할과 단계, 아니면 근거 이력에서 맡은 역할."""
    persons = {n["id"]: n for n in evidence["nodes"]}
    edges = {e["id"]: e["attrs"] for e in evidence["edges"]}
    roles = {i: [r["name"] for edge in evidence["paths"][i] for r in edges[edge].get("roles", [])] for i in ids}
    phases = {i: [] for i in ids}
    if program and ids:
        roles = {i: [] for i in ids}
        for row in run_cypher(PROGRAM_WORK, {"ids": ids, "program": program["code"]}):
            roles[row["id"]] += row["roles"]
            phases[row["id"]] += [f"{row['phase']}차"] if row["phase"] else []
    return [person(persons[i], roles[i], phases[i]) for i in ids]


def person(node, roles, phases):
    attrs = node["attrs"]
    return {"person_id": node["id"], "name": node["name"], "years": attrs["career_years"],
            "roles": list(dict.fromkeys(roles)), "phases": list(dict.fromkeys(phases)),
            "skills": [s["name"] for s in attrs["top_skills"]],
            "project_count": attrs["project_count"], "colleague_count": attrs["colleague_count"]}
