"""Text2Cypher 평가 케이스(tests/text2cypher_cases.json)의 정답을 그래프에서 뽑는다.

정답은 케이스 파일에 값으로 둔다. 이 스크립트는 데이터가 바뀌었을 때 그 값을 다시 뽑는 용도다.
그래프에서 이력 줄을 읽기 전용으로 가져온 뒤, 케이스마다 정한 해석(케이스의 interpretation)대로 계산한다.
코드는 케이스 input의 names, blocks에서 꺼내므로 질문을 바꾸면 input만 고치면 된다.

실행:
  .venv/bin/python scripts/text2cypher_expected.py            정답을 계산해 지금 값과 다른 케이스만 출력
  .venv/bin/python scripts/text2cypher_expected.py --write    케이스 파일의 expected, data_version, as_of를 고쳐 쓴다
  --today YYYY-MM-DD                                          종료일 없는 이력의 끝으로 쓸 날 (기본: 오늘)

접속: NEO4J_URI, NEO4J_USER, NEO4J_PASSWORD (.env 또는 환경 변수)
"""
import argparse
import json
import statistics
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cypher_conversion.build import DAYS_PER_YEAR  # noqa: E402
from cypher_conversion.run import run_cypher  # noqa: E402

CASES = ROOT / "tests" / "text2cypher_cases.json"


# ---------------------------------------------------------------- 그래프 읽기

def native(d):
    """Neo4j 날짜 또는 'YYYYMMDD' / 'YYYY-MM-DD' 문자열 → date. 적재본마다 입사일 타입이 달라서 둘 다 읽는다."""
    if d is None or d == "":
        return None
    if isinstance(d, str):
        return date.fromisoformat(d if "-" in d else f"{d[:4]}-{d[4:6]}-{d[6:8]}")
    return d.to_native()


def load_graph():
    """사람마다 이력 줄 목록과 그래프 메타. 사내 줄은 프로젝트의 고객사, 사업까지 붙인다."""
    rows = run_cypher("""
        MATCH (p:Person)-[r:PARTICIPATED_IN]->(x:Project)
        OPTIONAL MATCH (x)-[:FOR_CLIENT]->(c:Client)
        OPTIONAL MATCH (x)-[:IN_PROGRAM]->(g:Program)
        OPTIONAL MATCH (x)-[:IN_DOMAIN]->(d:Domain)
        RETURN p.id AS person, false AS pre_hire, x.id AS project, c.id AS client, d.id AS domain,
               collect(DISTINCT g.id) AS programs, r.role_ids AS roles, r.tech_ids AS techs,
               r.start AS start, r.end AS end
        UNION ALL
        MATCH (p:Person)-[r:PRE_HIRE_SERVED]->(c:Client)
        RETURN p.id AS person, true AS pre_hire, null AS project, c.id AS client, r.domain_id AS domain,
               [] AS programs, r.role_ids AS roles, r.tech_ids AS techs, r.start AS start, r.end AS end
    """, {})
    persons = run_cypher("MATCH (p:Person) RETURN p.id AS id, p.start_year AS career ORDER BY id", {})
    people = [p["id"] for p in persons]
    in_program = run_cypher("MATCH (x:Project)-[:IN_PROGRAM]->(g:Program) RETURN g.id AS program, x.id AS project", {})
    projects = run_cypher("MATCH (x:Project) RETURN x.id AS id, x.start AS start", {})
    pairs = run_cypher("""
        MATCH (a:Person)-[w:WORKED_WITH]-(b:Person) RETURN a.id AS a, b.id AS b, w.project_ids AS projects
    """, {})
    meta = run_cypher("MATCH (m:Meta) RETURN m.data_version AS data, m.master_version AS master, "
                      "m.dictionary_version AS dictionary", {})
    by_person = defaultdict(list)
    for r in rows:
        r.update(start=native(r["start"]), end=native(r["end"]),
                 roles=set(r["roles"] or []), techs=set(r["techs"] or []), programs=set(r["programs"]))
        by_person[r["person"]].append(r)
    worked = defaultdict(dict)
    for p in pairs:
        worked[p["a"]][p["b"]] = set(p["projects"] or [])
    program_projects = defaultdict(set)
    for r in in_program:
        program_projects[r["program"]].add(r["project"])
    return {"people": people, "rows": by_person, "worked": worked, "program_projects": program_projects,
            "career": {p["id"]: native(p["career"]) for p in persons},
            "project_start": {p["id"]: native(p["start"]) for p in projects},
            "meta": meta[0] if meta else {}}


# ---------------------------------------------------------------- 공통 계산 (#6 규칙과 같게)

def span(r, today):
    """[시작, 끝]. 시작일 없으면 None, 종료일 없으면 오늘까지."""
    if r["start"] is None:
        return None
    return r["start"], r["end"] or today


