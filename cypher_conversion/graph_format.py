"""노드, 선을 화면에 넘기는 모양으로 바꾼다 (#97, #77).

근거 그래프(evidence), 노드 펼치기, 그래프에서 다시 묻기가 모두 이 모양을 쓴다.

    노드 {"id", "kind", "name", "attrs"}
    선   {"id", "type", "source", "target", "attrs"}

- 코드에 이름을 붙인 값은 {"id", "name"}, 날짜는 "YYYY-MM", 모르는 값은 None, 빈 목록은 []
- 선 id는 "{source}-{type}-{target}". WORKED_WITH는 방향이 없어서 코드 작은 사람을 source로 둔다
- 같은 두 노드 사이 같은 종류 선이 여러 줄이면 하나로 합친다 (입사 전 이력은 사람-고객사 한 쌍에 여러 줄)
- 개수, 이름은 노드 종류별로 쿼리 한 번, 선 이름은 전체에서 한 번에 가져온다

run은 (cypher, params) → 행(dict) 목록. 기본은 읽기 전용 run_cypher이고, 트랜잭션 안에서 쓰면 그 tx로 바꿔 넘긴다.
"""
from datetime import date
from itertools import zip_longest

from cypher_conversion.run import run_cypher

KIND_OF = {"V": "person", "P": "project", "B": "program", "C": "client", "D": "domain", "S": "skill"}
UNDIRECTED = {"WORKED_WITH"}
TOP_SKILLS = 5

CLIENT = "COLLECT { MATCH (n)-[:FOR_CLIENT]->(c:Client) RETURN {id: c.id, name: coalesce(c.official_name, c.name)} ORDER BY c.id LIMIT 1 }"
DOMAIN = "COLLECT { MATCH (n)-[:IN_DOMAIN]->(d:Domain) RETURN {id: d.id, name: d.name} ORDER BY d.id LIMIT 1 }"

NODE_QUERIES = {
    "person": f"""MATCH (n:Person) WHERE n.id IN $ids
RETURN n.id AS id, n.name AS name, n.start_year AS start, n.ax_start_year AS hire,
       COUNT {{ MATCH (n)-[:PARTICIPATED_IN]->(j:Project) RETURN DISTINCT j }}
       + COUNT {{ MATCH (n)-[:PRE_HIRE_SERVED]->(:Client) }} AS project_count,
       COUNT {{ MATCH (n)-[:WORKED_WITH]-(o:Person) RETURN DISTINCT o }} AS colleague_count,
       COLLECT {{ MATCH (n)-[h:HAS_SKILL]->(s:Skill)
                 WITH s, max(h.proficiency_rank) AS rank, max(h.project_count) AS used
                 RETURN {{id: s.id, name: s.name}} ORDER BY coalesce(rank, 0) DESC, coalesce(used, -1) DESC, s.id
                 LIMIT {TOP_SKILLS} }} AS top_skills""",
    "project": f"""MATCH (n:Project) WHERE n.id IN $ids
RETURN n.id AS id, n.name AS name, n.start AS start, n.end AS end, {CLIENT} AS client, {DOMAIN} AS domain,
       COLLECT {{ MATCH (n)-[r:IN_PROGRAM]->(g:Program) RETURN {{id: g.id, name: g.name, phase: r.order}} ORDER BY g.id LIMIT 1 }} AS program,
       COUNT {{ MATCH (p:Person)-[:PARTICIPATED_IN]->(n) RETURN DISTINCT p }} AS headcount""",
    "program": f"""MATCH (n:Program) WHERE n.id IN $ids
CALL (n) {{ OPTIONAL MATCH (j:Project)-[:IN_PROGRAM]->(n) RETURN count(DISTINCT j) AS phase_count, min(j.start) AS start, max(j.end) AS end }}
RETURN n.id AS id, n.name AS name, n.type AS type, {CLIENT} AS client, phase_count, start, end""",
    "client": f"""MATCH (n:Client) WHERE n.id IN $ids
RETURN n.id AS id, coalesce(n.official_name, n.name) AS name, n.abbr AS abbr, {DOMAIN} AS domain""",
    "domain": "MATCH (n:Domain) WHERE n.id IN $ids RETURN n.id AS id, n.name AS name",
    "skill": "MATCH (n:Skill) WHERE n.id IN $ids RETURN n.id AS id, n.name AS name, n.category AS category",
}

