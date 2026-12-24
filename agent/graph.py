"""그래프 조회 API 로직 (#107, #77).

검색 에이전트의 그래프 3종 엔드포인트가 쓰는 Neo4j 조회·포맷·질의 처리를 모아 둔다.
- neighbors: 노드 1단계 이웃 조회 (GET /graph/nodes/{node_id}/neighbors)
- query_graph: 결과 그래프 위 관계 질의 (POST /graph/query)
- person_projects: 인물 상세 모달용 프로젝트 이력 (GET /graph/people/{person_id}/projects)

모든 Neo4j 조회는 읽기 전용(READ_ACCESS) 트랜잭션으로 실행한다.
run을 주입하면 Neo4j 드라이버 없이 단위 테스트할 수 있다.
"""
import copy
import re
from contextlib import contextmanager

from neo4j import READ_ACCESS

from agent.order import arrange
from agent.result import related as related_evidence
from cypher_conversion import evidence as evidence_mod
from cypher_conversion.build import unconditional
from cypher_conversion.graph_format import (
    KIND_OF,
    as_date,
    first,
    spans,
    subgraph,
    unique,
    ym,
)
from cypher_conversion.graph_format import nodes as format_nodes
from cypher_conversion.run import driver
from cypher_conversion.run import run as run_blocks
from query_normalization import pipeline
from text2cypher.answer import answer as run_fallback
from text2cypher.result import SHOW_ROWS

TIMEOUT_SECONDS = 10
DEFAULT_LIMIT = 50
MAX_LIMIT = 200

LABEL_OF = {
    "person": "Person",
    "project": "Project",
    "program": "Program",
    "client": "Client",
    "domain": "Domain",
    "skill": "Skill",
}

EDGE_TYPES = (
    "PARTICIPATED_IN",
    "PRE_HIRE_SERVED",
    "IN_PROGRAM",
    "FOR_CLIENT",
    "IN_DOMAIN",
    "HAS_SKILL",
    "WORKED_WITH",
)
EDGE_PATTERN = "|".join(EDGE_TYPES)

PERSON_CODE_RE = re.compile(r"^V[0-9]{1,10}$")

ROLE_SKILL_NAMES = """MATCH (n:Role) WHERE n.id IN $ids RETURN n.id AS id, n.name AS name
UNION ALL
MATCH (n:Skill) WHERE n.id IN $ids RETURN n.id AS id, n.name AS name"""

PERSON_EXISTS = "MATCH (p:Person {id: $id}) RETURN p.id AS id LIMIT 1"

PERSON_SKILLS = """MATCH (p:Person {id: $id})-[h:HAS_SKILL]->(s:Skill)
WITH s, max(h.proficiency_rank) AS rank, max(h.project_count) AS used
RETURN s.name AS name
ORDER BY coalesce(rank, 0) DESC, coalesce(used, -1) DESC, s.id"""

# 프로젝트가 하나뿐인 사업은 기존 검색(agent/result.py)과 같게 단계를 생략한다
PERSON_IN_HOUSE = """MATCH (p:Person {id: $id})-[r:PARTICIPATED_IN]->(j:Project)
RETURN j.id AS code, j.name AS name, properties(r) AS props,
       COLLECT { MATCH (j)-[ip:IN_PROGRAM]->(g:Program)
                 RETURN {id: g.id, order: CASE WHEN COUNT { (:Project)-[:IN_PROGRAM]->(g) } > 1 THEN ip.order END}
                 ORDER BY g.id LIMIT 1 } AS program,
       COLLECT { MATCH (j)-[:FOR_CLIENT]->(c:Client)
                 RETURN {code: c.id, name: coalesce(c.official_name, c.name)} ORDER BY c.id LIMIT 1 } AS client"""

PERSON_PRE_HIRE = """MATCH (p:Person {id: $id})-[r:PRE_HIRE_SERVED]->(c:Client)
RETURN c.id AS client_code, coalesce(c.official_name, c.name) AS client_name, properties(r) AS props"""

# '이중화', '이분법', '이분 탐색', '상위 사람' 등 오탐을 막기 위해 앞 공백·후행어를 확인한다
RESULT_SCOPE_RE = re.compile(
    r"(?<!\S)(?:이\s*중(?!화)|이들\s*중|결과\s*중|결과에서|그\s*중|"
    r"이\s*사람|이\s*인원|이\s*분들|이\s*분\s*(?:중|만|은|이)|해당\s*인원|위\s*사람|"
    r"현재\s*결과|위\s*결과|목록\s*중|여기\s*중|여기에서|여기서)"
)