def merged_days(rows, today):
    """겹친 기간은 한 번만 센 날수 (시작일, 종료일 포함).
    기간 합은 블록 변환(build.py SPAN, STARTED), Text2Cypher 프롬프트와 같게 오늘까지 지난 기간만 센다 (#157).
    아직 시작 안 한 이력은 빼고, 종료일이 오늘 뒤면 오늘까지. 한 건씩 재는 row_days는 그대로다."""
    known = [s for r in rows if (s := span(r, today))]
    spans = sorted((start, min(end, today)) for start, end in known if start <= today)
    total, cur = 0, None
    for s, e in spans:
        if cur and s <= cur[1]:
            cur = (cur[0], max(cur[1], e))
        else:
            if cur:
                total += (cur[1] - cur[0]).days + 1
            cur = (s, e)
    if cur:
        total += (cur[1] - cur[0]).days + 1
    return total


def row_days(r, today):
    s = span(r, today)
    return (s[1] - s[0]).days + 1 if s else None


def project_count(rows):
    """서로 다른 사내 프로젝트 수 + 입사 전 줄 수 (#6 min_count 기준)."""
    return len({r["project"] for r in rows if not r["pre_hire"]}) + sum(r["pre_hire"] for r in rows)


def codes_of(case, kind):
    """names에서 종류(Person, Project, Client, Program)별 코드 목록을 질문에 나온 순서대로."""
    return [n["codes"] for n in case["input"].get("names", []) if n["field"] == kind.lower()]


ROW_FIELD = {"tech": lambda r: r["techs"], "role": lambda r: r["roles"],
             "domain": lambda r: {r["domain"]}, "client": lambda r: {r["client"]}}


def block_rule(case, i, kind):
    """블록 칸 하나를 이력 줄 조건으로. 블록 변환(#6)과 같이 any는 코드를 합쳐 하나라도, all은 값마다 확인한다."""
    field = case["input"]["blocks"][i][kind]
    values = field.get("values", [field])
    row_codes = ROW_FIELD[kind]
    if field.get("match") == "all":
        return lambda r: all(row_codes(r) & set(v["codes"]) for v in values)
    codes = {c for v in values for c in v["codes"]}
    return lambda r: bool(row_codes(r) & codes)


def argmax(scores):
    """값이 가장 큰 키 모두 (동점 모두 답)."""
    if not scores:
        return []
    top = max(scores.values())
    return [k for k, v in scores.items() if v == top]


# ---------------------------------------------------------------- 케이스별 정답

def t01(g, case, today):
    (x,) = codes_of(case, "Person")
    hop1 = {m for p in x for m in g["worked"][p]}
    return {o for m in hop1 for o in g["worked"][m]} - set(x)


def t02(g, case, today):
    (project,) = codes_of(case, "Project")
    tech = block_rule(case, 0, "tech")
    members = {p for p, rows in g["rows"].items() if any(r["project"] in project for r in rows)}
    out = set()
    for o in g["people"]:
        if not any(tech(r) for r in g["rows"][o]):
            continue
        if any(m != o and shared - set(project) for m, shared in g["worked"][o].items() if m in members):
            out.add(o)
    return out


def t03(g, case, today):
    (client,) = codes_of(case, "Client")
    did = {p for p, rows in g["rows"].items() if any(not r["pre_hire"] and r["client"] in client for r in rows)}
    return {o for o in g["people"] if o not in did and any(m in did for m in g["worked"][o])}


def t04(g, case, today):
    (x,) = codes_of(case, "Person")
    clients = {r["client"] for p in x for r in g["rows"][p] if not r["pre_hire"]}
    return {o for o, rows in g["rows"].items()
            if o not in x and any(not r["pre_hire"] and r["client"] in clients for r in rows)}


def t05(g, case, today):
    first, second = codes_of(case, "Program")
    out = set()
    for p, rows in g["rows"].items():
        inside = [r for r in rows if not r["pre_hire"] and r["start"]]
        for a in inside:
            if not (a["programs"] & set(first)) or a["end"] is None:
                continue
            later = [r for r in inside if r["start"] > a["end"]]
            if not later:
                continue
            nearest = min(r["start"] for r in later)
            if any(r["start"] == nearest and r["programs"] & set(second) for r in later):
                out.add(p)
    return out


def sequence(g, has_first, has_second):
    """앞 조건 줄의 시작일보다 뒤 조건 줄의 시작일이 늦은 적이 있는 사람. 입사 전 포함, 시작일 없는 줄은 뺀다."""
    out = set()
    for p, rows in g["rows"].items():
        dated = [r for r in rows if r["start"]]
        if any(has_first(a) and has_second(b) and a["start"] < b["start"] for a in dated for b in dated):
            out.add(p)
    return out


