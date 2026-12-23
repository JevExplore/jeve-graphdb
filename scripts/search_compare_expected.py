"""검색 방식 비교 질문셋(tests/search_compare_cases.json)의 정답을 n_data에서 뽑는다 (#171).

정답은 그래프가 아니라 정규화 정답(n_nor, n_master)과 원천(n_raw)에서 계산한다. 그래프는 우리 정규화 결과라
그걸로 정답을 만들면 정규화 오류가 정답에 섞여 우리 쪽만 유리해진다.
  L1~L5  케이스마다 조건 블록(코드)을 두고 tests/reference.py로 계산
  L6     text2cypher_cases에서 옮긴 케이스. scripts/text2cypher_expected.py의 케이스 규칙을 n_nor 이력에 돌린다
  L7     그래프에 싣지 않는 원천 칸(자격증, 포상, 활동, 직무, 팀, 업무 내용)을 n_raw에서 바로 본다
원천 d_raw(12/03)는 n_raw에 오타만 더한 판이라 행 ID와 정답이 같다.

실행:
  .venv/bin/python scripts/search_compare_expected.py           정답을 계산해 지금 값과 다른 케이스만 출력
  .venv/bin/python scripts/search_compare_expected.py --write   케이스 파일의 expected, data_version, as_of를 고쳐 쓴다
데이터: DATA_DIR (n_data 폴더, .env 또는 환경 변수)
"""
import argparse
import json
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "scripts"))

import reference as R  # noqa: E402
import text2cypher_expected as T2C  # noqa: E402

from query_normalization.data import data_dir, read  # noqa: E402

CASES = ROOT / "tests" / "search_compare_cases.json"
T2C_CASES = ROOT / "tests" / "text2cypher_cases.json"
AS_OF = "2026-12-01"  # 그래프 Meta.base_date, n_data search_eval과 같은 기준일
DATA_VERSION = "n_data 2026-11-25 (n_nor, n_master, n_raw). 원천 d_raw(2026-12-03)는 n_raw에 오타만 더한 판"


# ---------------------------------------------------------------- L1~L5 조건 블록

def L(*codes, match="any"):
    return {"match": match, "values": [{"codes": [c]} for c in codes]}


def P(**kw):
    return {"type": "participation", "negate": False, **kw}


def H(tech, **kw):
    return {"type": "has_skill", "negate": False, "tech": tech, **kw}


def W(person, **kw):
    return {"type": "worked_with", "negate": False, "person": {"codes": [person]}, **kw}


def PRE(**kw):
    return {"type": "pre_hire", "negate": False, **kw}


def FIND(*blocks):
    return {"blocks": list(blocks), "answer_shape": {"type": "find"}}


QUERIES = {
    "S01": FIND(P(client=L("C0004"))),
    "S02": FIND(P(client=L("C0031"))),
    "S03": FIND(P(project={"codes": ["P0887"]})),
    "S04": FIND(P(project={"codes": ["P0082"]})),
    "S05": FIND(P(program={"codes": ["B0040"]})),
    "S06": FIND(P(program={"codes": ["B0003"]})),
    "S07": FIND(H(L("S0072"))),
    "S08": FIND(H(L("S0058"))),
    "S09": FIND(P(role=L("R0015"))),
    "S10": FIND(P(role=L("R0007"))),
    "S11": FIND(P(domain=L("D0006"))),
    "S12": FIND(P(domain=L("D0008"))),
    "S13": FIND({"type": "hire_period", "negate": False, "period": {"kind": "range", "from": "2020-01-01"}}),
    "S14": FIND({"type": "hire_period", "negate": False, "max_years": 3}),
    "S15": FIND(PRE(client=L("C0014"))),
    "S16": FIND(PRE(domain=L("D0007", "D0008"))),
    "S17": FIND(P(client=L("C0001"), tech=L("S0050"))),
    "S18": FIND(P(client=L("C0004"), role=L("R0003"))),
    "S19": FIND(P(tech=L("S0042", "S0048", match="all"))),
    "S20": FIND(H(L("S0113", "S0074", match="all"))),
    "S21": FIND(P(client=L("C0044", "C0043"))),
    "S22": FIND(H(L("S0046", "S0040"))),
    "S23": FIND(P(client=L("C0022"), period={"kind": "range", "from": "2022-01-01"})),
    "S24": FIND(P(domain=L("D0006"), period={"kind": "recent_years", "value": 2})),
    "S25": FIND(P(client=L("C0007"), period={"kind": "current"})),
    "S26": FIND(P(role=L("R0001"), period={"kind": "current"})),
    "S27": FIND(P(client=L("C0001")), P(client=L("C0042"))),
    "S28": FIND(P(client=L("C0043")), H(L("S0067"))),
    "S29": FIND(P(role=L("R0015")), {**P(domain=L("D0007")), "negate": True}),
    "S30": FIND(H(L("S0074")), {**P(client=L("C0001")), "negate": True}),
    "S31": FIND(P(role=L("R0001"), or_group=0), PRE(client=L("C0018"), or_group=0)),
    "S32": FIND(P(client=L("C0004"), or_group=0), H(L("S0122"), or_group=0)),
    "S33": FIND(W("V0159")),
    "S34": FIND(W("V0123", min_shared_projects=2)),
    "S35": FIND(W("V0123", client=L("C0001"))),
    "S36": FIND(W("V0159", program={"codes": ["B0031"]})),
    "S37": FIND({"type": "program_all_stages", "negate": False, "program": {"codes": ["B0012"]}}),
    "S38": FIND({"type": "program_all_stages", "negate": False, "program": {"codes": ["B0040"]}}),
    "S39": FIND({"type": "compare", "negate": False, "metric": "days",
                 "left": {"tech": L("S0037")}, "right": {"tech": L("S0036")}}),
    "S40": FIND({"type": "compare", "negate": False, "metric": "days",
                 "left": {"tech": L("S0068")}, "right": {"tech": L("S0067")}}),
    "S41": {"blocks": [P(client=L("C0007"), role=L("R0001"))], "answer_shape": {"type": "count"}},
    "S42": {"blocks": [H(L("S0122"))], "answer_shape": {"type": "count"}},
    "S43": {"blocks": [H(L("S0074"))], "answer_shape": {"type": "top_n", "n": 3, "by": "project_count"}},
    "S44": {"blocks": [P(domain=L("D0001"), tech=L("S0036"))], "answer_shape": {"type": "top_n", "n": 5, "by": "days"}},
    "S45": FIND(P(client=L("C0002"))),
    "S46": FIND(P(client=L("C0007"), role=L("R0015"))),
    "S47": FIND(H(L("S0116"))),
    "S48": FIND(P(client=L("C0003"))),
    "S49": FIND(H(L("S0061"))),
    "S50": FIND(P(client=L("C0042"))),
    "S51": FIND(P(project={"codes": ["P0521"]})),
    "S52": FIND(P(project={"codes": ["P0478", "P0730"]}, role=L("R0001"))),
}