EXCLUSION = r"(?:말고|대신|빼고|제외하고)"

# 현재 결과 인물 집합 자체를 제외하고 전체에서 다시 찾는 표현
OTHER_PEOPLE_RE = re.compile(rf"(?<!\S)(?:이|위|해당)\s*(?:사람들?|인원|분들?)(?:을|를)?\s*{EXCLUSION}")

# 전체 범위 표현. 바로 뒤에 부정이 오면("회사 전체 말고 이 중") 전체 범위로 보지 않는다
WHOLE_SCOPE_RE = re.compile(
    rf"(?:회사\s*전체(?:에서)?|전체\s*(?:에서|중(?:에서)?))(?P<negated>\s*(?:을|를)?\s*{EXCLUSION})?"
)

GLOBAL_SCOPE_CUES = (
    "결과 말고",
    "결과 대신",
    "결과 빼고",
    "결과 제외하고",
)

NO_PEOPLE_NOTE = "그래프에서 인물을 찾을 수 있는 질문으로 다시 물어봐 주세요."
SCOPED_FALLBACK_NOTE = "이 범위에서 처리할 수 있도록 질문을 단순하게 바꿔 주세요."


class NotFound(Exception):
    """요청한 노드 또는 인물이 그래프에 없다."""


@contextmanager
def read_tx(run=None):
    """읽기 전용 트랜잭션 하나에서 여러 쿼리를 실행한다. run이 주어지면 그대로 돌려준다."""
    if run is not None:
        yield run
        return
    with driver().session(default_access_mode=READ_ACCESS) as session:
        with session.begin_transaction(timeout=TIMEOUT_SECONDS) as tx:
            yield lambda cypher, params: tx.run(cypher, params).data()


def neighbors(node_id, limit=DEFAULT_LIMIT, today=None, run=None):
    """노드 1단계 이웃 조회 (명세 4절).

    펼친 노드 자신도 nodes에 포함하고, total은 펼친 노드를 뺀 전체 이웃 수다.
    정렬(기준월 내림차순 → 기준월 없음 뒤로 → id 오름차순)과 limit 절단은 Neo4j에서 수행한다.
    그래프에 없거나 지원하지 않는 코드(역할 R 등)면 NotFound를 올린다.
    """
    kind = KIND_OF.get(str(node_id)[:1])
    if not kind:
        raise NotFound(node_id)
    label = LABEL_OF[kind]

    with read_tx(run) as tx_run:
        if not tx_run(f"MATCH (n:{label} {{id: $id}}) RETURN n.id AS id LIMIT 1", {"id": node_id}):
            raise NotFound(node_id)

        summary = tx_run(
            f"""MATCH (n:{label} {{id: $id}})-[:{EDGE_PATTERN}]-(m)
WHERE m.id IS NOT NULL AND m.id <> n.id
  AND (m:Person OR m:Project OR m:Program OR m:Client OR m:Domain OR m:Skill)
WITH DISTINCT m
OPTIONAL MATCH (m)-[:PARTICIPATED_IN]->(pj:Project) WHERE m:Person AND pj.end IS NOT NULL
WITH m, max(pj.end) AS person_end
OPTIONAL MATCH (gj:Project)-[:IN_PROGRAM]->(m) WHERE m:Program AND gj.end IS NOT NULL
WITH m, person_end, max(gj.end) AS program_end
WITH m.id AS id,
  CASE
    WHEN m:Project THEN m.end
    WHEN m:Program THEN program_end
    WHEN m:Person THEN person_end
    ELSE null
  END AS ref_end
WITH id, CASE WHEN ref_end IS NOT NULL THEN date.truncate('month', date(ref_end)) END AS ref_month
ORDER BY ref_month IS NULL, ref_month DESC, id
WITH collect(id) AS ids
RETURN size(ids) AS total, ids[..$limit] AS kept_ids""",
            {"id": node_id, "limit": limit},
        )

        total = summary[0]["total"] if summary else 0
        kept_ids = summary[0]["kept_ids"] if summary else []

        rels = (
            tx_run(
                f"""MATCH (n:{label} {{id: $id}})-[r:{EDGE_PATTERN}]-(m)
WHERE m.id IN $kept_ids
RETURN type(r) AS type, startNode(r).id AS source, endNode(r).id AS target,
       properties(r) AS props, elementId(r) AS element_id""",
                {"id": node_id, "kept_ids": kept_ids},
            )
            if kept_ids
            else []
        )
        got = subgraph(rels, [node_id, *kept_ids], today=today, run=tx_run)

    return {"nodes": got["nodes"], "edges": got["edges"], "total": total, "truncated": total > limit}


