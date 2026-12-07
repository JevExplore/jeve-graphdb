"""그래프 없이 n_data(n_nor, n_master)로 같은 조건을 직접 계산한다. Cypher 결과와 비교하는 기준이다.

이력 한 줄은 n_nor의 참여(participation) 하나다. 그래프의 PARTICIPATED_IN, PRE_HIRE_SERVED 선 하나와 같다.
그래프와 같게 프로젝트의 고객사, 도메인은 project_master 기준이고 사업은 program.json의 project_ids다.
"""
from datetime import date, timedelta
from functools import cache

from cypher_conversion.build import DAYS_PER_YEAR
from query_normalization.data import data_dir, read


TODAY = None  # answer(today=...)로 정한다. 없으면 실제 오늘


def today():
    return TODAY or date.today()


def to_date(text):
    if not text:
        return None
    return date(int(text[:4]), int(text[4:6]), int(text[6:8]))


@cache
def data(unlinked_pre_hire=False):
    """(사람, 이력 줄). 고객사 없는 입사 전 이력은 PRE_HIRE_SERVED 선이 없어서 뺀다.
    unlinked_pre_hire면 그 줄도 둔다 (HAS_SKILL.project_count는 final.person_tech에서 따로 적재해 그 줄도 센다)."""
    projects = {p["id"]: p for p in read("n_master/project_master.json")}
    programs = {}
    for g in read("n_master/program.json"):
        for pid in g["project_ids"]:
            programs.setdefault(pid, set()).add(g["id"])
    people, rows = {}, []
    for path in sorted((data_dir() / "n_nor").glob("*.json")):
        person = read(f"n_nor/{path.name}")
        people[person["person_id"]] = {"name": person["person_name"],
                                       "hire": to_date(person["ax_start_year"]),
                                       "career": to_date(person["start_year"]),
                                       "held": {h["tech_id"] for h in person["held_tech"]}}
        for r in person["project"]:
            if r["pre_hire"] and not str(r["client_id"] or "").strip() and not unlinked_pre_hire:
                continue  # 적재기도 고객사 없는 입사 전 이력에는 PRE_HIRE_SERVED 선을 만들지 않는다 (graph_load/rules.py)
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
    """오늘에서 N년 전. 소수 연수는 개월로 반올림하고, 없는 날(2월 29일, 31일)은 그 달 마지막 날 (Neo4j duration과 같게)."""
    day = today()
    total = day.year * 12 + day.month - 1 - round(n * 12)
    year, month = divmod(total, 12)
    month += 1
    last = (date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)).day
    return date(year, month, min(day.day, last))


def end_of(row):
    """종료일이 없으면 진행 중으로 보고 오늘."""
    return row["end"] or today()


def spans(rows):
    """기간 합에 넣을 줄(시작일이 오늘이나 그 전)의 (시작일, 오늘까지 자른 종료일)."""
    day = today()
    return [(r["start"], min(end_of(r), day)) for r in rows if r["start"] and r["start"] <= day]


def period_ok(period, row):
    if period["kind"] == "current":  # 기준일에 진행 중: 시작일 ≤ 기준일 < 종료일. 종료일이 없으면 진행 중
        return row["start"] is not None and row["start"] <= today() and (row["end"] is None or today() < row["end"])
    if row["start"] is None and row["end"] is None and (period["kind"] == "recent_years" or period.get("from")):
        return False  # 개월 수만 있는 이력은 날짜 조건에 맞지 않는다
    if period["kind"] == "recent_years":
        return end_of(row) >= years_ago(period["value"])
    return ((not period.get("from") or end_of(row) >= date.fromisoformat(period["from"]))
            and (not period.get("to") or (row["start"] is not None and row["start"] <= date.fromisoformat(period["to"]))))


def row_ok(block, row):
    if row["pre_hire"] and (block.get("project") or block.get("program")):
        return False
    if row["pre_hire"] and (block.get("period") or {}).get("kind") == "current":  # 진행 중은 사내 참여만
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


def count_projects(rows):
    """사내 프로젝트 수 + 입사 전 이력 줄 수 (2026-11-23 합의)."""
    return len({r["project"] for r in rows if not r["pre_hire"]}) + sum(r["pre_hire"] for r in rows)


