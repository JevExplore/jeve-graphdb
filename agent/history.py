"""그래프의 참여 이력을 근거 표(agent/ranking.py)로 옮기고, 질문 조건에 맞는 줄을 찾는다 (#215).

이력은 메모리에 한 번 읽어 두고, 그래프가 다시 적재됐을 때만 뒤에서 새로 읽는다. 읽는 동안에는 앞서 읽은 이력을 쓴다.
검색은 이 이력이 없어도 된다. 못 읽었으면 순서만 이름순이 된다 (agent/order.py).

조건에 맞는 사람은 검색이 이미 찾았다. 여기서는 그 사람들이 조건에 맞는 일을 언제 얼마나 했는지만 센다.
"""
import logging
from calendar import monthrange
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Lock
from time import monotonic
from typing import NamedTuple

from agent.ranking import MONTH, Condition, Line, Span, Table
from cypher_conversion.build import codes, or_groups
from cypher_conversion.build import months as to_months
from cypher_conversion.graph_format import as_date
from cypher_conversion.run import run_cypher

WAIT_SECONDS = 1  # 서버가 뜬 뒤 첫 검색은 읽기 시작한 때부터 이만큼까지 기다린다
RETRY_SECONDS = 60  # 읽기에 실패하면 이만큼 쉬었다가 다시 읽는다. 그동안은 기다리지 않고 이름순으로 답한다
READ_TIMEOUT_SECONDS = 60  # 뒤에서 읽어서 검색(10초)보다 넉넉히 준다
KINDS = ("project", "program", "client", "domain", "role", "tech")  # 표의 값 종류. 조건 블록의 칸 이름과 같다
UPPER = ("max_years", "max_proficiency", "max_project_count")  # "조금 써 본"을 많이 한 순으로 세우면 뜻이 뒤집힌다. 거르기만 한다
PRE_HIRE = ("stage", "pre_hire")  # 입사 전 이력 줄에 붙는 값
END_ONLY = ("stage", "end_only")  # 끝난 날만 아는 줄에 붙는 값
SHOWN = 3  # 값이 여럿인 조건("백엔드"는 기술 16개)에서 이름을 보여 줄 개수

PEOPLE = "MATCH (p:Person) RETURN p.id AS id, p.name AS name, p.ax_start_year AS hire, p.start_year AS career"
PROJECTS = """MATCH (j:Project)
RETURN j.id AS id, j.start AS start, j.end AS end, [(j)-[:FOR_CLIENT]->(c:Client) | c.id] AS client,
       [(j)-[:IN_DOMAIN]->(d:Domain) | d.id] AS domain, [(j)-[:IN_PROGRAM]->(g:Program) | g.id] AS program"""
LINE = """p.id AS person, r.participation_id AS id, r.start AS start, r.end AS end, r.duration_months AS months,
       r.role_ids AS role, r.tech_ids AS tech"""
IN_HOUSE = f"MATCH (p:Person)-[r:PARTICIPATED_IN]->(j:Project) RETURN {LINE}, j.id AS project"
BEFORE = f"MATCH (p:Person)-[r:PRE_HIRE_SERVED]->(c:Client) RETURN {LINE}, c.id AS client, r.domain_id AS domain"

log = logging.getLogger(__name__)


class Person(NamedTuple):
    name: str
    hire: date | None
    career: date | None


class History(NamedTuple):
    people: dict  # 사람 코드 → Person
    table: Table


# ---------------------------------------------------------------- 읽기

def read():
    return history(*(run_cypher(cypher, {}, timeout=READ_TIMEOUT_SECONDS) for cypher in (PEOPLE, PROJECTS, IN_HOUSE, BEFORE)))


def history(people, projects, in_house, before):
    """그래프에서 읽은 줄 → History. 고객사, 도메인, 사업은 검색과 같게 프로젝트 것을 본다."""
    people = {r["id"]: Person(r["name"] or "", *(r[k] and as_date(r[k]) for k in ("hire", "career"))) for r in people}
    places = {r["id"]: r for r in projects}
    lines = []
    for r in in_house:
        place = places[r["project"]]
        at = {"project": [r["project"]], **{kind: place[kind] for kind in ("program", "client", "domain")}}
        lines.append(line(r, r["project"], at, day(place["start"]), day(place["end"], 1)))
    for r in before:
        known = people.get(r["person"]) or Person("", None, None)
        at = {"client": [r["client"]], "domain": [r["domain"]]}
        lines.append(line(r, r["id"], at, day(known.career), day(known.hire), PRE_HIRE))
    return History(people, Table(lines))