def has_result_cue(question):
    return bool(RESULT_SCOPE_RE.search(question or ""))


def has_other_people_cue(question):
    return bool(OTHER_PEOPLE_RE.search(question or ""))


def has_global_cue(question):
    text = question or ""
    return any(not m["negated"] for m in WHOLE_SCOPE_RE.finditer(text)) or any(
        cue in text for cue in GLOBAL_SCOPE_CUES
    )


def decide_scope(question, mode):
    """질문 표현과 분해 mode를 보고 결과 안 좁히기(result) / 전체(all)를 정한다."""
    if has_global_cue(question) or has_other_people_cue(question):
        return "all"
    if has_result_cue(question):
        return "result"
    if mode == "continue":
        return "result"
    return "all"


def valid_person_codes(codes):
    return {code for code in (codes or ()) if isinstance(code, str) and PERSON_CODE_RE.match(code)}


def narrowed(result, people, negate=False):
    """조회 전에 사람 코드 블록을 붙여 top_n·excluded에서도 결과 인물/숨김 필터가 먼저 적용되게 한다."""
    person = {"status": "confirmed", "codes": sorted(people)}
    return {**result, "blocks": [*result["blocks"], {"type": "person", "negate": negate, "person": person}]}


def extract_people(rows):
    """조회 결과 행에서 중복 없이 (person_id, person_name) 목록을 뽑는다."""
    found = {}
    for row in rows:
        pid = row.get("person_id") or row.get("id")
        if not pid or not str(pid).startswith("V"):
            continue
        if pid not in found:
            found[pid] = row.get("person_name") or row.get("name")
    return list(found.items())


def strip_excluded(ev, excluded_set):
    """근거 그래프에서 excluded 인물을 노드·선·경로에서 모두 뺀다."""
    if not excluded_set:
        return ev
    kept_nodes = [n for n in ev["nodes"] if n["id"] not in excluded_set]
    kept_node_ids = {n["id"] for n in kept_nodes}
    kept_edges = [e for e in ev["edges"] if e["source"] in kept_node_ids and e["target"] in kept_node_ids]
    kept_edge_ids = {e["id"] for e in kept_edges}
    kept_paths = {
        pid: [eid for eid in eids if eid in kept_edge_ids]
        for pid, eids in ev.get("paths", {}).items()
        if pid not in excluded_set
    }
    return {"nodes": kept_nodes, "edges": kept_edges, "paths": kept_paths, "truncated": ev.get("truncated", False)}


def with_particle(text):
    """끝 글자 받침에 따라 '과'/'와'를 붙인다."""
    if text and "\uac00" <= text[-1] <= "\ud7a3":
        return f"{text}{'과' if (ord(text[-1]) - 0xAC00) % 28 else '와'}"
    return f"{text}와"


def build_label(name, pid, edge_ids, nodes_by_id, edges_by_id):
    """항목 한 줄 요약 (예: '이성진 — React 보유'). 추가 LLM 호출 없이 근거 선으로 만든다."""
    display = name or (nodes_by_id.get(pid) or {}).get("name") or pid
    skills, colleagues, projects, pre_clients = [], [], [], []
    for eid in edge_ids:
        edge = edges_by_id.get(eid)
        if not edge:
            continue
        etype = edge["type"]
        if etype == "HAS_SKILL" and edge["source"] == pid:
            target = (nodes_by_id.get(edge["target"]) or {}).get("name")
            if target:
                skills.append(target)
        elif etype == "WORKED_WITH":
            other_id = edge["target"] if edge["source"] == pid else edge["source"]
            other = (nodes_by_id.get(other_id) or {}).get("name")
            if other:
                colleagues.append(other)
        elif etype == "PARTICIPATED_IN" and edge["source"] == pid:
            target = (nodes_by_id.get(edge["target"]) or {}).get("name")
            if target:
                projects.append(target)
        elif etype == "PRE_HIRE_SERVED" and edge["source"] == pid:
            target = (nodes_by_id.get(edge["target"]) or {}).get("name")
            if target:
                pre_clients.append(target)

    parts = []
    if skills:
        parts.append(f"{', '.join(unique(skills)[:2])} 보유")
    if colleagues:
        names = ", ".join(unique(colleagues)[:2])
        parts.append(f"{with_particle(names)} 협업")
    if projects:
        parts.append(f"{', '.join(unique(projects)[:2])} 참여")
    if pre_clients:
        parts.append(f"{', '.join(unique(pre_clients)[:2])} 입사 전 참여")
    if not parts:
        return display
    return f"{display} — {' · '.join(parts[:2])}"