# 선 속성의 코드 → 이름. 라벨마다 따로 찾아야 id 인덱스를 탄다
# 참여 선마다 그 프로젝트에서 기간이 겹치게 같이 일한 사람 수. WORKED_WITH의 project_ids가 기간 겹친 프로젝트다
CO_PARTICIPANTS = """UNWIND $pairs AS pair
MATCH (p:Person {id: pair[0]})-[w:WORKED_WITH]-(o:Person) WHERE pair[1] IN w.project_ids
RETURN pair[0] AS person, pair[1] AS project, count(DISTINCT o) AS n"""

NAMES = "\nUNION ALL\n".join(f"MATCH (n:{label}) WHERE n.id IN $ids RETURN n.id AS id, n.name AS name"
                             for label in ("Role", "Skill", "Domain", "Project"))


def as_date(value):
    """Neo4j·파이썬 날짜, 'YYYY-MM-DD', 'YYYYMMDD'(예전 적재본 입사일) → date. None이면 실제 오늘."""
    if value is None:
        return date.today()
    if isinstance(value, str):
        text = value.strip()
        if len(text) == 8 and text.isdigit():
            text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
        return date.fromisoformat(text[:10])
    return date(value.year, value.month, value.day)


def date_key(value):
    """고르고 정렬할 때 쓰는 날짜. 월로 자르기 전 날짜로 비교해야 같은 달 안 순서가 맞다. 없으면 가장 앞."""
    return date.min if value is None else as_date(value)


def ym(value):
    """날짜 → 'YYYY-MM'. 없으면 None."""
    if value is None:
        return None
    value = as_date(value)
    return f"{value.year:04d}-{value.month:02d}"


def career_years(start, today=None):
    """start부터 기준일(today, 없으면 실제 오늘)까지 만 연수."""
    if start is None:
        return None
    start, today = as_date(start), as_date(today)
    return today.year - start.year - ((today.month, today.day) < (start.month, start.day))


def first(values):
    return values[0] if values else None


def person_attrs(row, today):
    """colleague_count는 같이 일해 본 사람 수 (WORKED_WITH, 같은 프로젝트에서 기간이 겹친 사람)."""
    return {"start_ym": ym(row["start"]), "hire_ym": ym(row["hire"]), "career_years": career_years(row["start"], today),
            "project_count": row["project_count"], "colleague_count": row["colleague_count"],
            "top_skills": row["top_skills"]}


def project_attrs(row, today):
    program = first(row["program"])
    return {"start": ym(row["start"]), "end": ym(row["end"]), "client": first(row["client"]), "domain": first(row["domain"]),
            "program": {"id": program["id"], "name": program["name"]} if program else None,
            "phase": program["phase"] if program else None, "headcount": row["headcount"]}


def program_attrs(row, today):
    return {"type": row["type"], "client": first(row["client"]), "phase_count": row["phase_count"],
            "start": ym(row["start"]), "end": ym(row["end"])}


def client_attrs(row, today):
    return {"display_name": row["name"], "abbr": row["abbr"], "domain": first(row["domain"])}


NODE_ATTRS = {
    "person": person_attrs,
    "project": project_attrs,
    "program": program_attrs,
    "client": client_attrs,
    "domain": lambda row, today: {},
    "skill": lambda row, today: {"category": row["category"]},
}


def nodes(ids, today=None, run=run_cypher):
    """노드 코드 목록 → 노드 목록 (넣은 순서, 중복 없이). 그래프에 없거나 종류를 모르는 코드(역할 R 등)는 빠진다.
    today는 경력 연수 기준일('YYYY-MM-DD' 또는 날짜). 없으면 실제 오늘."""
    ids = list(dict.fromkeys(ids))
    by_kind = {}
    for code in ids:
        if kind := KIND_OF.get(str(code)[:1]):
            by_kind.setdefault(kind, []).append(code)
    found = {}
    for kind, codes in by_kind.items():
        for row in run(NODE_QUERIES[kind], {"ids": codes}):
            found[row["id"]] = {"id": row["id"], "kind": kind, "name": row["name"], "attrs": NODE_ATTRS[kind](row, today)}
    return [found[code] for code in ids if code in found]