def line(row, work, at, opened, closed, *marks):
    start, end, months = day(row["start"]), day(row["end"], 1), row["months"]
    if start is None and end is not None:
        if months:  # 끝난 날과 개월 수를 알면 시작도 안다
            start = end - round(months * MONTH)
        else:
            marks = (*marks, END_ONLY)
            closed = end if closed is None else min(closed, end)
            if opened is None or opened >= closed:  # 언제 시작했을지 짐작할 날짜가 없으면 끝난 날 앞 1년으로 본다
                opened = closed - round(12 * MONTH)
    values = {(kind, code) for kind, found in {**at, "role": row["role"], "tech": row["tech"]}.items() for code in found or () if code}
    room = (opened, closed) if opened is not None and (closed is None or opened < closed) else None
    return Line(row["person"], start, end if start is not None else None, work, frozenset(values | set(marks)), months, room)


def day(value, after=0):
    return None if value is None else as_date(value).toordinal() + after


# ---------------------------------------------------------------- 메모리에 두기

_lock = Lock()
_reader = ThreadPoolExecutor(max_workers=1, thread_name_prefix="history")
_held = None  # (그래프 판, History)
_reading = None  # 읽는 중인 (작업, 시작 시각)
_failed = None  # 마지막으로 실패한 시각


def refresh(version):
    """그래프 판(적재 시각)이 바뀌었으면 뒤에서 새로 읽는다. 기다리지 않는다."""
    global _reading
    with _lock:
        resting = _failed is not None and monotonic() - _failed < RETRY_SECONDS
        if _reading is None and not resting and (_held is None or _held[0] != version):
            _reading = _reader.submit(_load, version), monotonic()


def _load(version):
    global _held, _reading, _failed
    try:
        got = read()
        with _lock:
            _held, _failed = (version, got), None
    except Exception as e:  # 곁들이는 정보라 검색을 막지 않는다
        log.warning("이력을 읽지 못함: %s", type(e).__name__)
        with _lock:
            _failed = monotonic()
    finally:
        with _lock:
            _reading = None


def current():
    """읽어 둔 이력. 없으면 None."""
    with _lock:
        held, reading = _held, _reading
    if held is None and reading is not None:
        work, started = reading
        try:
            work.result(timeout=max(0, started + WAIT_SECONDS - monotonic()))
        except TimeoutError:
            return None
        held = _held
    return held and held[1]


# ---------------------------------------------------------------- 조건 블록 → 맞는 이력

def conditions(blocks, table, today):
    """추천순으로 잴 조건 [Condition]. 사람을 거르기만 하는 조건(제외, 입사일, 사람 지정, 이하)은 뺀다.
    "또는"으로 묶인 조건은 하나로 합친다."""
    until, groups, out, done = as_date(today).toordinal() + 1, or_groups(blocks), [], set()
    for block in blocks:
        group = block.get("or_group")
        if group not in groups:
            out += measured(block, table, until)
        elif group not in done:
            done.add(group)
            found = [measured(b, table, until) for b in groups[group]]
            if parts := [c for each in found for c in each]:
                out.append(either(parts, all(found)))
    return out


def either(parts, complete):
    """"또는"으로 묶인 조건을 하나로. complete는 묶인 블록을 모두 이력으로 잴 수 있었는지."""
    people, windowed = {}, all(p.windowed for p in parts)
    for part in parts:
        for person, works in part.people.items():
            mine = people.setdefault(person, {})
            for work, spans in works.items():
                mine.setdefault(work, []).extend(spans)
    return Condition(" 또는 ".join(dict.fromkeys(p.label for p in parts)), people, windowed,
                     mixed=not complete or (not windowed and any(p.windowed for p in parts)))