def fallback_evidence(matched_ids, today, run=None):
    """fallback 질의는 사람 노드만 근거 그래프로 돌려준다."""
    if not matched_ids:
        return evidence_mod.empty()
    with read_tx(run) as tx_run:
        found = format_nodes(matched_ids, today=today, run=tx_run)
    return {"nodes": found, "edges": [], "paths": {pid: [] for pid in matched_ids}, "truncated": False}


def query_graph(
    session_id,
    question,
    prior,
    result_people=(),
    excluded=(),
    today=None,
    ask=pipeline.ask,
    run_query=run_blocks,
    fallback_answer=run_fallback,
    build_evidence=related_evidence,
    run=None,
):
    """결과 그래프 위에서 관계를 다시 묻는다 (명세 5절).

    원래 세션(prior)은 복사본으로 넘겨 덮어쓰지 않는다.
    excluded 인물은 scope와 무관하게 items와 evidence 모두에서 뺀다.
    """
    if not (question or "").strip():
        return {"scope": "all", "notes": ["질문을 입력해 주세요."], "items": [], "evidence": {"nodes": [], "edges": []}}

    scratch = {session_id: copy.deepcopy(prior)}
    got = ask(question, session_id, scratch)
    if got["status"] == "end":
        notes = [got["message"]] if got.get("message") else []
        scope = "all" if (has_global_cue(question) or has_other_people_cue(question)) else (
            "result" if has_result_cue(question) else "all"
        )
        return {
            "scope": scope,
            "notes": notes,
            "items": [],
            "evidence": {"nodes": [], "edges": []},
        }

    result = got["result"]
    notes = list(got.get("notes") or [])
    scope = decide_scope(question, result.get("mode"))
    valid_results = valid_person_codes(result_people)
    excluded_set = valid_person_codes(excluded)
    if has_other_people_cue(question):
        excluded_set |= valid_results
    result_set = valid_results - excluded_set

    is_count = not result.get("fallback") and (result.get("answer_shape") or {}).get("type") == "count"

    if scope == "result" and not result_set:
        if is_count:
            notes.append("조건에 맞는 인원은 0명이에요.")
        return {"scope": scope, "notes": notes, "items": [], "evidence": {"nodes": [], "edges": []}}

    # 조회 전에 사람 블록으로 좁혀 top_n·fallback·excluded가 순위 계산 전에 적용되게 한다
    if scope == "result":
        query_for_search = narrowed(result, result_set)
    elif excluded_set:
        query_for_search = narrowed(result, excluded_set, negate=True)
    else:
        query_for_search = result

    query_for_evidence = query_for_search

    if result.get("fallback"):
        found = fallback_answer(query_for_search, today)
        if found["status"] != "ok":
            if found.get("message"):
                notes.append(found["message"])
            return {"scope": scope, "notes": notes, "items": [], "evidence": {"nodes": [], "edges": []}}
        found_rows = found.get("rows") or []
        total = found.get("total", len(found_rows))
        if (scope == "result" or excluded_set) and (total is None or total > len(found_rows)):
            return {
                "scope": scope,
                "notes": [*notes, SCOPED_FALLBACK_NOTE],
                "items": [],
                "evidence": {"nodes": [], "edges": []},
            }
        shape = found.get("shape") or {}
        if shape.get("type") != "table" or shape.get("kind") != "person":
            notes.append(NO_PEOPLE_NOTE)
            return {"scope": scope, "notes": notes, "items": [], "evidence": {"nodes": [], "edges": []}}
        people = extract_people(found_rows)
    else:
        shape_type = (result.get("answer_shape") or {}).get("type")
        # 화면에서 숨긴 사람(excluded)을 뺀 것은 조건으로 치지 않는다
        asked = query_for_search if scope == "result" else result
        if is_count and unconditional({**asked, "answer_shape": {"type": "find"}}):
            # "전체 몇 명"은 찾을 사람을 좁히는 조건이 없다. 인원만 세고 모든 사람을 그래프에 그리지 않는다 (#209)
            total = run_query(query_for_search, today)[0]["count"]
            return {"scope": scope, "notes": [*notes, f"조건에 맞는 인원은 {total}명이에요."], "items": [], "evidence": {"nodes": [], "edges": []}}
        if is_count:
            query_for_evidence = {**query_for_search, "answer_shape": {"type": "find"}}
            rows, _ = arrange(run_query(query_for_evidence, today), query_for_evidence, today)
            people = extract_people(rows)
        elif shape_type in evidence_mod.NUMBER_SHAPES:
            notes.append(NO_PEOPLE_NOTE)
            return {"scope": scope, "notes": notes, "items": [], "evidence": {"nodes": [], "edges": []}}
        else:
            rows, _ = arrange(run_query(query_for_search, today), query_for_search, today)
            people = extract_people(rows)

    filtered = [
        (pid, pname)
        for pid, pname in people
        if pid not in excluded_set and (scope != "result" or pid in result_set)
    ]
    if is_count:
        notes.append(f"조건에 맞는 인원은 {len(filtered)}명이에요.")
    if len(filtered) > SHOW_ROWS:
        notes.append(f"{len(filtered)}명 중 {SHOW_ROWS}명만 보여 드려요.")

    shown = filtered[:SHOW_ROWS]
    matched_ids = [pid for pid, _ in shown]

    if not matched_ids:
        ev, more = evidence_mod.empty(), []
    elif result.get("fallback"):
        ev, more = fallback_evidence(matched_ids, today, run=run), []
    else:
        ev, more = (
            build_evidence(query_for_evidence, matched_ids, today, excluded=excluded_set)
            if excluded_set
            else build_evidence(query_for_evidence, matched_ids, today)
        )
    notes.extend(more)

    ev = strip_excluded(ev, excluded_set)

    nodes_by_id = {n["id"]: n for n in ev["nodes"]}
    edges_by_id = {e["id"]: e for e in ev["edges"]}
    paths = ev.get("paths") or {}

    if result.get("fallback"):
        shown = [
            (pid, nodes_by_id[pid]["name"])
            for pid, _ in shown
            if pid in nodes_by_id and isinstance(nodes_by_id[pid].get("name"), str)
        ]
        valid_ids = {pid for pid, _ in shown}
        ev = {**ev, "nodes": [n for n in ev["nodes"] if n["id"] in valid_ids]}
        if not shown:
            notes.append(SCOPED_FALLBACK_NOTE)

    items = [
        {
            "person_id": pid,
            "label": build_label(pname, pid, paths.get(pid, []), nodes_by_id, edges_by_id),
            "in_result": pid in result_set,
            "edge_ids": paths.get(pid, []),
        }
        for pid, pname in shown
    ]
    return {
        "scope": scope,
        "notes": notes,
        "items": items,
        "evidence": {"nodes": ev["nodes"], "edges": ev["edges"]},
    }