def raw(rel):
    """neo4j Relationship 또는 {"type", "source", "target", "props", "element_id"(선택)} → 뒤의 dict 모양.
    element_id는 Neo4j 선 고유 id. 쿼리로 dict를 만들 때 같은 선이 여러 번 나올 수 있으면 elementId(r)로 넣는다.
    Relationship은 쿼리가 양 끝 노드도 돌려줘야 노드 코드가 채워진다 (RETURN r만 하면 비어 있음). 비어 있으면 오류."""
    if isinstance(rel, dict):
        out = {"props": {}, "element_id": None, **rel}
    else:
        out = {"type": rel.type, "source": rel.start_node.get("id"), "target": rel.end_node.get("id"),
               "props": dict(rel), "element_id": rel.element_id}
    if out.get("source") is None or out.get("target") is None:
        raise ValueError(f"{out.get('type')} 선의 양 끝 노드 코드가 없음. 쿼리에서 path나 양 끝 노드를 같이 돌려줘야 함")
    return out


def unique(values):
    return list(dict.fromkeys(values))


def spans(props):
    """나눠 참여한 구간 (시작, 종료) 원래 날짜. 두 배열 길이가 다르면 짧은 쪽은 None으로 채우고, 둘 다 빈 구간은 뺀다.
    남은 구간이 없으면 시작, 종료로 한 구간. 날짜가 아예 없으면 []."""
    segments = [(s, e) for s, e in zip_longest(props.get("seg_starts") or [], props.get("seg_ends") or [])
                if s is not None or e is not None]
    if segments:
        return segments
    if props.get("start") is None and props.get("end") is None:
        return []
    return [(props.get("start"), props.get("end"))]


def ref(code, names):
    return {"id": code, "name": names.get(code)}


def total(rows, key):
    values = [r[key] for r in rows if r.get(key) is not None]
    return sum(values) if values else None


def worked(rows, names):
    """참여, 입사 전 이력에 같이 있는 칸. 여러 줄이면 역할, 기술, 구간을 모으고 일수를 더한다."""
    return {"roles": [ref(c, names) for c in unique(c for r in rows for c in r.get("role_ids") or [])],
            "techs": [ref(c, names) for c in unique(c for r in rows for c in r.get("tech_ids") or [])],
            "periods": [{"start": ym(s), "end": ym(e)}
                        for s, e in sorted((s for r in rows for s in spans(r)), key=lambda s: (date_key(s[0]), date_key(s[1])))],
            "days": total(rows, "days")}


def participated_attrs(rows, names):
    base = worked(rows, names)
    starts = [r["start"] for r in rows if r.get("start") is not None]
    ends = [r["end"] for r in rows if r.get("end") is not None]
    return {"roles": base["roles"], "techs": base["techs"],
            "start": ym(min(starts, key=date_key, default=None)), "end": ym(max(ends, key=date_key, default=None)),
            "periods": base["periods"], "days": base["days"], "duration_months": total(rows, "duration_months"),
            "planned": any(r.get("period_end_type") == "planned" for r in rows)}


def last_date(row):
    """줄의 가장 늦은 날짜. 줄 종료일과 구간 종료일(없으면 구간 시작일) 중 가장 늦은 것."""
    segments = (date_key(e if e is not None else s) for s, e in spans(row))
    return max(date_key(row.get("end")), max(segments, default=date.min))


def latest_key(row):
    """최근 줄을 고르는 순서. 마지막 날짜 → 가장 늦은 구간 시작일 → 도메인 코드. 들어온 순서와 상관없이 같은 줄이 골라진다."""
    started = max((date_key(s) for s, _ in spans(row)), default=date.min)
    return last_date(row), started, row.get("domain_id") or ""


def pre_hire_attrs(rows, names):
    """도메인은 줄마다 다를 수 있어서 가장 최근 줄 것을 쓴다."""
    latest = max(rows, key=latest_key)
    code = latest.get("domain_id")
    return {**worked(rows, names), "domain": ref(code, names) if code else None}


def has_skill_attrs(rows, names):
    r = rows[0]
    return {"proficiency": r.get("proficiency"), "project_count": r.get("project_count"), "declared": r.get("declared")}


