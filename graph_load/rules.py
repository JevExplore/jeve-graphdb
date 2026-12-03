"""RDS 행 → 그래프 노드·선 (#31). 전체 적재와 outbox 반영이 같은 규칙을 쓴다.

기준: docs/graph_load_standard.md. 입력은 RDS 열 이름 그대로인 dict (값은 CSV 글자 또는 파이썬 값).

    노드 {"label", "props"}            props에 "id" 포함
    선   {"type", "source", "target", "props"}

- 값이 없는 속성은 넣지 않는다 (Neo4j는 null 속성을 저장하지 않고, 배열 안에도 null을 못 넣는다)
- 날짜는 datetime.date. 적재 드라이버가 Neo4j Date로 바꾼다
"""
from collections import defaultdict
from datetime import date
from itertools import combinations

PROFICIENCY_RANK = {"상": 3, "중": 2, "하": 1}
LABELS = ("Domain", "Client", "Role", "Skill", "Program", "Project", "Person")  # 적재 순서 (Meta 제외)
RELS = ("FOR_CLIENT", "IN_DOMAIN", "IN_PROGRAM", "PARTICIPATED_IN", "PRE_HIRE_SERVED", "HAS_SKILL", "WORKED_WITH")


# ---------------------------------------------------------------- 값 바꾸기

def text(value):
    """빈 글자는 None."""
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def day(value):
    """'YYYY-MM-DD'(뒤에 시간이 붙어도 됨), 'YYYYMMDD', date → date. 없으면 None."""
    if isinstance(value, date):
        return value
    value = text(value)
    if value is None:
        return None
    if len(value) == 8 and value.isdigit():
        value = f"{value[:4]}-{value[4:6]}-{value[6:]}"
    return date.fromisoformat(value[:10])


def number(value):
    value = text(value)
    return None if value is None else int(value)


def flag(value):
    """PostgreSQL CSV의 t/f, true/false, 파이썬 bool → bool."""
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("t", "true", "1")


def days_between(start, end):
    """양 끝 포함 일수. 하나라도 없으면 None."""
    return (end - start).days + 1 if start and end else None


def compact(props):
    """None인 속성을 뺀다."""
    return {k: v for k, v in props.items() if v is not None}


def node(label, **props):
    return {"label": label, "props": compact(props)}


def edge(type_, source, target, **props):
    return {"type": type_, "source": source, "target": target, "props": compact(props)}


# ---------------------------------------------------------------- 노드

def person(row):
    return node("Person", id=row["person_id"], name=text(row["person_name"]),
                start_year=day(row["start_year"]), ax_start_year=day(row["ax_start_year"]))


def project(row):
    return node("Project", id=row["project_id"], name=text(row["name"]),
                start=day(row["contract_start"]), end=day(row["contract_end"]))


def client(row):
    """name은 정식 이름(예: 에스케이브로드밴드), official_name은 화면용 이름(예: SK브로드밴드)."""
    return node("Client", id=row["client_id"], name=text(row["name"]), official_name=text(row["display_name"]),
                abbr=text(row.get("abbr")), dart_code=text(row.get("dart_code")))


def domain(row):
    return node("Domain", id=row["domain_id"], name=text(row["name"]))


def program(row):
    return node("Program", id=row["program_id"], name=text(row["name"]), type=text(row["type"]))


def skill(row):
    return node("Skill", id=row["tech_id"], name=text(row["name"]), category=text(row["category"]))


def role(row):
    return node("Role", id=row["role_id"], name=text(row["name"]), group=text(row["role_group"]),
                full_name=text(row.get("full_name")), ko_name=text(row.get("ko_name")))


# ---------------------------------------------------------------- 마스터 사이 선

def project_links(row):
    """프로젝트 → 고객사, 도메인. 사업 순서(IN_PROGRAM)는 사업 단위로 매기므로 in_program에서."""
    out = []
    if client_id := text(row["client_id"]):
        out.append(edge("FOR_CLIENT", row["project_id"], client_id))
    if domain_id := text(row["domain_id"]):
        out.append(edge("IN_DOMAIN", row["project_id"], domain_id))
    return out


def client_links(row):
    domain_id = text(row.get("domain_id"))
    return [edge("IN_DOMAIN", row["client_id"], domain_id)] if domain_id else []


def program_links(row):
    client_id = text(row.get("client_id"))
    return [edge("FOR_CLIENT", row["program_id"], client_id)] if client_id else []


def in_program(projects):
    """사업 안 순서: 계약 시작일 순, 같으면 프로젝트 코드 순 (1부터). RDS에 순서 칸이 없다."""
    by_program = defaultdict(list)
    for row in projects:
        if program_id := text(row.get("program_id")):
            by_program[program_id].append(row)
    out = []
    for program_id, rows in sorted(by_program.items()):
        rows.sort(key=lambda r: (day(r["contract_start"]) or date.max, r["project_id"]))
        out += [edge("IN_PROGRAM", r["project_id"], program_id, order=i) for i, r in enumerate(rows, start=1)]
    return out


# ---------------------------------------------------------------- 사람 중심 선