def participation(block, person, pre_hire_too=False, started=False):
    """pre_hire_too는 재는 질문의 기준 블록 (#150). 입사 전 이력만 있어도 맞는다.
    started는 기간을 재는 질문. 그때 입사 전 이력은 기간 합에 드는(시작한) 것만 본다."""
    _, rows = data()
    mine = [r for r in rows if r["person"] == person and row_ok(block, r)]
    in_house = [r for r in mine if not r["pre_hire"]]
    pre = [r for r in mine if r["pre_hire"] and (not started or (r["start"] and r["start"] <= today()))]
    if not (in_house or (pre_hire_too and pre)):
        return False
    if block.get("min_count") and count_projects(mine) < block["min_count"]:
        return False
    if block.get("min_years") is not None or block.get("max_years") is not None:
        days = merged_days(spans(mine))
        if block.get("min_years") is not None and days < block["min_years"] * DAYS_PER_YEAR:
            return False
        if block.get("max_years") is not None and days > block["max_years"] * DAYS_PER_YEAR:
            return False
    return True


# ---------------------------------------------------------------- 나머지 블록

def rank(project_count):
    """숙련도 기준 (팀 결정 2026-11-11): 기술을 쓴 이력 줄 수. 7 이상 상, 3~6 중, 0~2 하."""
    return 3 if project_count >= 7 else 2 if project_count >= 3 else 1


RANKS = {"상": 3, "중": 2, "하": 1}


def skill_ok(block, person, tech):
    """보유 기술 하나가 숙련도, 프로젝트 수 조건에 맞는지. 프로젝트 수 = 그 기술을 쓴 이력 줄 수 (입사 전 포함)."""
    _, rows = data(unlinked_pre_hire=True)
    n = sum(r["person"] == person and tech in r["tech_ids"] for r in rows)
    return ((not block.get("min_proficiency") or rank(n) >= RANKS[block["min_proficiency"]])
            and (not block.get("max_proficiency") or rank(n) <= RANKS[block["max_proficiency"]])
            and (block.get("min_project_count") is None or n >= block["min_project_count"])
            and (block.get("max_project_count") is None or n <= block["max_project_count"]))


def has_skill(block, person):
    people, _ = data()

    def ok(tech):
        return skill_ok(block, person, tech)

    held = people[person]["held"]
    if not block.get("tech"):
        return any(ok(t) for t in held)
    return list_ok(block["tech"], lambda g: any(ok(t) for t in held & g))


@cache
def coworkers():
    """같은 사내 프로젝트에서 기간이 하루라도 겹친 쌍 → 함께한 프로젝트 집합.
    적재기(WORKED_WITH)처럼 시작일, 종료일이 다 있는 줄만 본다. 종료일 없는 줄을 오늘까지로 치면 같이 한 수가 늘어난다."""
    _, rows = data()
    by_project = {}
    for r in rows:
        if not r["pre_hire"]:
            by_project.setdefault(r["project"], []).append(r)
    shared = {}
    for project, rs in by_project.items():
        for a in rs:
            for b in rs:
                if a["person"] != b["person"] and overlapping(a, b):
                    shared.setdefault((a["person"], b["person"]), set()).add(project)
    return shared


WORK_PLACES = ("project", "program", "client", "domain", "tech")  # build.py와 같다


def overlapping(a, b):
    """두 참여 줄이 하루라도 겹친다. 적재기(WORKED_WITH), build.py OVERLAP과 같게 두 날짜가 다 있고 순서가 맞는 줄만."""
    if not (a["start"] and a["end"] and b["start"] and b["end"]):
        return False
    return a["start"] <= a["end"] and b["start"] <= b["end"] and a["start"] <= b["end"] and b["start"] <= a["end"]


def shared_lines(block, person, other):
    """찾는 사람이 상대와 같이 한 프로젝트의 참여 줄 (#161, #162). 같이 일한 곳이 있으면 그 곳에 맞는 줄만.
    기술은 찾는 사람이 그 줄에서 쓴 것이고, 줄은 상대의 같은 프로젝트 줄과 기간이 겹쳐야 한다."""
    if person == other:  # 자기 자신과는 같이 일한 게 아니다 (적재기 WORKED_WITH도 다른 사람끼리만)
        return []
    _, rows = data()
    places = {k: block[k] for k in WORK_PLACES if block.get(k)}
    theirs = {}
    for r in rows:
        if r["person"] == other and not r["pre_hire"]:
            theirs.setdefault(r["project"], []).append(r)
    return [r for r in rows if r["person"] == person and not r["pre_hire"] and row_ok(places, r)
            and any(overlapping(r, o) for o in theirs.get(r["project"], []))]


