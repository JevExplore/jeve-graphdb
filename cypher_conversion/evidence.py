"""검색 결과의 근거 경로를 가져온다 (#42).

답 쿼리(build.py)는 EXISTS로 거르기만 해서 찾은 프로젝트, 고객사, 기술이 결과에 남지 않는다.
답 쿼리는 그대로 두고, 답인 사람($ids)마다 블록별로 근거 경로를 따로 찾는다. 조건은 build.py의 블록 조건 함수를 그대로 써서 답과 어긋나지 않는다.

| 블록 | 경로 |
|---|---|
| participation | 사람 → PARTICIPATED_IN → 프로젝트 (+ 그 프로젝트의 고객사, 도메인, 사업) |
| pre_hire | 사람 → PRE_HIRE_SERVED → 고객사 |
| has_skill | 사람 → HAS_SKILL → 기술 |
| worked_with | 사람 ↔ WORKED_WITH ↔ 사람 |
| program_all_stages | 사람 → PARTICIPATED_IN → 프로젝트 → IN_PROGRAM → 사업 |
| person, hire_period | 없음 (사람 노드만) |

쿼리마다 경로 목록 한 칸(paths)을 돌려준다.
"""
from datetime import date

from cypher_conversion.build import Params, codes, in_house_conditions, pre_hire_conditions, skill_edge, tech_codes

AROUND = "OPTIONAL MATCH around = (pj)-[:FOR_CLIENT|IN_DOMAIN|IN_PROGRAM]->()\nWITH path, collect(around) AS around"


def also(conditions):
    return "".join(f" AND {c}" for c in conditions)


def participation(block, params):
    out = [f"MATCH path = (p:Person)-[r:PARTICIPATED_IN]->(pj:Project) WHERE p.id IN $ids{also(in_house_conditions(block, params))}\n"
           f"{AROUND}\nRETURN [path] + around AS paths"]
    counted = any(block.get(k) is not None for k in ("min_count", "min_years", "max_years"))
    pre = pre_hire_conditions(block, params)
    if counted and pre is not None:  # 횟수, 기간을 셀 때는 입사 전 이력도 들어가서 근거로 같이 보여 준다
        out.append(pre_hire(block, params, pre))
    return out


def pre_hire(block, params, conditions=None):
    conditions = pre_hire_conditions(block, params) if conditions is None else conditions
    return f"MATCH path = (p:Person)-[r:PRE_HIRE_SERVED]->(c:Client) WHERE p.id IN $ids{also(conditions)}\nRETURN [path] AS paths"


def has_skill(block, params):
    conditions = skill_edge(block, params)
    if block.get("tech"):
        conditions.insert(0, f"s.id IN {params.add(tech_codes(block))}")
    return f"MATCH path = (p:Person)-[h:HAS_SKILL]->(s:Skill) WHERE p.id IN $ids{also(conditions)}\nRETURN [path] AS paths"


def worked_with(block, params):
    conditions = [f"o.id IN {params.add(codes(block['person']))}"]
    if block.get("min_shared_projects") is not None:
        conditions.append(f"w.shared_project_count >= {params.add(block['min_shared_projects'])}")
    return f"MATCH path = (p:Person)-[w:WORKED_WITH]-(o:Person) WHERE p.id IN $ids{also(conditions)}\nRETURN [path] AS paths"


def program_all_stages(block, params):
    return (f"MATCH path = (p:Person)-[:PARTICIPATED_IN]->(:Project)-[:IN_PROGRAM]->(g:Program) "
            f"WHERE p.id IN $ids AND g.id IN {params.add(codes(block['program']))}\nRETURN [path] AS paths")


PATHS = {
    "participation": participation,
    "pre_hire": pre_hire,
    "has_skill": has_skill,
    "worked_with": worked_with,
    "program_all_stages": program_all_stages,
}


def evidence_queries(query, ids, today=None):
    """(근거 쿼리 목록, params). ids는 답인 사람 코드 목록. today는 build_cypher와 같다 (없으면 오늘)."""
    params = Params()
    cyphers = []
    for block in query["blocks"]:
        make = PATHS.get(block["type"])
        if make is None:
            continue
        made = make(block, params)
        cyphers += made if isinstance(made, list) else [made]
    values = {**params.values, "ids": list(ids)}
    if any("$today" in c for c in cyphers):
        values["today"] = str(today or date.today())
    return cyphers, values
