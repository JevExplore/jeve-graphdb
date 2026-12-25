"""고른 사람 2~5명 비교. 결과에서 후보를 좁힌 뒤 누가 무엇을 얼마나 했는지 한 표로 본다.

개월 수와 같이 일한 기간은 메모리에 읽어 둔 이력(agent/history.py)으로 센다.
이력에 없는 숙련도와 프로젝트 이름만 그래프에서 한 번 읽는다. LLM은 쓰지 않는다.
"""
from datetime import date
from itertools import combinations

from agent import history
from agent.graph import NotFound, read_tx
from agent.history import FACETS, PRE_HIRE
from agent.ranking import Span, experience, flat, months, overlap, settings
from cypher_conversion.graph_format import as_date

ROWS = 8  # 종류마다 보여 줄 줄 수
PROJECTS = 3  # 두 사람이 같이 한 프로젝트 이름을 보여 줄 개수

SKILLS = """MATCH (p:Person)-[h:HAS_SKILL]->(s:Skill) WHERE p.id IN $people
WITH p, s, h ORDER BY coalesce(h.proficiency_rank, 0) DESC
RETURN p.id AS person, s.id AS code, collect(h.proficiency)[0] AS level"""
PROJECT_NAMES = "MATCH (j:Project) WHERE j.id IN $ids RETURN j.id AS id, j.name AS name"


def compare(people, today, run=None):
    """{"people", "together", "kinds"}. 표의 칸(cells)은 people과 같은 순서다. 없는 사람이 있으면 NotFound."""
    if not (known := history.current()):  # 서버가 막 떠서 이력을 읽는 중. 잠시 뒤 다시 하면 된다
        raise RuntimeError("이력을 아직 못 읽음")
    if missing := [p for p in people if p not in known.people]:
        raise NotFound(missing[0])
    until = as_date(today).toordinal() + 1
    pairs = [(a, b, *shared(known.table, a, b, until)) for a, b in combinations(people, 2)]
    pairs = [pair for pair in pairs if pair[2]]
    with read_tx(run) as tx_run:
        levels = {(r["person"], r["code"]): r["level"] for r in tx_run(SKILLS, {"people": people})}
        ids = sorted({j for _, _, works, _ in pairs for j in works[:PROJECTS]})
        names = {r["id"]: r["name"] for r in tx_run(PROJECT_NAMES, {"ids": ids})} if ids else {}
    return {
        "people": [{"person_id": p, "name": known.people[p].name, "busy": history.busy(p, today), "projects": len(in_house(known.table, p, until))}
                   for p in people],
        "together": [{"people": [a, b], "months": spent, "total": len(works), "projects": [names[j] for j in works[:PROJECTS] if names.get(j)]}
                     for a, b, works, spent in pairs],
        "kinds": [{"kind": kind, **rows(known, kind, people, levels if kind == "tech" else {}, until)} for kind in FACETS],
    }


def in_house(table, person, until):
    """{프로젝트: 이 사람의 이력 줄}. 아직 시작하지 않은 일은 뺀다."""
    out = {}
    for i in table.of.get(person, ()):
        line = table.lines[i]
        if PRE_HIRE not in line.values and (line.start is None or line.start < until):
            out.setdefault(line.work, []).append(line)
    return out


def shared(table, a, b, until):
    """(둘 다 참여한 프로젝트, 겹친 개월 수). 많이 겹친 프로젝트부터. 날짜를 몰라 겹쳤는지 알 수 없으면 개월 수는 None."""
    mine, theirs = in_house(table, a, until), in_house(table, b, until)
    spent, unsure = {}, False
    for work in mine.keys() & theirs.keys():
        spent[work] = overlap(dated(mine[work], until), dated(theirs[work], until))
        unsure |= any(line.start is None for line in (*mine[work], *theirs[work]))
    works = sorted(spent, key=lambda j: (-months(spent[j]), j))
    total = months([s for spans in spent.values() for s in spans])
    return works, at_least_one(total) if total else None if unsure else 0


def dated(lines, until):
    return [Span(line.start, min(line.end or until, until)) for line in lines if line.start is not None]


def rows(known, kind, people, levels, until):
    """{"total", "rows"}. 여럿이 한 것, 많이 한 것부터(최근 경험을 더 쳐 준다). 사람마다 개월 수가 가장 많은 것은 혼자 한 것이라도 넣는다."""
    recent, table, cells, amount = settings().recent_years, known.table, {}, {}
    mine = set().union(*(table.of.get(p, ()) for p in people))
    for code in {code for i in mine for k, code in table.lines[i].values if k == kind} | {code for _, code in levels}:
        if (kind, code) not in known.names:
            continue
        ids = mine & table.by.get((kind, code), set())
        found = {p: flat(works) for p, works in table.people(ids, until).items()}
        for p in people:
            if p in found or (p, code) in levels:
                spans = found.get(p, [])
                amount.setdefault(code, {})[p] = experience(spans, until, recent) if spans else 0.0
                cells[code, p] = cell(spans, [table.lines[i] for i in ids if table.lines[i].person == p], levels.get((p, code)), until)

    def rank(code):
        return -len(amount[code]), -sum(amount[code].values()), known.names[kind, code], code
    order = sorted(amount, key=rank)
    best = [min((c for c in order if p in amount[c]), key=lambda c: (-(cells[c, p]["months"] or 0), rank(c)), default=None) for p in people]
    kept = set([c for c in dict.fromkeys(best + order) if c is not None][:ROWS])
    return {"total": len(order), "rows": [{"name": known.names[kind, c], "cells": [cells.get((c, p)) for p in people]} for c in order if c in kept]}


def cell(spans, lines, level, until):
    """한 칸. months는 겹친 기간을 한 번만 센 개월 수이고, 보유로만 등록한 기술이면 None. last는 마지막 달이고, 날짜를 모르는 이력이 섞였으면 None."""
    started = [line for line in lines if line.start is None or line.start < until]
    ongoing = any(history.ongoing(line, until) for line in started)
    known = started and not ongoing and all(line.end is not None for line in started)
    return {"months": at_least_one(months(spans)) if spans else None, "ongoing": ongoing,
            "last": f"{date.fromordinal(min(until, max(line.end for line in started)) - 1):%Y-%m}" if known else None, "level": level}


def at_least_one(value):
    """개월 수. 한 달이 안 되면 0으로 보이지 않게 1로 올린다."""
    return max(1, round(value))