def shared_in(block, person, other):
    """두 사람이 같이 한 프로젝트. 같이 일한 곳(#144)이 있으면 그 곳의 프로젝트만 (기술 포함, #162)."""
    if not any(block.get(k) for k in WORK_PLACES):
        return coworkers().get((person, other), set())
    return {r["project"] for r in shared_lines(block, person, other)}


def qualified(block, person, other):
    """상대가 함께 일함 블록 조건(같이 일한 곳, 최소 횟수)을 채운다 (build.py partner_conditions)."""
    return len(shared_in(block, person, other)) >= (block.get("min_shared_projects") or 1)


def worked_with(block, person):
    return any(qualified(block, person, o) for o in block["person"]["codes"])


def program_all_stages(block, person):
    _, rows = data()
    mine = {r["project"] for r in rows if r["person"] == person and not r["pre_hire"]}
    programs = {g["id"]: set(g["project_ids"]) for g in read("n_master/program.json")}
    # 프로젝트가 없는 사업(또는 모르는 사업)에는 아무도 맞지 않는다
    return any(programs.get(g) and programs[g] <= mine for g in block["program"]["codes"])


def pre_hire(block, person):
    _, rows = data()
    return any(r["person"] == person and r["pre_hire"] and row_ok(block, r) for r in rows)


def person_block(block, person):
    return person in block["person"]["codes"]


def hire_period(block, person):
    people, _ = data()
    day = people[person][block.get("basis") or "hire"]
    if day is None:
        return False
    period = block.get("period")
    if period and period["kind"] == "recent_years" and day < years_ago(period["value"]):
        return False
    if period and period["kind"] == "range":
        if period.get("from") and day < date.fromisoformat(period["from"]):
            return False
        if period.get("to") and day > date.fromisoformat(period["to"]):
            return False
    if block.get("min_years") is not None and day > years_ago(block["min_years"]):
        return False
    if block.get("max_years") is not None and day < years_ago(block["max_years"]):
        return False
    return True


def compare(block, person):
    """두 경험 비교 (#129). 한쪽 크기는 min_years(days), min_count(count)와 같은 기준. 이력이 없으면 0."""
    _, rows = data()
    mine = [r for r in rows if r["person"] == person]

    def size(side):
        got = [r for r in mine if row_ok(side, r)]
        return count_projects(got) if block["metric"] == "count" else merged_days(spans(got))

    return size(block["left"]) > size(block["right"])


BLOCKS = {
    "participation": participation,
    "has_skill": has_skill,
    "worked_with": worked_with,
    "program_all_stages": program_all_stages,
    "pre_hire": pre_hire,
    "person": person_block,
    "hire_period": hire_period,
    "compare": compare,
}


def matches(block, person, measured=None, started=False):
    if block is measured:  # 재는 질문의 기준 참여 블록 (#150)
        return participation(block, person, pre_hire_too=True, started=started) != bool(block.get("negate"))
    return BLOCKS[block["type"]](block, person) != bool(block.get("negate"))


# ---------------------------------------------------------------- 결과 형태

def anchor(query):
    for b in query["blocks"]:
        if not b.get("negate") and (b["type"] == "participation" or (b["type"] == "has_skill" and b.get("tech"))):
            return b
    return None


def all_codes(field):
    return set().union(*codes(field)) if "values" in field else set(field["codes"])


def shared_partners(query):
    """항목별 세기에서 같이 한 프로젝트로 셀 함께 일함 블록들 (build.py shared_partners).
    입사 전 이력 블록이 있으면 빈 목록 (사업별은 입사 전 이력에 사업이 없어 그대로)."""
    shape = query["answer_shape"]
    if anchor(query) is not None or shape["type"] != "group_count":
        return []
    if shape["by"] != "program" and any(b["type"] == "pre_hire" and not b.get("negate") for b in query["blocks"]):
        return []
    return [w for w in query["blocks"] if w["type"] == "worked_with" and not w.get("negate")]


def measured(query, person):
    """기준 블록에 맞는 그 사람의 이력 줄 (입사 전 포함)."""
    _, rows = data()
    mine = [r for r in rows if r["person"] == person]
    b = anchor(query)
    if b is None:
        return mine
    if b["type"] == "participation":
        return [r for r in mine if row_ok(b, r)]
    return [r for r in mine if r["tech_ids"] & all_codes(b["tech"])]


def measure(query, person, by):
    """(값, 가장 최근 종료일)."""
    if by == "shared_project_count":
        b = next(b for b in query["blocks"] if b["type"] == "worked_with" and not b.get("negate"))
        return max([len(shared_in(b, person, o)) for o in b["person"]["codes"]] + [0]), None
    mine = measured(query, person)
    known = spans(mine)
    latest = max((e for _, e in known), default=None)
    if by == "days":
        return merged_days(known), latest
    return count_projects(mine), latest