def measured(block, table, until):
    """블록 하나에서 잴 조건들. 없으면 빈 목록."""
    if block.get("negate") or any(block.get(k) is not None for k in UPPER):
        return []
    kind = block["type"]
    if kind == "compare":  # 더 길어야 하는 쪽을 잰다
        return measured({**block["left"], "type": "participation"}, table, until)
    if kind == "worked_with":
        return [Condition(f"{text(block['person'])}님과 같이", together(block, table, until))]
    if not any(block.get(k) for k in KINDS) or kind not in ("participation", "pre_hire", "has_skill", "program_all_stages"):
        return []
    if kind == "has_skill" and block["tech"].get("match") == "all":  # 둘 다 할 줄 알면 되고, 한 프로젝트에서 같이 썼을 필요는 없다
        return [Condition(text(v), table.people(matching({"tech": v}, table), until)) for v in block["tech"]["values"]]
    ids = matching(block, table)
    if kind == "pre_hire":
        ids &= table.by[PRE_HIRE]
    ids, window = within(block.get("period"), ids, table, until)
    label = " · ".join(text(block[k]) for k in KINDS if block.get(k))
    return [Condition(label, table.people(ids, until, window), window is not None)]


def matching(block, table):
    """블록의 이름 조건에 모두 맞는 줄. 칸 안의 값이 여럿이면 match(any, all)대로."""
    found = []
    for kind in KINDS:
        if value := block.get(kind):
            groups = [codes(v) for v in value.get("values", [value])]
            groups = groups if value.get("match") == "all" else [[c for g in groups for c in g]]
            found += [set().union(*(table.by.get((kind, c), ()) for c in g)) for g in groups]
    return set.intersection(*found)


def within(period, ids, table, until):
    """(기간에 맞는 줄, 셀 범위). 고르는 기준은 검색(build.py period_conditions)과 같고, 그중 기간 안의 부분만 센다."""
    if not period:
        return ids, None
    lines = table.lines
    if period["kind"] == "current":  # 지금 하는 일은 시작부터 센다
        return {i for i in ids if PRE_HIRE not in lines[i].values and lines[i].start is not None and lines[i].start < until
                and (lines[i].end is None or lines[i].end > until)}, None
    if period["kind"] == "recent_years":
        window = months_before(date.fromordinal(until - 1), to_months(period["value"])).toordinal(), until
    else:
        window = day(period.get("from")) or 0, day(period.get("to"), 1) or until

    def fits(line):
        if period["kind"] == "filter" and line.room and PRE_HIRE not in line.values:
            # 화면 기간 탭은 프로젝트 날짜를 먼저 본다. 참여 날짜를 몰라도 프로젝트가 겹치면 맞는다
            return line.room[0] < window[1] and (line.room[1] or until) > window[0]
        # 끝난 날만 알면 언제 시작했는지 모르니, "~까지"가 있는 기간에는 검색처럼 맞지 않는 것으로 본다
        return line.start is not None or (END_ONLY in line.values and (period["kind"] == "filter" or not period.get("to")))
    return {i for i in ids if fits(lines[i])}, window


def months_before(today, months):
    year, month = divmod(today.year * 12 + today.month - 1 - months, 12)
    return date(year, month + 1, min(today.day, monthrange(year, month + 1)[1]))


def together(block, table, until):
    """상대와 같은 프로젝트에서 기간이 겹친 만큼. 같이 일한 곳이 있으면 그 곳에 맞는 내 이력만 (build.py shared_matches와 같은 기준)."""
    partners = set(codes(block["person"]))
    places = {k: block[k] for k in KINDS if block.get(k)}
    allowed = matching(places, table) if places else None
    theirs = {}
    for i in {i for p in partners for i in table.of.get(p, ())} - table.by.get(PRE_HIRE, set()):
        if table.lines[i].start is not None and table.lines[i].end is not None:
            theirs.setdefault(table.lines[i].work, []).append(table.lines[i])
    out = {}
    for work, others in theirs.items():
        for i in table.by[("project", work)]:
            mine = table.lines[i]
            if mine.start is None or mine.end is None or (allowed is not None and i not in allowed):
                continue
            for other in others:
                start, end = max(mine.start, other.start), min(mine.end, other.end, until)
                if start < end and mine.person != other.person:
                    out.setdefault(mine.person, {}).setdefault(work, []).append(Span(start, end))
    return out


def text(value):
    """조건 값을 화면에 보여 줄 말로. 질문에 적힌 표현을 그대로 쓴다."""
    if "values" not in value:
        return value.get("text") or "조건"
    texts = [v.get("text") or "조건" for v in value["values"]]
    label = (" · " if value.get("match") == "all" else " 또는 ").join(texts[:SHOWN])
    return label if len(texts) <= SHOWN else f"{label} 등 {len(texts)}개"
