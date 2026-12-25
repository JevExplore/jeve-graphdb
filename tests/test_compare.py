"""고른 사람 비교 (#226)."""
import random

import pytest
from pydantic import ValidationError

from agent import compare, history, server
from agent.graph import NotFound
from tests.test_agent import call
from tests.test_order import JAVA, KAFKA, KT, PL, PM, PROJECTS, SKT, before, person, worked

TODAY = "2026-12-01"
NAMES = [{"label": label, "id": code, "name": code} for label, codes in (
    ("Role", (PM, PL)), ("Skill", (JAVA, KAFKA, "S3")), ("Client", (SKT, KT)), ("Domain", ("D1", "D2"))) for code in codes]


def hold(monkeypatch, *lines, pre=(), names=NAMES):
    people = [person(code, name) for code, name in zip(("V1", "V2", "V3", "V4", "V5"), "가나다라마")]
    monkeypatch.setattr(history, "_held", ("판", history.history(people, PROJECTS, list(lines), list(pre), names)))


def compared(*people, skills=()):
    """skills는 (사람, 기술, 숙련도)."""
    def run(cypher, params):
        if cypher == compare.SKILLS:
            return [{"person": p, "code": c, "level": level} for p, c, level in skills if p in params["people"]]
        return [{"id": i, "name": f"{i} 구축"} for i in params["ids"]]
    return compare.compare(list(people), TODAY, run=run)


def table(got, kind):
    found = next(k for k in got["kinds"] if k["kind"] == kind)
    return {r["name"]: r["cells"] for r in found["rows"]}


def test_same_row_for_everyone(monkeypatch):
    hold(monkeypatch, worked("V1", "P1", "2024-01-01", "2024-12-31", [PM], [JAVA]), worked("V2", "P2", "2025-01-01", "2025-06-30", [PL], [JAVA, KAFKA]))
    got = compared("V2", "V1", skills=[("V1", JAVA, "상")])
    assert [(p["name"], p["projects"], p["busy"]) for p in got["people"]] == [("나", 1, None), ("가", 1, None)]
    assert table(got, "tech") == {
        JAVA: [{"months": 6, "ongoing": False, "last": "2025-06", "level": None}, {"months": 12, "ongoing": False, "last": "2024-12", "level": "상"}],
        KAFKA: [{"months": 6, "ongoing": False, "last": "2025-06", "level": None}, None]}
    assert list(table(got, "role")) == [PM, PL] and table(got, "role")[PM][0] is None
    assert got["together"] == []


def test_overlapping_lines_count_once(monkeypatch):
    """한 일을 나눠 적거나 두 프로젝트를 같이 해도 같은 달은 한 번만 센다."""
    hold(monkeypatch, worked("V1", "P1", "2024-01-01", "2024-12-31", tech=[JAVA]), worked("V1", "P2", "2024-07-01", "2025-06-30", tech=[JAVA]),
         worked("V2", "P1", "2020-01-01", "2020-01-05", tech=[JAVA]))
    assert [c["months"] for c in table(compared("V1", "V2"), "tech")[JAVA]] == [18, 1]


def test_ongoing_and_undated(monkeypatch):
    """지금 하는 일은 오늘까지 세고, 날짜를 모르는 이력이 섞이면 마지막 달을 말하지 않는다. 아직 시작 안 한 일은 안 센다."""
    hold(monkeypatch, worked("V1", "P1", "2026-09-01", "2027-03-31", tech=[JAVA]), worked("V2", "P1", None, None, tech=[JAVA], months=7),
         worked("V3", "P2", "2027-01-01", "2027-12-31", tech=[KAFKA]))
    got = compared("V1", "V2", "V3")
    assert table(got, "tech") == {JAVA: [{"months": 3, "ongoing": True, "last": None, "level": None},
                                         {"months": 7, "ongoing": False, "last": None, "level": None}, None]}
    assert [(p["busy"], p["projects"]) for p in got["people"]] == [("2027-03까지 투입 예정", 1), (None, 1), (None, 0)]