def t06(g, case, today):
    first, second = block_rule(case, 0, "role"), block_rule(case, 1, "role")
    return sequence(g, lambda r: first(r), lambda r: second(r))


def t07(g, case, today):
    first, second = block_rule(case, 0, "tech"), block_rule(case, 1, "tech")
    return sequence(g, lambda r: first(r), lambda r: second(r))


def t08(g, case, today):
    more, less = block_rule(case, 0, "role"), block_rule(case, 1, "role")
    out = set()
    for p, rows in g["rows"].items():
        a = project_count([r for r in rows if more(r)])
        b = project_count([r for r in rows if less(r)])
        if a > b:
            out.add(p)
    return out


def t09(g, case, today):
    more, less = block_rule(case, 0, "tech"), block_rule(case, 1, "tech")
    out = set()
    for p, rows in g["rows"].items():
        a = project_count([r for r in rows if more(r)])
        b = project_count([r for r in rows if less(r)])
        if a > b:
            out.add(p)
    return out


def t10(g, case, today):
    longer, shorter = block_rule(case, 0, "role"), block_rule(case, 1, "role")
    out = set()
    for p, rows in g["rows"].items():
        a = merged_days([r for r in rows if longer(r)], today)
        b = merged_days([r for r in rows if shorter(r)], today)
        if a > b:
            out.add(p)
    return out


def t11(g, case, today):
    days = defaultdict(list)
    for rows in g["rows"].values():
        for r in rows:
            if (d := row_days(r, today)) is not None:
                days[r["client"]].append(d)
    return set(argmax({c: statistics.median(v) for c, v in days.items()}))


def t12(g, case, today):
    out = set()
    for p, rows in g["rows"].items():
        days = [d for r in rows if not r["pre_hire"] and (d := row_days(r, today)) is not None]
        if days and sum(days) / len(days) > DAYS_PER_YEAR:
            out.add(p)
    return out


def t13(g, case, today):
    return {p for p, rows in g["rows"].items() if len({r["client"] for r in rows if r["client"]}) >= 5}


def t14(g, case, today):
    return set(argmax({x: s for x, s in g["project_start"].items() if s}))


def t15(g, case, today):
    members = defaultdict(set)
    for p, rows in g["rows"].items():
        for r in rows:
            if not r["pre_hire"]:
                members[r["project"]].add(p)
    return set(argmax({x: len(v) for x, v in members.items()}))


def t16(g, case, today):
    tech = block_rule(case, 0, "tech")
    projects = defaultdict(set)
    for rows in g["rows"].values():
        for r in rows:
            if not r["pre_hire"] and tech(r):
                projects[r["client"]].add(r["project"])
    return set(argmax({c: len(v) for c, v in projects.items()}))


def in_house(rows):
    return [r for r in rows if not r["pre_hire"]]


def t17(g, case, today):
    (x,) = codes_of(case, "Person")
    mine = {r["project"] for p in x for r in in_house(g["rows"][p])}
    siblings = {y for prog, ps in g["program_projects"].items() if ps & mine for y in ps} - mine
    return {o for o, rows in g["rows"].items() if o not in x and any(r["project"] in siblings for r in in_house(rows))}


def t18(g, case, today):
    (x,) = codes_of(case, "Person")
    clients = {r["client"] for p in x for r in in_house(g["rows"][p])}
    known = {m for p in x for m in g["worked"][p]}
    return {o for o, rows in g["rows"].items()
            if o not in x and o not in known and any(r["client"] in clients for r in in_house(rows))}


def t19(g, case, today):
    first, second = codes_of(case, "Client")
    out = set()
    for p, rows in g["rows"].items():
        rows = in_house(rows)
        if any(a["client"] in first and a["end"] and b["client"] in second and b["start"] and b["start"] > a["end"]
               for a in rows for b in rows):
            out.add(p)
    return out


def t20(g, case, today):
    (program,) = codes_of(case, "Program")
    out = set()
    for p, rows in g["rows"].items():
        dated = [r for r in in_house(rows) if r["start"]]
        if dated:
            first = min(r["start"] for r in dated)
            if any(r["start"] == first and r["programs"] & set(program) for r in dated):
                out.add(p)
    return out


def t21(g, case, today):
    role = block_rule(case, 0, "role")
    out = set()
    for p, rows in g["rows"].items():
        dated = [r for r in in_house(rows) if r["start"]]
        if dated:
            last = max(r["start"] for r in dated)
            if any(r["start"] == last and role(r) for r in dated):
                out.add(p)
    return out


def t22(g, case, today):
    (x,) = codes_of(case, "Person")
    tech = block_rule(case, 0, "tech")
    days = {p: merged_days([r for r in rows if tech(r)], today) for p, rows in g["rows"].items()}
    base = max(days.get(p, 0) for p in x)
    return {p for p, d in days.items() if p not in x and d > base}


