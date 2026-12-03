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

from cypher_conversion.run import run_cypher

KIND_OF = {"V": "person", "P": "project", "B": "program", "C": "client", "D": "domain", "S": "skill"}
TOP_SKILLS = 5

CLIENT = "COLLECT { MATCH (n)-[:FOR_CLIENT]->(c:Client) RETURN {id: c.id, name: coalesce(c.official_name, c.name)} ORDER BY c.id LIMIT 1 }"
DOMAIN = "COLLECT { MATCH (n)-[:IN_DOMAIN]->(d:Domain) RETURN {id: d.id, name: d.name} ORDER BY d.id LIMIT 1 }"

NODE_QUERIES = {
    "person": f"""MATCH (n:Person) WHERE n.id IN $ids
RETURN n.id AS id, n.name AS name, n.start_year AS start, n.ax_start_year AS hire,
       COUNT {{ MATCH (n)-[:PARTICIPATED_IN]->(j:Project) RETURN DISTINCT j }} AS project_count,
       COUNT {{ MATCH (n)-[:WORKED_WITH]-(o:Person) RETURN DISTINCT o }} AS colleague_count,
       COLLECT {{ MATCH (n)-[h:HAS_SKILL]->(s:Skill)
                 WITH s, max(h.proficiency_rank) AS rank, max(h.project_count) AS used
                 RETURN {{id: s.id, name: s.name}} ORDER BY rank DESC, used DESC, s.id LIMIT {TOP_SKILLS} }} AS top_skills""",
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

def ym(value):
    """Neo4j·파이썬 날짜나 'YYYY-MM-DD' → 'YYYY-MM'. 없으면 None."""
    if value is None:
        return None
    if isinstance(value, str):
        return value[:7]
    return f"{value.year:04d}-{value.month:02d}"


def as_date(today):
    if today is None:
        return date.today()
    if isinstance(today, str):
        return date.fromisoformat(today)
    return date(today.year, today.month, today.day)


def career_years(start, today=None):
    """start부터 기준일(today, 없으면 실제 오늘)까지 만 연수."""
    if start is None:
        return None
    today = as_date(today)
    return today.year - start.year - ((today.month, today.day) < (start.month, start.day))


def first(values):
    return values[0] if values else None


def person_attrs(row, today):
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