def participation(row, segments, roles, techs):
    """final.participation 한 줄 → 참여 선 하나. 입사 전이면 사람 → 고객사, 아니면 사람 → 프로젝트.

    segments: 그 참여의 구간 행들. roles, techs: 구간 row_id → 코드 목록 (segment_role, segment_tech).
    프로젝트도 고객사도 없어 이을 곳이 없으면 None.
    """
    segments = sorted(segments, key=lambda s: number(s["segment_no"]) or 0)
    seg_ids = [s["row_id"] for s in segments]
    seg_roles = [sorted(set(roles.get(i, ()))) for i in seg_ids]
    seg_techs = [sorted(set(techs.get(i, ()))) for i in seg_ids]
    start, end = day(row["period_start"]), day(row["period_end"])
    starts, ends = [day(s["period_start"]) for s in segments], [day(s["period_end"]) for s in segments]
    dated = bool(segments) and all(starts) and all(ends)  # 날짜 없는 구간이 하나라도 있으면 구간 날짜를 안 넣는다
    pre_hire = flag(row["pre_hire"])
    props = dict(
        participation_id=row["participation_id"],
        source_row_ids=seg_ids,
        role_ids=sorted({c for codes in seg_roles for c in codes}),
        tech_ids=sorted({c for codes in seg_techs for c in codes}),
        start=start, end=end, days=days_between(start, end),
        duration_months=number(row["duration_months"]) if not (start and end) else None,  # 개월 수만 아는 참여에만
        period_end_type=text(row["period_end_type"]),
        segment_count=len(segments),
        seg_row_ids=seg_ids,
        seg_starts=starts if dated else None, seg_ends=ends if dated else None,
        seg_role_ids=[",".join(codes) for codes in seg_roles],
        seg_tech_ids=[",".join(codes) for codes in seg_techs],
    )
    if pre_hire:
        target = text(row["client_id"])
        return edge("PRE_HIRE_SERVED", row["person_id"], target, **props, domain_id=text(row["domain_id"])) if target else None
    target = text(row["project_id"])
    return edge("PARTICIPATED_IN", row["person_id"], target, **props) if target else None


def has_skill(row):
    proficiency = text(row["proficiency"])
    return edge("HAS_SKILL", row["person_id"], row["tech_id"], proficiency=proficiency,
                proficiency_rank=PROFICIENCY_RANK.get(proficiency), project_count=number(row["project_count"]),
                declared=flag(row["declared"]))


def worked_with(participations):
    """같은 프로젝트에서 참여 기간이 하루라도 겹친 두 사람마다 선 하나. 코드 작은 사람이 source.

    participations: 참여 선(participation()의 결과). 사내 참여 중 시작일, 종료일이 다 있는 것만 본다.
    한 사람이 같은 프로젝트에 여러 번 참여했으면 그 프로젝트의 겹친 기간을 합친다.
    """
    by_project = defaultdict(list)
    for p in participations:
        if p["type"] == "PARTICIPATED_IN" and p["props"].get("start") and p["props"].get("end"):
            by_project[p["target"]].append(p)
    pairs = defaultdict(lambda: defaultdict(list))  # (a, b) → 프로젝트 → 겹친 기간들
    for project_id, rows in by_project.items():
        for x, y in combinations(rows, 2):
            if x["source"] == y["source"]:
                continue
            s = max(x["props"]["start"], y["props"]["start"])
            e = min(x["props"]["end"], y["props"]["end"])
            if s <= e:
                pairs[tuple(sorted((x["source"], y["source"])))][project_id].append((s, e))
    out = []
    for (a, b), by in sorted(pairs.items()):
        projects = sorted(by)
        out.append(edge("WORKED_WITH", a, b, project_ids=projects,
                        starts=[min(s for s, _ in by[p]) for p in projects],
                        ends=[max(e for _, e in by[p]) for p in projects],
                        shared_project_count=len(projects),
                        overlap_days=sum(merged_days(by[p]) for p in projects)))
    return out


def merged_days(spans):
    """겹치는 기간을 합친 뒤 일수 합 (같은 날을 두 번 세지 않음)."""
    total, cur = 0, None
    for s, e in sorted(spans):
        if cur and s <= cur[1]:
            cur = (cur[0], max(cur[1], e))
            continue
        if cur:
            total += days_between(*cur)
        cur = (s, e)
    return total + (days_between(*cur) if cur else 0)


# ---------------------------------------------------------------- 전체

def build(tables):
    """RDS 테이블들 → {"nodes": [...], "edges": [...], "skipped": [...]}.

    tables 키: person, project, client, domain, program, tech, role,
    participation, participation_segment, segment_role, segment_tech, person_tech
    """
    nodes = ([domain(r) for r in tables["domain"]] + [client(r) for r in tables["client"]]
             + [role(r) for r in tables["role"]] + [skill(r) for r in tables["tech"]]
             + [program(r) for r in tables["program"]] + [project(r) for r in tables["project"]]
             + [person(r) for r in tables["person"]])

    segments, roles, techs = defaultdict(list), defaultdict(list), defaultdict(list)
    for s in tables["participation_segment"]:
        segments[s["participation_id"]].append(s)
    for r in tables["segment_role"]:
        roles[r["row_id"]].append(r["role_id"])
    for r in tables["segment_tech"]:
        techs[r["row_id"]].append(r["tech_id"])

    joins, skipped = [], []
    for row in tables["participation"]:
        got = participation(row, segments[row["participation_id"]], roles, techs)
        (joins if got else skipped).append(got or {"participation_id": row["participation_id"], "why": "이을 프로젝트·고객사 없음"})

    edges = ([e for r in tables["project"] for e in project_links(r)] + [e for r in tables["client"] for e in client_links(r)]
             + [e for r in tables["program"] for e in program_links(r)] + in_program(tables["project"])
             + joins + [has_skill(r) for r in tables["person_tech"]] + worked_with(joins))
    return {"nodes": nodes, "edges": edges, "skipped": skipped}


def missing_ends(graph):
    """양 끝 노드가 없는 선 (적재하면 조용히 빠지므로 미리 알린다)."""
    ids = {n["props"]["id"] for n in graph["nodes"]}
    return [e for e in graph["edges"] if e["source"] not in ids or e["target"] not in ids]