def worked_with_attrs(rows, names):
    r = rows[0]
    return {"shared_project_count": r.get("shared_project_count"),
            "shared_projects": [ref(c, names) for c in r.get("project_ids") or []],
            "overlap_days": r.get("overlap_days")}


EDGE_ATTRS = {
    "PARTICIPATED_IN": participated_attrs,
    "PRE_HIRE_SERVED": pre_hire_attrs,
    "HAS_SKILL": has_skill_attrs,
    "WORKED_WITH": worked_with_attrs,
    "IN_PROGRAM": lambda rows, names: {"phase": rows[0].get("order")},
}


def referenced(rows):
    """선 속성에 든 역할, 기술, 도메인, 프로젝트 코드."""
    codes = set()
    for r in rows:
        codes.update(r.get("role_ids") or [], r.get("tech_ids") or [], r.get("project_ids") or [])
        if r.get("domain_id"):
            codes.add(r["domain_id"])
    return codes


def edge_key(rel):
    """raw() 모양 선 → (source, type, target). WORKED_WITH는 코드 작은 사람이 source."""
    source, target = rel["source"], rel["target"]
    if rel["type"] in UNDIRECTED and target < source:
        source, target = target, source
    return source, rel["type"], target


def edge_id(rel):
    """선 하나(neo4j Relationship 또는 dict)의 id. edges()가 만드는 id와 같다."""
    return "{}-{}-{}".format(*edge_key(raw(rel)))


def edges(rels, run=run_cypher):
    """선 목록 → 선 목록 (처음 나온 순서). 같은 두 노드 사이 같은 종류 선은 하나로 합친다. 모르는 종류는 attrs {}.
    근거 경로는 조건 블록마다 따로 찾아서 같은 선이 여러 번 들어올 수 있다. element_id가 같으면 한 번만 센다."""
    groups, seen = {}, set()
    for rel in map(raw, rels):
        if rel["element_id"] is not None:
            if rel["element_id"] in seen:
                continue
            seen.add(rel["element_id"])
        groups.setdefault(edge_key(rel), []).append(rel["props"])
    # 이름은 attrs를 만드는 선 종류만 찾는다. 처음 보는 종류의 속성(숫자 코드 등)은 보지 않는다
    codes = referenced(p for (_, kind, _), rows in groups.items() if kind in EDGE_ATTRS for p in rows)
    names = {r["id"]: r["name"] for r in run(NAMES, {"ids": list(codes)})} if codes else {}
    out = [{"id": f"{source}-{kind}-{target}", "type": kind, "source": source, "target": target,
            "attrs": EDGE_ATTRS[kind](rows, names) if kind in EDGE_ATTRS else {}}
           for (source, kind, target), rows in groups.items()]
    add_co_participants(out, groups, run)
    return out


def add_co_participants(formatted, groups, run):
    """참여 선 attrs에 co_participant_count: 그 프로젝트에서 이 사람과 기간이 겹치게 일한 사람 수.
    시작일이 없는 참여는 겹침을 알 수 없어 None. 시작일은 periods와 같은 기준(구간 시작일 포함)으로 본다.
    모든 참여 선을 쿼리 한 번으로 센다."""
    dated = [(s, t) for (s, kind, t), rows in groups.items()
             if kind == "PARTICIPATED_IN"
             and any(r.get("start") is not None or any(start is not None for start, _ in spans(r)) for r in rows)]
    counts = {(r["person"], r["project"]): r["n"] for r in run(CO_PARTICIPANTS, {"pairs": [list(p) for p in dated]})} if dated else {}
    dated = set(dated)
    for e in formatted:
        if e["type"] == "PARTICIPATED_IN":
            pair = (e["source"], e["target"])
            e["attrs"]["co_participant_count"] = counts.get(pair, 0) if pair in dated else None


def subgraph(rels, ids=(), today=None, run=run_cypher):
    """선과 노드 코드 → {"nodes", "edges"}. 노드는 ids와 선 양 끝 노드. 양 끝이 다 남은 선만 둔다."""
    formatted = edges(rels, run)
    found = nodes([*ids, *(c for e in formatted for c in (e["source"], e["target"]))], today, run)
    kept = {n["id"] for n in found}
    return {"nodes": found, "edges": [e for e in formatted if e["source"] in kept and e["target"] in kept]}