def format_phase(order):
    if order is None:
        return None
    if isinstance(order, int):
        return f"{order}차"
    text = str(order).strip()
    if not text:
        return None
    return f"{text}차" if text.isdigit() else text


def extract_period(rows):
    """이력 줄 목록에서 (시작일, 종료일, 진행중 여부)를 계산한다."""
    starts, ends = [], []
    ongoing = False
    for row in rows:
        segs = spans(row)
        if segs:
            for s, e in segs:
                if s is not None:
                    starts.append(as_date(s))
                if e is not None:
                    ends.append(as_date(e))
                if s is not None and e is None:
                    ongoing = True
        else:
            if row.get("start") is not None:
                starts.append(as_date(row["start"]))
            if row.get("end") is not None:
                ends.append(as_date(row["end"]))
            if row.get("start") is not None and row.get("end") is None:
                ongoing = True
    earliest = min(starts, default=None)
    latest = None if ongoing else max(ends, default=None)
    return earliest, latest, ongoing


def history_sort_key(entry):
    """이력 최근 순: 진행 중(시작일 내림차순) → 종료일 내림차순 → 기간 없음 뒤로 → 코드·이름 오름차순."""
    earliest, latest, ongoing = entry["sort_dates"]
    item = entry["item"]
    client_code = (entry.get("client") or {}).get("code") or ""
    tie = (0 if entry["in_house"] else 1, item["code"] or "", client_code, item["name"] or "", item["role"] or "")
    if ongoing and earliest is not None:
        return (0, -earliest.toordinal(), 0, tie)
    if latest is not None:
        start_ord = -earliest.toordinal() if earliest is not None else 0
        return (1, -latest.toordinal(), start_ord, tie)
    if earliest is not None:
        return (1, -earliest.toordinal(), 0, tie)
    return (2, 0, 0, tie)