# ---------------------------------------------------------------- n_nor 이력 (근거 행 ID 포함)

def nor_rows():
    """사람 → [(reference 이력 줄, 원천 행 ID 목록)]. reference.data()와 같은 순서, 같은 줄."""
    _, rows = R.data()
    by_person = defaultdict(list)
    for r in rows:
        by_person[r["person"]].append(r)
    out = {}
    for path in sorted((data_dir() / "n_nor").glob("*.json")):
        person = read(f"n_nor/{path.name}")
        kept = [r for r in person["project"] if not (r["pre_hire"] and not str(r["client_id"] or "").strip())]
        out[person["person_id"]] = list(zip(by_person[person["person_id"]], [r["source_row_ids"] for r in kept]))
    return out


def evidence(query, person, rows):
    """정답 사람이 조건에 맞은 원천 행 ID. 사람 속성으로 맞은 조건은 칸 이름 (held_tech, ax_start_year)."""
    got = []
    programs = {g["id"]: set(g["project_ids"]) for g in read("n_master/program.json")}
    for b in query["blocks"]:
        if b.get("negate"):
            continue
        kind = b["type"]
        if kind in ("participation", "pre_hire"):
            got += [i for r, ids in rows if r["pre_hire"] == (kind == "pre_hire") and R.row_ok(b, r) for i in ids]
        elif kind == "has_skill":
            got.append("held_tech")
        elif kind == "hire_period":
            got.append("ax_start_year")
        elif kind == "worked_with":
            shared = set().union(*[R.shared_in(b, person, o) for o in b["person"]["codes"]])
            got += [i for r, ids in rows if not r["pre_hire"] and r["project"] in shared for i in ids]
        elif kind == "program_all_stages":
            projects = set().union(*[programs.get(g, set()) for g in b["program"]["codes"]])
            got += [i for r, ids in rows if not r["pre_hire"] and r["project"] in projects for i in ids]
        elif kind == "compare":
            got += [i for r, ids in rows if R.row_ok(b["left"], r) for i in ids]
    return list(dict.fromkeys(got))


def block_answer(case, query, rows_by_person):
    shape = query["answer_shape"]
    found = R.answer({**query, "answer_shape": {"type": "find"}}, today=AS_OF)
    ids = [x["person_id"] for x in found]
    extra = {}
    if shape["type"] == "count":
        extra["count"] = R.answer(query, today=AS_OF)[0]["count"]
    if shape["type"] == "top_n":
        ids = [x["person_id"] for x in R.answer(query, today=AS_OF)]
        extra["n"] = shape["n"]
    R.TODAY = date.fromisoformat(AS_OF)
    try:
        ev = {p: evidence(query, p, rows_by_person[p]) for p in ids}
    finally:
        R.TODAY = None
    return ids, ev, extra


# ---------------------------------------------------------------- L6: text2cypher 케이스 규칙을 n_nor에

