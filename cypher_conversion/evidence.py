"""검색 결과의 근거 경로를 가져온다 (#42).

답 쿼리(build.py)는 EXISTS로 거르기만 해서 찾은 프로젝트, 고객사, 기술이 결과에 남지 않는다.
답 쿼리는 그대로 두고, 답인 사람($ids)마다 블록별로 근거 경로를 따로 찾는다. 조건은 build.py의 블록 조건 함수를 그대로 써서 답과 어긋나지 않는다.

| 블록 | 경로 |
|---|---|
| participation | 사람 → PARTICIPATED_IN → 프로젝트 (+ 그 프로젝트의 고객사, 도메인, 사업) |
| pre_hire | 사람 → PRE_HIRE_SERVED → 고객사 |
| has_skill | 사람 → HAS_SKILL → 기술 |
| worked_with | 사람 ↔ WORKED_WITH ↔ 사람. 같이 일한 곳이 있으면 그 곳에서 같이 한 프로젝트로 가는 두 사람의 참여 선도 (#144) |
| program_all_stages | 사람 → PARTICIPATED_IN → 프로젝트 → IN_PROGRAM → 사업 |
| compare | left, right 쪽마다 participation처럼 (입사 전 이력 포함) |
| person, hire_period | 없음 (사람 노드만) |

이력 블록(participation, pre_hire, compare, worked_with의 같이 일한 곳)에 기술 조건이 있으면 사람 → HAS_SKILL → 기술도 그린다 (#179).
그 이력 선에서 실제로 쓴 기술만, 보유 선이 있을 때만. 답은 이력 선으로 정하므로 보유 선은 기술 노드를 보이게 하는 근거다.

NOT 블록("SKT는 안 해 본")은 없다는 게 근거라 그릴 선이 없어 뺀다.
숫자로 답하는 질문(count, group_count, aggregate)은 그래프 없이 숫자만 넘긴다 (graph()가 None).
경로는 화면에 넘기는 사람(앞 SHOW_ROWS명)만 찾는다.

쿼리마다 경로 목록 한 칸(paths)을 돌려준다. graph()는 이 경로를 #77 형식으로 바꾼다 (#100).
노드, 선 모양은 graph_format(#97)을 따르고, paths는 결과 인물마다 근거 선 id 목록이다.

    {"nodes": [{"id", "kind", "name", "attrs"}], "edges": [{"id", "type", "source", "target", "attrs"}],
     "paths": {"V0145": ["V0145-PARTICIPATED_IN-P0716", ...]}, "truncated": false}

노드가 MAX_NODES를 넘으면 결과 인물부터 남기고 자른다. 양 끝 노드가 남은 선만 두고 truncated를 true로 한다.
안내 문구는 ready 쪽에서 붙인다.
"""
from datetime import date

from neo4j import READ_ACCESS

from cypher_conversion.build import (OVERLAP, SIDES, STARTED, Params, block_condition, codes, in_house_conditions,
                                     measured_anchor, measures_days, or_groups, partner_conditions, pre_hire_conditions,
                                     shared_scope, skill_edge, tech_codes)
from cypher_conversion.graph_format import edge_id, raw, subgraph
from cypher_conversion.run import driver
from text2cypher.result import SHOW_ROWS

TIMEOUT_SECONDS = 3
MAX_NODES = 500  # jeve-server docs/search-agent-api.md 2-3절
NUMBER_SHAPES = {"count", "group_count", "aggregate"}

AROUND = "OPTIONAL MATCH around = (pj)-[:FOR_CLIENT|IN_DOMAIN|IN_PROGRAM]->()\nWITH path, collect(around) AS around"


def also(conditions):
    return "".join(f" AND {c}" for c in conditions)


def participation(block, params):
    counted = any(block.get(k) is not None for k in ("min_count", "min_years", "max_years"))
    return history(block, params, counted)


IN_HOUSE_LINE = "(p:Person)-[r:PARTICIPATED_IN]->(pj:Project)"
PRE_HIRE_LINE = "(p:Person)-[r:PRE_HIRE_SERVED]->(c:Client)"


def used_skills(lines, block, params):
    """기술 조건에 맞은 이력 선(r)에서 실제로 쓴 그 기술의 보유 선 (#179). 기술 칸이 없으면 빈 목록.
    lines는 이력 선 r을 찾는 MATCH ... WHERE 문장이다. 이력 근거와 같은 조건이라 그려진 선에서 쓴 기술만 나온다
    ("Java나 Python 해본"에서 Java만 쓴 사람은 Java만). 보유 선이 없으면 그 기술만 빠진다."""
    if not block.get("tech"):
        return []
    return [f"{lines}\nUNWIND r.tech_ids AS t\nWITH DISTINCT p, t WHERE t IN {params.add(tech_codes(block))}\n"
            f"MATCH path = (p)-[:HAS_SKILL]->(:Skill {{id: t}})\nRETURN [path] AS paths"]