def format_period(earliest, latest):
    from_ym = ym(earliest)
    to_ym = ym(latest)
    if from_ym is None and to_ym is None:
        return None
    return {"from": from_ym, "to": to_ym}


def person_projects(person_id, program_code=None, run=None):
    """인물 상세 모달용 프로젝트 이력 조회 (명세 6절).

    사번·팀·직무·등급·입사일 등 인사 정보는 포함하지 않는다.
    입사 전 이력은 사내 프로젝트 코드와 겹치지 않도록 code=None, in_house=False로 내려준다.
    없는 인물이면 NotFound를 올린다.
    """
    if not str(person_id).startswith("V"):
        raise NotFound(person_id)

    with read_tx(run) as tx_run:
        if not tx_run(PERSON_EXISTS, {"id": person_id}):
            raise NotFound(person_id)

        skill_rows = tx_run(PERSON_SKILLS, {"id": person_id})
        in_house_rows = tx_run(PERSON_IN_HOUSE, {"id": person_id})
        pre_hire_rows = tx_run(PERSON_PRE_HIRE, {"id": person_id})

        # 같은 프로젝트에 여러 참여 줄이 있으면 프로젝트 단위로 합친다
        grouped = {}
        for row in in_house_rows:
            grouped.setdefault(row["code"], []).append(row)

        code_ids = set()
        for rows in grouped.values():
            for row in rows:
                props = row.get("props") or {}
                code_ids.update(props.get("role_ids") or [])
                code_ids.update(props.get("tech_ids") or [])
        for row in pre_hire_rows:
            props = row.get("props") or {}
            code_ids.update(props.get("role_ids") or [])
            code_ids.update(props.get("tech_ids") or [])

        names = (
            {r["id"]: r["name"] for r in tx_run(ROLE_SKILL_NAMES, {"ids": sorted(code_ids)})}
            if code_ids
            else {}
        )

    entries = []
    for code, rows in grouped.items():
        head = rows[0]
        prop_rows = [r.get("props") or {} for r in rows]
        program = first(head.get("program") or [])
        client = first(head.get("client") or [])
        role_ids = unique(c for p in prop_rows for c in p.get("role_ids") or [])
        tech_ids = unique(c for p in prop_rows for c in p.get("tech_ids") or [])
        earliest, latest, ongoing = extract_period(prop_rows)
        source_name = next((p.get("source_name") for p in prop_rows if p.get("source_name")), None)
        entries.append({
            "in_house": True,
            "program_id": program["id"] if program else None,
            "client": client,
            "sort_dates": (earliest, latest, ongoing),
            "item": {
                "code": code,
                "in_house": True,
                "name": head["name"],
                "phase": format_phase(program.get("order")) if program else None,
                "period": format_period(earliest, latest),
                "role": ", ".join(names[c] for c in role_ids if names.get(c)),
                "skills": [names[c] for c in tech_ids if names.get(c)],
                "source_name": source_name,
            },
        })

    for row in pre_hire_rows:
        props = row.get("props") or {}
        client_code = row["client_code"]
        client_name = row.get("client_name")
        role_ids = unique(props.get("role_ids") or [])
        tech_ids = unique(props.get("tech_ids") or [])
        earliest, latest, ongoing = extract_period([props])
        entries.append({
            "in_house": False,
            "program_id": None,
            "client": {"code": client_code, "name": client_name},
            "sort_dates": (earliest, latest, ongoing),
            "item": {
                "code": None,
                "in_house": False,
                "name": f"{client_name} (입사 전)" if client_name else "입사 전 이력",
                "phase": None,
                "period": format_period(earliest, latest),
                "role": ", ".join(names[c] for c in role_ids if names.get(c)),
                "skills": [names[c] for c in tech_ids if names.get(c)],
                "source_name": props.get("source_name"),
            },
        })

    entries.sort(key=history_sort_key)

    clients, seen_clients = [], set()
    for entry in entries:
        client = entry["client"]
        if client and client.get("code") and client["code"] not in seen_clients:
            seen_clients.add(client["code"])
            clients.append({"code": client["code"], "name": client["name"]})

    program_projects = (
        [entry["item"] for entry in entries if entry["in_house"] and entry["program_id"] == program_code]
        if program_code
        else []
    )
    history = [entry["item"] for entry in entries]
    skills = unique(r["name"] for r in skill_rows if r.get("name"))

    return {
        "person_id": person_id,
        "clients": clients,
        "skills": skills,
        "reason": None,
        "program_projects": program_projects,
        "history": history,
    }