def nor_graph():
    """text2cypher_expected.load_graph()와 같은 모양을 n_nor로. 함께 일함은 reference.coworkers()."""
    people, rows = R.data()
    by_person = defaultdict(list)
    for r in rows:
        by_person[r["person"]].append({**r, "roles": r["role_ids"], "techs": r["tech_ids"]})
    worked = defaultdict(dict)
    for (a, b), projects in R.coworkers().items():
        worked[a][b] = set(projects)
    program_projects = {g["id"]: set(g["project_ids"]) for g in read("n_master/program.json")}
    return {"people": sorted(people), "rows": {p: by_person.get(p, []) for p in people},
            "worked": worked, "program_projects": program_projects}


def fallback_answer(case, t2c_cases):
    src = t2c_cases[case["source"]]
    R.TODAY = date.fromisoformat(AS_OF)
    try:
        g = nor_graph()
        ids = sorted(getattr(T2C, src["id"].lower())(g, src, date.fromisoformat(AS_OF)))
    finally:
        R.TODAY = None
    return ids, {}, {}


# ---------------------------------------------------------------- L7: 원천 칸

def raw_people():
    return {read(f"n_raw/{p.name}")["person_id"]: read(f"n_raw/{p.name}") for p in sorted((data_dir() / "n_raw").glob("*.json"))}


def certs(p):
    return {c["cert_name"] for c in p.get("certifications") or []}


def team_now(p):
    return {c["team_name"] for c in p.get("career_history") or [] if c.get("end_date") == "현재"}


def activity(p, *kinds):
    text = p.get("expert_activities") or ""
    return any(f"_({a}, {b}," in text for a, b in kinds)


def achievement_rows(p, word):
    return [r["row_id"] for r in p.get("project") or [] if word in (r.get("achievement") or "")]


def skt_rows(person, rows_by_person):
    return [i for r, ids in rows_by_person.get(person, []) if not r["pre_hire"] and r["client"] == "C0001" for i in ids]


# 케이스 → (원천 프로필, 사람 ID, 이력) → 근거 목록. 빈 목록이면 답이 아니다
RAW_RULES = {
    "S61": lambda p, pid, rows: ["certifications"] if "정보처리기사" in certs(p) else [],
    "S62": lambda p, pid, rows: (["certifications"] + skt_rows(pid, rows)) if "정보처리기사" in certs(p) and skt_rows(pid, rows) else [],
    "S63": lambda p, pid, rows: ["awards"] if "올해의 PL" in (p.get("awards") or "") else [],
    "S64": lambda p, pid, rows: ["awards"] if "고객 감사패" in (p.get("awards") or "") else [],
    "S65": lambda p, pid, rows: ["expert_activities"] if activity(p, ("사내", "강의")) else [],
    "S66": lambda p, pid, rows: ["expert_activities"] if activity(p, ("대외", "발표"), ("대외", "기고")) else [],
    "S67": lambda p, pid, rows: ["job_profile"] if any(j.get("job") == "AI" for j in p.get("job_profile") or []) else [],
    "S68": lambda p, pid, rows: ["job_profile"] if any(j.get("job_grade") == "Expert" for j in p.get("job_profile") or []) else [],
    "S69": lambda p, pid, rows: ["career_history"] if "반도체MES팀" in team_now(p) else [],
    "S70": lambda p, pid, rows: ["career_history"] if "금융사업팀" in team_now(p) else [],
    "S71": lambda p, pid, rows: achievement_rows(p, "보안"),
    "S72": lambda p, pid, rows: achievement_rows(p, "데이터 분석"),
}


def raw_answer(case, raw, rows_by_person):
    rule = RAW_RULES[case["id"]]
    ev = {pid: got for pid, p in sorted(raw.items()) if (got := rule(p, pid, rows_by_person))}
    return sorted(ev), ev, {}


# ---------------------------------------------------------------- 실행

def expected_all(cases):
    t2c = {c["id"]: c for c in json.loads(T2C_CASES.read_text(encoding="utf-8"))["cases"]}
    names = {pid: p["name"] for pid, p in R.data()[0].items()}
    rows_by_person = nor_rows()
    raw = raw_people()
    out = {}
    for case in cases:
        if case["level"] == "L7":
            ids, ev, extra = raw_answer(case, raw, rows_by_person)
        elif case["level"] == "L6":
            ids, ev, extra = fallback_answer(case, t2c)
        else:
            ids, ev, extra = block_answer(case, QUERIES[case["id"]], rows_by_person)
        out[case["id"]] = {**extra, "ids": ids, "names": [names[i] for i in ids], "evidence": ev}
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    doc = json.loads(CASES.read_text(encoding="utf-8"))
    got = expected_all(doc["cases"])
    changed = 0
    for case in doc["cases"]:
        new = got[case["id"]]
        if case["expected"] != new:
            changed += 1
            print(f"{case['id']} {case['question']}: {len(case['expected'].get('ids', []))} → {len(new['ids'])}명")
        case["expected"] = new
    print(f"바뀐 케이스 {changed}개 / {len(doc['cases'])}")
    if args.write:
        doc["data_version"], doc["as_of"] = DATA_VERSION, AS_OF
        CASES.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