def history(block, params, with_pre_hire, started_only=False, pre_hire_started_only=False):
    """조건에 맞는 사내 이력. with_pre_hire면 입사 전 이력도 (횟수, 기간을 셀 때는 입사 전 이력도 들어가서).
    started_only면 기간 합에 들어가는 줄(시작일이 기준일이나 그 전)만. pre_hire_started_only면 입사 전 이력만 그렇게 거른다.
    기술 조건이 있으면 그 이력에서 쓴 기술의 보유 선도 그린다."""
    started = [STARTED] if started_only else []
    pre_started = [STARTED] if started_only or pre_hire_started_only else []
    where = f"WHERE p.id IN $ids{also([*in_house_conditions(block, params), *started])}"
    out = [f"MATCH path = {IN_HOUSE_LINE} {where}\n{AROUND}\nRETURN [path] + around AS paths",
           *used_skills(f"MATCH {IN_HOUSE_LINE} {where}", block, params)]
    pre = pre_hire_conditions(block, params)
    if with_pre_hire and pre is not None:
        out += pre_hire(block, params, [*pre, *pre_started])
    return out


def compare(block, params):
    """두 쪽을 견준 근거라 left, right 이력을 둘 다 그린다. right 이력이 없는 사람은 left만 나온다.
    days는 시작 안 한 예정 이력과 시작일 없는 이력을 세지 않아서 근거에서도 뺀다 (count는 센다)."""
    days = block["metric"] == "days"
    return [cypher for side in SIDES for cypher in history(block[side], params, True, started_only=days)]


def pre_hire(block, params, conditions=None):
    conditions = pre_hire_conditions(block, params) if conditions is None else conditions
    where = f"WHERE p.id IN $ids{also(conditions)}"
    return [f"MATCH path = {PRE_HIRE_LINE} {where}\nRETURN [path] AS paths",
            *used_skills(f"MATCH {PRE_HIRE_LINE} {where}", block, params)]


def has_skill(block, params):
    conditions = skill_edge(block, params)
    if block.get("tech"):
        conditions.insert(0, f"s.id IN {params.add(tech_codes(block))}")
    return f"MATCH path = (p:Person)-[h:HAS_SKILL]->(s:Skill) WHERE p.id IN $ids{also(conditions)}\nRETURN [path] AS paths"


def worked_with(block, params):
    """함께 일함 선. 같이 일한 곳이 있으면(#144) 그 곳에서 같이 한 프로젝트와 두 사람의 참여 선도 그린다."""
    conditions = partner_conditions(block, params)
    pair = f"MATCH (p:Person)-[w:WORKED_WITH]-(o:Person) WHERE p.id IN $ids{also(conditions)}"
    out = [f"MATCH path = (p:Person)-[w:WORKED_WITH]-(o:Person) WHERE p.id IN $ids{also(conditions)}\nRETURN [path] AS paths"]
    if scope := shared_scope(block, params):
        # 기술 조건은 찾는 사람의 참여 선(r)을 보므로, 그 조건에 맞는 선을 그린다.
        # 두 사람 선은 기간이 겹친 것끼리만 (같은 프로젝트에 다시 투입된 기간은 같이 일한 근거가 아님, #161)
        shared = (f"(p)-[r:PARTICIPATED_IN]->(pj:Project)<-[r2:PARTICIPATED_IN]-(o) "
                  f"WHERE pj.id IN w.project_ids{also([*scope, OVERLAP])}")
        out.append(f"{pair}\nMATCH path = {shared}\n{AROUND}\nRETURN [path] + around AS paths")
        out += used_skills(f"{pair}\nMATCH {shared}", block, params)
    return out


def program_all_stages(block, params):
    """사업 코드가 여럿이면 답 쿼리처럼 그 사람이 전 단계를 다 한 사업만 그린다 (일부만 한 사업은 근거가 아님)."""
    missing = "EXISTS { MATCH (stage:Project)-[:IN_PROGRAM]->(g) WHERE NOT (p)-[:PARTICIPATED_IN]->(stage) }"
    return (f"MATCH path = (p:Person)-[:PARTICIPATED_IN]->(:Project)-[:IN_PROGRAM]->(g:Program) "
            f"WHERE p.id IN $ids AND g.id IN {params.add(codes(block['program']))} AND NOT {missing}\nRETURN [path] AS paths")


