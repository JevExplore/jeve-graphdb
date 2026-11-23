"""그래프 없이 normalized 데이터로 같은 조건을 직접 계산한다. Cypher 결과와 비교하는 기준이다.

그래프와 같게 프로젝트의 고객사, 도메인은 project_master 기준이고 사업은 program.json의 project_ids다.
"""
from datetime import date, timedelta
from functools import cache

from cypher_conversion.build import DAYS_PER_YEAR
from query_normalization.masking import read, skeleton


def to_date(text):
    return date(int(text[:4]), int(text[4:6]), int(text[6:8]))


@cache
def data():
    projects = {p["id"]: p for p in read("master/project_master.json")}
    programs = {}
    for g in read("master/program.json"):
        for pid in g["project_ids"]:
            programs.setdefault(pid, set()).add(g["id"])
    people, rows = {}, []
    for path in sorted((skeleton() / "normalized").glob("*.json")):
        person = read(f"normalized/{path.name}")
        people[person["person_id"]] = person["person_name"]
        for r in person["project"]:
            row = {"person": person["person_id"], "pre_hire": r["pre_hire"], "project": r["project_id"],
                   "role_ids": set(r["role_ids"]), "tech_ids": set(r["tech_ids"]),
                   "start": to_date(r["period_start"]), "end": to_date(r["period_end"])}
            if r["pre_hire"]:
                row.update(client=r["client_id"], domain=r["domain_id"], programs=set())
            else:
                master = projects[r["project_id"]]
                row.update(client=master["client_id"], domain=master["domain_id"],
                           programs=programs.get(r["project_id"], set()))
            rows.append(row)
    return people, rows


def codes(field):
    return [set(v["codes"]) for v in field["values"]]


def list_ok(field, have):
    """have(코드 집합) → 그 줄이 맞는지. any는 코드 하나라도, all은 값마다 하나라도."""
    groups = codes(field)
    if field.get("match") == "all":
        return all(have(g) for g in groups)
    return have(set().union(*groups))


def years_ago(n):
    today = date.today()
    try:
        return today.replace(year=today.year - n)
    except ValueError:          # 2월 29일
        return today.replace(year=today.year - n, day=28)


def period_ok(period, row):
    if period["kind"] == "recent_years":
        return row["end"] >= years_ago(period["value"])
    return ((not period.get("from") or row["end"] >= date.fromisoformat(period["from"]))
            and (not period.get("to") or row["start"] <= date.fromisoformat(period["to"])))


def row_ok(block, row):
    if row["pre_hire"] and (block.get("project") or block.get("program")):
        return False
    checks = [
        ("project", lambda f: row["project"] in f["codes"]),
        ("program", lambda f: bool(row["programs"] & set(f["codes"]))),
        ("client", lambda f: list_ok(f, lambda g: row["client"] in g)),
        ("domain", lambda f: list_ok(f, lambda g: row["domain"] in g)),
        ("role", lambda f: list_ok(f, lambda g: bool(row["role_ids"] & g))),
        ("tech", lambda f: list_ok(f, lambda g: bool(row["tech_ids"] & g))),
        ("period", lambda f: period_ok(f, row)),
    ]
    return all(test(block[key]) for key, test in checks if block.get(key))


def merged_days(intervals):
    total, end = 0, None
    for s, e in sorted(intervals):
        if end is None or s > end:
            total += (e - s).days + 1
            end = e
        elif e > end:
            total += (e - end).days
            end = e
    return total


def participation(block, person):
    _, rows = data()
    mine = [r for r in rows if r["person"] == person and row_ok(block, r)]
    in_house = [r for r in mine if not r["pre_hire"]]
    if not in_house:
        return False
    if block.get("min_count") and len({r["project"] for r in in_house}) < block["min_count"]:
        return False
    if block.get("min_years") is not None or block.get("max_years") is not None:
        days = merged_days([(r["start"], r["end"]) for r in mine])
        if block.get("min_years") is not None and days < block["min_years"] * DAYS_PER_YEAR:
            return False
        if block.get("max_years") is not None and days > block["max_years"] * DAYS_PER_YEAR:
            return False
    return True


BLOCKS = {"participation": participation}


def matches(block, person):
    return BLOCKS[block["type"]](block, person) != bool(block.get("negate"))


def answer(query):
    people, _ = data()
    found = sorted(p for p in people if all(matches(b, p) for b in query["blocks"]))
    shape = query["answer_shape"]["type"]
    if shape == "count":
        return [{"count": len(found)}]
    return [{"id": p, "name": people[p]} for p in found]