def test_declared_skill_without_history(monkeypatch):
    """이력 없이 보유로만 등록한 기술도 빈칸으로 보이지 않게 한다."""
    hold(monkeypatch, worked("V1", "P1", "2024-01-01", "2024-12-31", tech=[JAVA]))
    got = compared("V1", "V2", skills=[("V2", JAVA, "중"), ("V2", "S3", None), ("V2", "이름 없음", "상")])
    assert table(got, "tech") == {JAVA: [{"months": 12, "ongoing": False, "last": "2024-12", "level": None},
                                         {"months": None, "ongoing": False, "last": None, "level": "중"}],
                                  "S3": [None, {"months": None, "ongoing": False, "last": None, "level": None}]}


def test_pre_hire_counts_but_not_as_project(monkeypatch):
    hold(monkeypatch, worked("V1", "P1", "2024-01-01", "2024-12-31"), pre=[before("V2", SKT, "2010-01-01", "2010-12-31", [PM]), before("V1", SKT, None, None)])
    got = compared("V1", "V2")
    assert table(got, "client")[SKT][1]["months"] == 12
    assert [p["projects"] for p in got["people"]] == [1, 0] and got["together"] == []


def test_together(monkeypatch):
    """같은 프로젝트에서 기간이 겹친 달만 센다. 같은 프로젝트에 다른 때 있었으면 0이고, 날짜를 모르면 None."""
    hold(monkeypatch, worked("V1", "P1", "2024-01-01", "2024-12-31"), worked("V1", "P2", "2025-01-01", "2025-12-31"),
         worked("V2", "P1", "2024-07-01", "2025-06-30"), worked("V2", "P2", "2025-04-01", None), worked("V3", "P1", "2020-01-01", "2020-12-31"),
         worked("V4", "P1", None, None, months=5), worked("V5", "P3", "2020-01-01", "2020-06-30"))
    got = {"".join(t["people"]): (t["months"], t["total"], t["projects"]) for t in compared("V1", "V2", "V3", "V4", "V5")["together"]}
    assert got == {"V1V2": (15, 2, ["P2 구축", "P1 구축"]), "V1V3": (0, 1, ["P1 구축"]), "V2V3": (0, 1, ["P1 구축"]),
                   "V1V4": (None, 1, ["P1 구축"]), "V2V4": (None, 1, ["P1 구축"]), "V3V4": (None, 1, ["P1 구축"])}


def test_long_list_keeps_everyones_best(monkeypatch):
    """줄을 줄여도 사람마다 가장 많이 한 것은 남는다. 여럿이 한 것이 먼저다."""
    codes = [f"S{i}" for i in range(10, 22)]
    hold(monkeypatch, *(worked(p, "P1", "2024-01-01", "2024-12-31", tech=codes) for p in ("V1", "V2")), worked("V3", "P2", "2010-01-01", "2010-03-31", tech=[KAFKA]),
         names=[*NAMES, *({"label": "Skill", "id": c, "name": c} for c in codes)])
    tech = next(k for k in compared("V1", "V2", "V3")["kinds"] if k["kind"] == "tech")
    assert tech["total"] == 13 and len(tech["rows"]) == compare.ROWS
    assert [r["name"] for r in tech["rows"]][-1] == KAFKA


def test_long_past_work_is_not_cut(monkeypatch):
    """화면에는 개월 수가 보이니, 예전 일이라 무게가 작아도 가장 오래 한 것이 빠지면 안 된다."""
    codes = [f"S{i}" for i in range(10, 22)]
    hold(monkeypatch, worked("V1", "P1", "2000-01-01", "2009-12-31", tech=[KAFKA]), worked("V1", "P1", "2026-01-01", "2026-06-30", tech=codes),
         worked("V2", "P2", "2026-01-01", "2026-06-30", tech=codes), names=[*NAMES, *({"label": "Skill", "id": c, "name": c} for c in codes)])
    got = table(compared("V1", "V2"), "tech")
    assert got[KAFKA][0]["months"] == 120 and len(got) == compare.ROWS


def test_shared_rows_first(monkeypatch):
    hold(monkeypatch, worked("V1", "P1", "2016-01-01", "2026-06-30", tech=[JAVA]), *(worked(p, "P2", "2026-01-01", "2026-03-31", tech=[KAFKA]) for p in ("V1", "V2")))
    assert list(table(compared("V1", "V2"), "tech")) == [KAFKA, JAVA]


def test_together_stops_today(monkeypatch):
    hold(monkeypatch, *(worked(p, "P1", "2026-09-01", "2028-12-31") for p in ("V1", "V2")))
    assert compared("V1", "V2")["together"][0]["months"] == 3