PATHS = {
    "participation": participation,
    "pre_hire": pre_hire,
    "has_skill": has_skill,
    "worked_with": worked_with,
    "program_all_stages": program_all_stages,
    "compare": compare,
}


def evidence_queries(query, ids, today=None):
    """(근거 쿼리 목록, params). ids는 답인 사람 코드 목록. today는 build_cypher와 같다 (없으면 오늘).

    "또는" 묶음(#142)에 든 블록은 답인 사람이라도 그 블록을 다 만족했다는 보장이 없다. 다른 쪽으로 답이 된 사람이
    이 블록 조건에 일부만 맞는 이력(기술 둘 중 하나, 횟수 미달)을 근거로 갖지 않게, 블록 전체 조건에 맞는 사람만 남기고 찾는다."""
    params = Params()
    cyphers = []
    grouped = or_groups(query["blocks"])
    measured, days = measured_anchor(query), measures_days(query)
    for block in query["blocks"]:
        make = PATHS.get(block["type"])
        if make is None or block.get("negate"):
            continue
        # 순위의 기준 블록은 입사 전 이력도 재고 그것만으로도 후보가 되니 근거에 넣는다 (#150).
        # 기간 순위면 기간 합에 든 입사 전 이력만 (사내 이력은 지금처럼 다 그린다).
        # 최소 횟수가 있으면 시작 안 한 이력도 횟수에 들어가니 다 그린다
        pre_started = days and block.get("min_count") is None
        made = history(block, params, True, pre_hire_started_only=pre_started) if block is measured else make(block, params)
        made = made if isinstance(made, list) else [made]
        if block.get("or_group") in grouped:
            met = f"MATCH (p:Person) WHERE p.id IN $ids AND {block_condition(block, params)}\n"
            made = [met + cypher for cypher in made]
        cyphers += made
    values = {**params.values, "ids": list(ids)}
    if any("$today" in c for c in cyphers):
        values["today"] = str(today or date.today())
    return cyphers, values


def empty():
    return {"nodes": [], "edges": [], "paths": {}, "truncated": False}


def cut(ids, rels, limit=MAX_NODES):
    """포매터에 넘기기 전에 남길 노드를 정한다 (속성 계산을 남는 노드, 선에만 하려고).
    노드 순서는 결과 인물 → 선이 나온 순서. 앞에서부터 limit개, 양 끝이 다 남은 선만. (남길 노드, 남길 선, 잘림 여부)."""
    order = list(dict.fromkeys([*ids, *(code for r in rels for code in (raw(r)["source"], raw(r)["target"]))]))
    kept = order[:limit]
    keep = set(kept)
    return kept, [r for r in rels if raw(r)["source"] in keep and raw(r)["target"] in keep], len(order) > limit


def graph(query, ids, today=None, excluded=()):
    """답인 사람(ids)과 근거 경로 → {nodes, edges, paths, truncated}. 숫자로 답하는 질문이면 빈 그래프.
    today는 기준일 (에이전트는 실제 오늘). 기간 조건과 경력 연수에 같이 쓴다.
    excluded에 있는 노드는 500개 상한 자르기(cut) 전에 빼서 정상 노드 자리를 차지하지 않게 한다."""
    if query["answer_shape"]["type"] in NUMBER_SHAPES:
        return empty()
    today = today or date.today()  # 기간 조건과 경력 연수가 같은 날을 보게 한 번만 정한다
    ids = list(ids)[:SHOW_ROWS]
    excluded_set = set(excluded)
    cyphers, params = evidence_queries(query, ids, today)
    rels, paths = [], {person: [] for person in ids}
    with driver().session(default_access_mode=READ_ACCESS) as session:
        with session.begin_transaction(timeout=TIMEOUT_SECONDS) as tx:
            for cypher in cyphers:
                for record in tx.run(cypher, params):
                    owner = record["paths"][0].start_node["id"]  # 첫 경로는 늘 답인 사람에서 시작한다
                    for path in record["paths"]:
                        rels += path.relationships
                        paths.setdefault(owner, []).extend(edge_id(r) for r in path.relationships)
            if excluded_set:
                rels = [r for r in rels if raw(r)["source"] not in excluded_set and raw(r)["target"] not in excluded_set]
            kept, rels, truncated = cut(ids, rels)
            got = subgraph(rels, kept, today, run=lambda c, p: tx.run(c, p).data())
    shown = {e["id"] for e in got["edges"]}
    got["paths"] = {person: [i for i in dict.fromkeys(found) if i in shown] for person, found in paths.items()}
    return {**got, "truncated": truncated}