def t23(g, case, today):
    longer, shorter = block_rule(case, 0, "domain"), block_rule(case, 1, "domain")
    out = set()
    for p, rows in g["rows"].items():
        a = merged_days([r for r in rows if longer(r)], today)
        b = merged_days([r for r in rows if shorter(r)], today)
        if a > b:
            out.add(p)
    return out


def t24(g, case, today):
    people = [c for codes in codes_of(case, "Person") for c in codes]
    tech = block_rule(case, 0, "tech")
    return set(argmax({p: project_count([r for r in g["rows"][p] if tech(r)]) for p in people}))


def t25(g, case, today):
    return {p for p, rows in g["rows"].items() if len({r["domain"] for r in rows if r["domain"]}) >= 3}


def t26(g, case, today):
    return {p for p, rows in g["rows"].items() if len({t for r in rows for t in r["techs"]}) >= 25}


def t27(g, case, today):
    members, client = defaultdict(set), {}
    for p, rows in g["rows"].items():
        for r in in_house(rows):
            members[r["project"]].add(p)
            client[r["project"]] = r["client"]
    sizes = defaultdict(list)
    for x, ps in members.items():
        sizes[client[x]].append(len(ps))
    return set(argmax({c: statistics.mean(v) for c, v in sizes.items()}))


def t28(g, case, today):
    (x,) = codes_of(case, "Person")
    counts = defaultdict(int)
    for p in x:
        for r in g["rows"][p]:
            for t in r["techs"]:
                counts[t] += 1
    return set(argmax(counts))


def t29(g, case, today):
    (client,) = codes_of(case, "Client")
    counts = defaultdict(int)
    for rows in g["rows"].values():
        for r in in_house(rows):
            if r["client"] in client:
                for t in r["techs"]:
                    counts[t] += 1
    return set(argmax(counts))


def t30(g, case, today):
    (project,) = codes_of(case, "Project")
    out = set()
    for p, rows in g["rows"].items():
        rows = in_house(rows)
        for a in rows:
            if a["project"] not in project or a["end"] is None:
                continue
            later = [r for r in rows if r["start"] and r["start"] > a["end"]]
            if later:
                nearest = min(r["start"] for r in later)
                out |= {r["project"] for r in later if r["start"] == nearest}
    return out


ANSWERS = {f"T{i:02d}": fn for i, fn in enumerate(
    [t01, t02, t03, t04, t05, t06, t07, t08, t09, t10, t11, t12, t13, t14, t15, t16,
     t17, t18, t19, t20, t21, t22, t23, t24, t25, t26, t27, t28, t29, t30], start=1)}


# ---------------------------------------------------------------- 실행

def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write", action="store_true", help="케이스 파일에 정답을 쓴다")
    parser.add_argument("--today", type=date.fromisoformat, default=date.today(),
                        help="종료일 없는 이력의 끝 (기본: 오늘)")
    args = parser.parse_args()

    cases = json.loads(CASES.read_text(encoding="utf-8"))
    g = load_graph()
    changed = []
    for case in cases["cases"]:
        ids = sorted(ANSWERS[case["id"]](g, case, args.today))
        expected = {"ids": ids}
        print(f"{case['id']} {case['reason']:<7} {len(ids):>3}개  {case['question']}")
        if not ids:
            print("    정답 0개: 질문을 바꿔야 한다")
        if case.get("expected") != expected:
            changed.append(case["id"])
            case["expected"] = expected

    meta = g["meta"]
    version = (f"graph data {meta.get('data')}, master {meta.get('master')}, "
               f"dictionary {meta.get('dictionary')}")
    print(f"\n바뀐 케이스: {', '.join(changed) or '없음'}")
    if args.write:
        write(cases, version, args.today.isoformat())
        print(f"{CASES.relative_to(ROOT)}에 썼다")


def write(cases, version, as_of):
    """손으로 맞춘 줄 모양은 두고 data_version, as_of, expected 줄만 바꾼다."""
    expected = {c["id"]: c["expected"] for c in cases["cases"]}
    out, current = [], None
    for line in CASES.read_text(encoding="utf-8").split("\n"):
        indent = line[:len(line) - len(line.lstrip())]
        key = line.strip().split(":", 1)[0].strip('"')
        if line.strip().startswith('"id": "T'):
            current = line.split('"')[3]
        if key == "data_version" and indent == "  ":
            line = f'  "data_version": {json.dumps(version, ensure_ascii=False)},'
        elif key == "as_of" and indent == "  ":
            line = f'  "as_of": "{as_of}",'
        elif key == "expected" and current:
            line = f'{indent}"expected": {json.dumps(expected[current], ensure_ascii=False)}'
        out.append(line)
    text = "\n".join(out)
    json.loads(text)  # 줄을 바꾼 뒤에도 JSON이 맞는지 확인
    CASES.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