def test_level_only_for_skills(monkeypatch):
    """기술과 역할의 코드가 같아도 숙련도가 다른 표로 새지 않는다."""
    hold(monkeypatch, worked("V1", "P1", "2024-01-01", "2024-12-31", [PM]))
    assert table(compared("V1", "V2", skills=[("V2", PM, "상")]), "role")[PM] == [
        {"months": 12, "ongoing": False, "last": "2024-12", "level": None}, None]


def test_cells_follow_people(monkeypatch):
    """누구를 먼저 골라도 줄은 같고 칸만 따라 움직인다."""
    rng = random.Random(226)
    hold(monkeypatch, *(worked(p, rng.choice(["P1", "P2"]), f"20{y}-01-01", f"20{y}-0{rng.randint(2, 9)}-01", [rng.choice([PM, PL])], [rng.choice([JAVA, KAFKA, "S3"])])
                        for p in ("V1", "V2", "V3") for y in range(15, 26)))
    left, right = compared("V1", "V2", "V3"), compared("V3", "V1", "V2")
    for a, b in zip(left["kinds"], right["kinds"]):
        assert [(r["name"], r["cells"]) for r in a["rows"]] == [(r["name"], [*r["cells"][1:], r["cells"][0]]) for r in b["rows"]]


def test_endpoint(monkeypatch):
    for key in server.GRAPH_REQUIRED:
        monkeypatch.setenv(key, "x")
    monkeypatch.delenv("INTERNAL_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "base_date", lambda: TODAY)
    hold(monkeypatch, worked("V1", "P1", "2024-01-01", "2024-12-31"))
    with pytest.raises(NotFound):  # 없는 사람은 그래프를 읽기 전에 안다
        compare.compare(["V1", "V9"], TODAY, run=None)
    assert call(server.post_compare, server.Comparison(people=["V1", "V9"], user_id="u1")) == (404, {"error": "NOT_FOUND"})
    monkeypatch.setattr(history, "_held", None)
    assert call(server.post_compare, server.Comparison(people=["V1", "V2"], user_id="u1")) == (502, {"error": "UPSTREAM_FAILED"})
    for people in (["V1"], ["V1", "V1"], ["V1", "V2", "V3", "V4", "V5", "V6"], ["V1", "C0001"]):
        with pytest.raises(ValidationError):
            server.Comparison(people=people, user_id="u1")


def test_on_neo4j(monkeypatch):
    """Neo4j에 접속할 수 있으면 실제 조회문으로. 같은 프로젝트에서 일한 두 사람의 겹친 프로젝트와 숙련도가 그래프와 같은지 본다."""
    from cypher_conversion.run import run_cypher
    try:
        pair = run_cypher("""MATCH (a:Person)-[r:PARTICIPATED_IN]->(j:Project)<-[s:PARTICIPATED_IN]-(b:Person)
WHERE a.id < b.id AND r.start < s.end AND s.start < r.end AND r.start < date('2026-01-01') AND s.start < date('2026-01-01')
  AND EXISTS { (a)-[:HAS_SKILL]->() } AND EXISTS { (b)-[:HAS_SKILL]->() }
RETURN a.id AS a, b.id AS b, j.id AS id, j.name AS name ORDER BY a, b, id LIMIT 1""", {})
    except Exception as e:
        pytest.skip(f"Neo4j에 접속할 수 없어 건너뜀: {type(e).__name__}")
    pair, held = pair[0], history.read()
    monkeypatch.setattr(history, "_held", ("판", held))
    monkeypatch.setattr(compare, "PROJECTS", 100)
    monkeypatch.setattr(compare, "ROWS", 1000)
    people = [pair["a"], pair["b"]]
    got = compare.compare(people, TODAY)
    assert [p["person_id"] for p in got["people"]] == people and pair["name"] in got["together"][0]["projects"]
    levels = run_cypher("MATCH (p:Person)-[h:HAS_SKILL]->(s:Skill) WHERE p.id IN $people AND h.proficiency IS NOT NULL "
                        "RETURN p.id AS person, coalesce(s.official_name, s.name) AS skill, h.proficiency AS level", {"people": people})
    assert levels and all(table(got, "tech")[r["skill"]][people.index(r["person"])]["level"] == r["level"] for r in levels)