GROUP_MASTER = {"role": "role", "tech": "tech", "client": "client", "domain": "domain", "program": "program"}


def group_count(query, found):
    by = query["answer_shape"]["by"]
    names = {x["id"]: x["name"] for x in read(f"n_master/{GROUP_MASTER[by]}.json")}
    people, _ = data()
    b = anchor(query)
    groups = {}
    if b is not None and b["type"] == "has_skill" and by == "tech":
        for p in found:
            for t in people[p]["held"] & all_codes(b["tech"]):
                if skill_ok(b, p, t):
                    groups.setdefault(t, set()).add(p)
    else:
        # top_n, aggregate와 같은 이력 줄. 입사 전 이력도 센다 (입사 전 줄의 programs는 비어 있어 사업별에는 저절로 빠진다).
        # 기준 블록 없이 함께 일함 블록이 있으면 블록마다 조건을 채운 상대와 같이 한 프로젝트의 줄,
        # 그 블록의 같이 일한 곳 칸 값만 (#162, build.py shared_partners, shared_matches)
        if partners := shared_partners(query):
            counted = [([r for p in found for o in w["person"]["codes"] if qualified(w, p, o)
                         for r in shared_lines(w, p, o)], all_codes(w[by]) if w.get(by) else None) for w in partners]
        else:
            keep = all_codes(b[by]) if b is not None and b["type"] == "participation" and b.get(by) else None
            counted = [([r for p in found for r in measured(query, p)], keep)]
        for lines, keep in counted:
            for r in lines:
                keys = {"role": r["role_ids"], "tech": r["tech_ids"], "client": {r["client"]},
                        "domain": {r["domain"]}, "program": r["programs"]}[by]
                for k in keys:
                    if k is not None and (keep is None or k in keep):  # 입사 전 이력의 빈 도메인은 세지 않는다
                        groups.setdefault(k, set()).add(r["person"])
    out = [{"group_id": k, "group_name": names.get(k), "count": len(ps)} for k, ps in groups.items()]
    return sorted(out, key=lambda x: (-x["count"], x["group_id"]))


def answer(query, today=None):
    """today는 오늘로 볼 날짜 ('YYYY-MM-DD'). 없으면 실제 오늘. 끝나면 다시 실제 오늘로 돌린다."""
    global TODAY
    TODAY = date.fromisoformat(today) if today else None
    try:
        return answer_today(query)
    finally:
        TODAY = None


def grouped(blocks):
    """AND로 묶을 조각 목록. or_group 번호가 같은 블록은 한 조각(그 안은 OR), 나머지는 블록마다 한 조각."""
    pieces = {}
    for i, b in enumerate(blocks):
        key = ("or", b["or_group"]) if b.get("or_group") is not None else ("and", i)
        pieces.setdefault(key, []).append(b)
    return list(pieces.values())


def answer_today(query):
    people, _ = data()
    shape = query["answer_shape"]
    shared_rank = shape["type"] == "top_n" and shape.get("by") == "shared_project_count"  # 함께 일함 선을 잰다
    b = anchor(query) if shape["type"] in ("top_n", "group_count", "aggregate") and not shared_rank else None
    measured = b if b is not None and b["type"] == "participation" else None
    started = shape["type"] == "aggregate" or (shape["type"] == "top_n" and shape.get("by") == "days")  # 기간을 잰다
    found = sorted(p for p in people
                   if all(any(matches(b, p, measured, started) for b in group) for group in grouped(query["blocks"])))
    if shape["type"] == "count":
        return [{"count": len(found)}]
    if shape["type"] == "group_count":
        return group_count(query, found)
    if shape["type"] == "top_n":
        scored = [(p, *measure(query, p, shape.get("by") or "project_count")) for p in found]
        scored.sort(key=lambda x: (-x[1], -(x[2].toordinal() if x[2] else 0), x[0]))
        return [{"person_id": p, "person_name": people[p]["name"], "value": value} for p, value, _ in scored[:shape["n"]]]
    if shape["type"] == "aggregate":
        values = [measure(query, p, "days")[0] for p in found]
        total = {"avg": sum(values) / len(values) if values else None, "sum": sum(values) if values else None}
        return [{"value": total[shape["func"]], "people": len(values)}]
    return [{"person_id": p, "person_name": people[p]["name"]} for p in found]
