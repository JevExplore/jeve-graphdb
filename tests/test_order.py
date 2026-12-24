"""검색 결과의 순서와 이유 (#215). 그래프 이력 → 근거 표 → 조건마다 맞는 이력 → 순서."""
import json
import threading
import time
from datetime import date

import pytest
from neo4j.time import Date

from agent import graph, history, order, server
from agent.history import Person
from cypher_conversion import build
from graph_load.rds import read_csv_dir
from query_normalization import data
from scripts import check_ranking
from tests import reference
from tests.fixtures import synthetic
from tests.test_agent import FakeRedis
from tests.test_cypher import AS_OF, CASES, all_of, any_of, block, grouped, part, query, v
from text2cypher.result import SHOW_ROWS

refresh = history.refresh  # conftest가 테스트마다 막아 두기 전 원래 함수
TODAY = "2026-12-01"
UNTIL = date(2026, 12, 2).toordinal()
SKT, KT, PM, PL, KAFKA, JAVA = "C1", "C2", "R1", "R2", "S1", "S2"


def person(code, name, hire="2015-01-01", career="2010-01-01"):
    return {"id": code, "name": name, "hire": hire, "career": career}


def project(code, client, start="2015-01-01", end="2026-12-31", program=(), domain=("D1",)):
    return {"id": code, "start": start, "end": end, "client": [client], "domain": list(domain), "program": list(program)}


def worked(who, where, start, end, role=(), tech=(), months=None):
    return {"person": who, "id": f"{who}-{where}-{start}", "project": where, "start": start, "end": end, "months": months,
            "role": list(role), "tech": list(tech)}


def before(who, client, start, end, role=(), tech=(), months=None):
    return {"person": who, "id": f"{who}-{client}", "client": client, "domain": "D2", "start": start, "end": end, "months": months,
            "role": list(role), "tech": list(tech)}


PEOPLE = [person("V1", "다온"), person("V2", "가람", hire="2021-03-01", career="2001-01-01"), person("V3", "나래", hire="2024-03-01"),
          person("V4", "라온", hire=None, career=None)]
PROJECTS = [project("P1", SKT, program=["B1"]), project("P2", KT), project("P3", SKT, "2020-01-01", "2020-12-31", program=["B1"])]
IN_HOUSE = [
    worked("V1", "P1", "2016-01-01", "2018-12-31", role=[PM], tech=[JAVA]),
    worked("V1", "P2", "2025-01-01", "2025-06-30", role=[PL], tech=[KAFKA]),
    worked("V2", "P1", "2024-07-01", "2026-06-30", role=[PM], tech=[KAFKA]),
    worked("V2", "P3", "2020-03-01", "2020-08-31", role=[PL], tech=[JAVA]),
    worked("V3", "P1", "2025-01-01", None, role=[PL], tech=[JAVA, KAFKA]),
    worked("V4", "P3", None, None, role=[PM], tech=[KAFKA], months=6),
]
BEFORE = [before("V2", KT, "2005-01-01", "2008-12-31", role=[PL], tech=[JAVA])]
KNOWN = history.history(PEOPLE, PROJECTS, IN_HOUSE, BEFORE)


@pytest.fixture
def known(monkeypatch):
    monkeypatch.setattr(history, "_held", ("판", KNOWN))
    return KNOWN


def weak_points(*blocks, people=()):
    return {r["person_id"]: r["weak"] for r in order.arrange(rows(*people), query(*blocks), TODAY)[0]}


def rows(*codes):
    return [{"person_id": p["id"], "person_name": p["name"]} for p in PEOPLE if not codes or p["id"] in codes]


def spent(*blocks):
    """[(표시, {사람: 개월 수})]."""
    return [(c.label, {p: round(order.months(order.flat(works))) for p, works in sorted(c.people.items())})
            for c in history.conditions(list(blocks), KNOWN.table, TODAY)]


def recent(years):
    return {"kind": "recent_years", "value": years}


# ---------------------------------------------------------------- 조건마다 맞는 이력

@pytest.mark.parametrize("blocks, expected", [
    pytest.param([part(role=any_of(v(PM, text="PM")))], [("PM", {"V1": 36, "V2": 24, "V4": 6})], id="날짜 없는 이력은 개월 수로"),
    pytest.param([part(client=any_of(v(SKT, text="SKT")), tech=all_of(v(KAFKA, text="Kafka")))],
                 [("SKT · Kafka", {"V2": 24, "V3": 23, "V4": 6})], id="한 프로젝트에 묶인 조건은 같은 참여에서"),
    pytest.param([part(tech=all_of(v(JAVA, text="Java"), v(KAFKA, text="Kafka")))], [("Java · Kafka", {"V3": 23})], id="한 프로젝트에서 둘 다"),
    pytest.param([part(tech=any_of(v(JAVA, text="Java"), v(KAFKA, text="Kafka")))],
                 [("Java 또는 Kafka", {"V1": 42, "V2": 78, "V3": 23, "V4": 6})], id="하나라도 맞으면 합침, 입사 전 포함"),
    pytest.param([block("has_skill", tech=all_of(v(JAVA, text="Java"), v(KAFKA, text="Kafka")))],
                 [("Java", {"V1": 36, "V2": 54, "V3": 23}), ("Kafka", {"V1": 6, "V2": 24, "V3": 23, "V4": 6})], id="보유 기술 둘은 따로"),
    pytest.param([block("pre_hire", role=any_of(v(PL, text="PL")))], [("PL", {"V2": 48})], id="입사 전만"),
    pytest.param([block("program_all_stages", program=v("B1", text="B사업"))], [("B사업", {"V1": 36, "V2": 30, "V3": 23, "V4": 6})], id="사업 전 단계"),
    pytest.param([block("worked_with", person=v("V2", text="가람"))], [("가람님과 같이", {})], id="종료일 없는 이력은 겹친 것으로 안 봄"),
    pytest.param([block("compare", metric="days", left={"tech": all_of(v(KAFKA, text="Kafka"))}, right={"tech": all_of(v(JAVA))})],
                 [("Kafka", {"V1": 6, "V2": 24, "V3": 23, "V4": 6})], id="비교는 더 길어야 하는 쪽"),
    pytest.param([grouped(1, part(role=any_of(v(PM, text="PM")))), grouped(1, block("has_skill", tech=any_of(v(JAVA, text="Java"))))],
                 [("PM 또는 Java", {"V1": 36, "V2": 78, "V3": 23, "V4": 6})], id="또는은 하나로"),
    # 질문에 기간이 있으면 그 안만. 날짜를 모르는 이력은 기간 조건에 맞지 않는다
    pytest.param([part(role=any_of(v(PM, text="PM")), period=recent(1))], [("PM", {"V2": 7})], id="최근 1년"),
    pytest.param([part(role=any_of(v(PM, text="PM")), period={"kind": "range", "from": "2018-01-01", "to": "2024-12-31"})],
                 [("PM", {"V1": 12, "V2": 6})], id="기간 범위"),
    pytest.param([part(client=any_of(v(SKT, text="SKT")), period={"kind": "current"})], [("SKT", {"V3": 23})], id="지금 하는 일은 시작부터"),
    # 화면 기간 탭은 참여 날짜를 몰라도 프로젝트가 그 기간이면 맞는다
    pytest.param([part(role=any_of(v(PM, text="PM")), period={"kind": "filter", "from": "2020-01-01", "to": "2020-12-31"})],
                 [("PM", {"V4": 6})], id="기간 탭"),
])
def test_conditions(blocks, expected):
    assert spent(*blocks) == expected


@pytest.mark.parametrize("b", [
    {**part(role=any_of(v(PM))), "negate": True},
    part(role=any_of(v(PM)), max_years=1),
    block("has_skill", tech=any_of(v(JAVA)), max_proficiency="하"),
    block("has_skill", min_proficiency="상"),
    block("hire_period", min_years=10),
    block("person", person=v("V1")),
    part(period=recent(3)),
])
def test_only_filters(b):
    """제외, 이하, 입사일, 사람 지정은 거르기만 한다. "조금 써 본"을 많이 쓴 순으로 세우지 않는다."""
    assert spent(b) == []
    assert [label for label, _ in spent(b, part(role=any_of(v(PL, text="PL"))))] == ["PL"]


def test_worked_with_counts_shared_time_only():
    people = [person("V1", "가"), person("V2", "나"), person("V3", "다")]
    lines = [worked("V1", "P1", "2020-01-01", "2020-12-31", tech=[JAVA]), worked("V2", "P1", "2020-07-01", "2022-12-31", tech=[JAVA]),
             worked("V2", "P2", "2023-01-01", "2023-12-31", tech=[KAFKA]), worked("V1", "P2", "2023-04-01", "2023-06-30"),
             worked("V3", "P1", "2021-01-01", "2021-12-31")]
    table = history.history(people, PROJECTS, lines, []).table

    def shared(**places):
        found = history.conditions([block("worked_with", person=v("V1", text="가"), **places)], table, TODAY)[0].people
        return {p: round(order.months(order.flat(works))) for p, works in found.items()}
    assert shared() == {"V2": 9}
    assert shared(client=any_of(v(SKT))) == {"V2": 6}
    assert shared(tech=all_of(v(KAFKA))) == {"V2": 3}


def test_dates_filled_from_what_is_known():
    """끝난 날과 개월 수로 시작을 구하고, 모르면 프로젝트나 입사 전 경력 기간을 있었을 수 있는 범위로 쓴다."""
    lines = [worked("V1", "P3", None, "2020-10-31", months=6), worked("V1", "P3", None, "2020-10-31"), worked("V1", "P3", None, None, months=2)]
    ended, unknown, _ = table = history.history(PEOPLE, PROJECTS, lines, [before("V2", KT, None, None, months=12)]).table.lines[:3]
    assert date.fromordinal(ended.start) == date(2020, 5, 2) and ended.end == date(2020, 11, 1).toordinal()
    assert unknown.start is None and unknown.room == (date(2020, 1, 1).toordinal(), date(2020, 11, 1).toordinal())
    assert table[2].room == (date(2020, 1, 1).toordinal(), date(2021, 1, 1).toordinal())
    early = history.history(PEOPLE, PROJECTS, [], [before("V2", KT, None, None, months=12), before("V4", KT, None, None)]).table.lines
    assert early[0].room == (date(2001, 1, 1).toordinal(), date(2021, 3, 1).toordinal()) and early[1].room is None


def test_only_the_last_day_is_known():
    """끝난 날만 알아도 그 기간 검색에는 맞는다. 있었을 수 있는 범위 중 기간에 드는 만큼만 센다."""
    known = history.history(PEOPLE, PROJECTS, [worked("V1", "P1", None, "2025-12-31", role=[PM])], [before("V4", KT, None, "2024-12-31", role=[PM])])
    assert known.table.lines[1].room == (date(2025, 1, 1).toordinal() - 365, date(2025, 1, 1).toordinal())
    for period, people in ((recent(3), {"V1", "V4"}), (recent(1), {"V1"}), ({"kind": "range", "from": "2026-06-01"}, set()),
                           ({"kind": "range", "from": "2020-01-01", "to": "2026-12-31"}, set())):
        [found] = history.conditions([part(role=any_of(v(PM, text="PM")), period=period)], known.table, TODAY)
        assert set(found.people) == people, period


def test_everyone_found_is_measured(tmp_path, monkeypatch):
    """검색에 맞은 사람은 조건마다 맞는 이력이 잡힌다. 표에서 줄을 고르는 기준이 검색(build.py)과 어긋나면 점수가 조용히 바닥이 된다.
    아직 시작 안 한 참여는 검색에는 맞아도 한 일이 아니라 세지 않으니, 그런 줄이 있는 사람은 뺀다."""
    folder = synthetic.build(tmp_path)
    monkeypatch.setattr(data, "data_dir", lambda: folder / "n_data")
    monkeypatch.setattr(reference, "data_dir", lambda: folder / "n_data")
    table = check_ranking.from_tables(read_csv_dir(folder / "rds")).table
    caches, checked, until = (reference.data, reference.coworkers), 0, date.fromisoformat(AS_OF).toordinal() + 1
    for cached in caches:
        cached.cache_clear()
    try:
        for name, asked in CASES.items():
            if asked["answer_shape"]["type"] != "find":
                continue
            found = {r["person_id"] for r in reference.answer(asked, today=AS_OF)}
            for condition in history.conditions(asked["blocks"], table, AS_OF):
                held = any(b["type"] == "has_skill" for b in asked["blocks"])  # 쓴 이력 없이 보유로만 등록한 기술이 있다
                missing = {p for p in found - condition.people.keys() if all(table.lines[i].start is None or table.lines[i].start < until for i in table.of[p])}
                assert not missing or held or build.or_groups(asked["blocks"]), (name, condition.label, len(missing))
                checked += 1
    finally:
        for cached in caches:
            cached.cache_clear()
    assert checked > 30


# ---------------------------------------------------------------- 순서와 이유

BOTH = query(part(role=any_of(v(PM, text="PM"))), part(tech=all_of(v(KAFKA, text="Kafka"))))


def test_recommended(known):
    got, by = order.arrange(rows("V1", "V2", "V4"), BOTH, TODAY)
    assert by == "recommended"
    assert got == [
        {"person_id": "V2", "person_name": "가람", "weak": None,
         "reasons": ["PM 24개월 (해 본 사람 보통 24개월), 마지막 2026-06", "PM, Kafka 같은 프로젝트에서 함께 24개월"]},
        {"person_id": "V1", "person_name": "다온", "weak": "Kafka 6개월, 해 본 사람 보통은 14개월",
         "reasons": ["PM 36개월 (해 본 사람 보통 24개월), 마지막 2018-12"]},
        {"person_id": "V4", "person_name": "라온", "weak": "Kafka 6개월, 해 본 사람 보통은 14개월",  # 날짜를 몰라 마지막은 말하지 않는다
         "reasons": ["PM 6개월 (해 본 사람 보통 24개월)", "PM, Kafka 같은 프로젝트에서 함께 6개월"]},
    ]
    assert json.dumps(got, ensure_ascii=False)


def test_reasons_for_old_and_unseen(known):
    java = query(block("has_skill", tech=all_of(v(JAVA, text="Java"), v(KAFKA, text="Kafka"))))
    got = {r["person_id"]: r for r in order.arrange(rows(), java, TODAY)[0]}
    assert got["V1"]["weak"] == "Kafka 6개월, 해 본 사람 보통은 14개월"
    assert got["V4"]["weak"] == "Java 이력 없음"
    pl = query(part(role=any_of(v(PM, text="PM"))), part(role=any_of(v(PL, text="PL"))))
    got = {r["person_id"]: r for r in order.arrange(rows("V1", "V2"), pl, TODAY)[0]}
    assert got["V2"]["weak"] is None and got["V1"]["weak"] == "PL 6개월, 해 본 사람 보통은 23개월"
    old = query(part(role=any_of(v(PM, text="PM"))), part(client=any_of(v(SKT, text="SKT"))))
    assert {r["person_id"]: r["weak"] for r in order.arrange(rows("V1"), old, TODAY)[0]} == {"V1": "SKT 마지막이 2018-12"}


def test_reasons_inside_period(known):
    """기간을 고르면 그 안에서 한 만큼만 말하고, 고른 기간의 끝을 마지막 참여로 보이지 않는다."""
    asked = query(part(role=any_of(v(PM, text="PM")), period={"kind": "range", "from": "2018-01-01", "to": "2024-12-31"}))
    got, _ = order.arrange(rows("V1", "V2"), asked, TODAY)
    assert [r["reasons"] for r in got] == [["기간 안에 PM 6개월 (해 본 사람 보통 9개월)"], ["기간 안에 PM 12개월 (해 본 사람 보통 9개월)"]]


def test_either_with_different_periods(known):
    """"또는"의 한쪽만 기간이 있으면 "기간 안에"라고 하지 않고, 마지막 날짜와 약한 점도 말하지 않는다."""
    asked = query(grouped(1, part(client=any_of(v(SKT, text="SKT")), period={"kind": "filter", "from": "2025-01-01", "to": "2026-12-31"})),
                  grouped(1, block("has_skill", tech=any_of(v(JAVA, text="Java")))))
    got, _ = order.arrange(rows("V1", "V2"), asked, TODAY)
    assert [r["reasons"][0] for r in got] == ["SKT 또는 Java 72개월 (해 본 사람 보통 36개월)", "SKT 또는 Java 36개월 (해 본 사람 보통 36개월)"]


def test_weak_points_are_true(known):
    pm, java = part(role=any_of(v(PM, text="PM"))), part(tech=any_of(v(JAVA, text="Java")))
    hired = block("hire_period", basis="hire", period={"kind": "range", "from": "2020-01-01"})
    # PM 이력이 없어도 입사일로 맞은 사람이다. 없다고 하지 않는다
    assert weak_points(grouped(1, pm), grouped(1, hired), people=("V3",)) == {"V3": None}
    # 기간 안에 없을 뿐 예전에는 했다
    assert weak_points(part(role=any_of(v(PM, text="PM")), period=recent(1)), java, people=("V1",)) == {"V1": "기간 안에 PM 이력 없음"}
    # 진행 중인 일, 보통보다 많이 한 일은 약한 점이 아니다
    for found in (weak_points(pm, java), weak_points(java, part(tech=any_of(v(KAFKA, text="Kafka")))), weak_points(part(role=any_of(v(PL, text="PL"))), java)):
        assert not any(w and "진행 중" in w for w in found.values()), found


def test_last_date_is_not_said_when_some_dates_are_missing(monkeypatch):
    lines = [worked("V1", "P1", "2018-01-01", "2018-12-31", tech=[JAVA]), worked("V1", "P3", None, None, tech=[JAVA], months=3),
             worked("V2", "P1", "2018-01-01", "2018-12-31", tech=[JAVA])]
    monkeypatch.setattr(history, "_held", ("판", history.history(PEOPLE, PROJECTS, lines, [])))
    got = {r["person_id"]: r["reasons"][0] for r in order.arrange(rows("V1", "V2"), query(part(tech=any_of(v(JAVA, text="Java")))), TODAY)[0]}
    assert got == {"V1": "Java 15개월 (해 본 사람 보통 13개월)", "V2": "Java 12개월 (해 본 사람 보통 13개월), 마지막 2018-12"}


def test_day_long_records_are_told_in_counts(monkeypatch):
    """하루짜리 기록만 있는 데이터는 횟수로 말하고, 약한 점도 횟수로 비교한다."""
    lines = [worked("V1", "P1", f"2016-0{n}-01", f"2016-0{n}-01", tech=[JAVA]) for n in range(1, 4)]
    lines += [worked(who, "P2", "2026-10-01", "2026-10-02", tech=[JAVA, KAFKA]) for who in ("V2", "V3")] + [worked("V1", "P2", "2026-10-01", "2026-10-02", tech=[KAFKA])]
    monkeypatch.setattr(history, "_held", ("판", history.history(PEOPLE, PROJECTS, lines, [])))
    got = {r["person_id"]: r for r in order.arrange(rows("V1", "V2"), query(part(tech=any_of(v(JAVA, text="Java"))), part(tech=any_of(v(KAFKA, text="Kafka")))), TODAY)[0]}
    assert "Java 1번 (해 본 사람 보통 1번), 마지막 2026-10" in got["V2"]["reasons"]
    assert got["V1"]["weak"] == "Java 마지막이 2016-03"  # 세 번이라 적은 게 아니라 오래된 것


@pytest.mark.parametrize("b, by, expected", [
    (block("hire_period", basis="hire", period={"kind": "range", "from": "2010-01-01"}), "hire", ["V3", "V2", "V1", "V4"]),
    (block("hire_period", basis="hire", max_years=20), "hire", ["V3", "V2", "V1", "V4"]),
    (block("hire_period", basis="hire", min_years=1), "hire", ["V1", "V2", "V3", "V4"]),
    (block("hire_period", basis="career", min_years=1), "career", ["V2", "V3", "V1", "V4"]),
    ({**block("hire_period", basis="hire", min_years=30), "negate": True}, "name", ["V2", "V3", "V1", "V4"]),
    ({**part(role=any_of(v(PM))), "negate": True}, "name", ["V2", "V3", "V1", "V4"]),
])
def test_order_without_history_conditions(known, b, by, expected):
    """이력으로 잴 조건이 없으면 추천인 척하지 않는다. 입사일, 경력은 조건을 더 넉넉히 채운 사람부터, 모르는 사람은 맨 뒤, 나머지는 이름순."""
    got, how = order.arrange(rows(), query(b), TODAY)
    assert (how, [r["person_id"] for r in got]) == (by, expected)
    assert "reasons" not in got[0]


def test_question_decides_order(known):
    ranked = [{"person_id": "V3", "person_name": "나래", "value": 5}, {"person_id": "V1", "person_name": "다온", "value": 3}]
    assert order.arrange(ranked, query(part(role=any_of(v(PM))), shape="top_n", n=2), TODAY) == (ranked, "question")
    assert order.arrange([{"count": 3}], query(part(role=any_of(v(PM))), shape="count"), TODAY) == ([{"count": 3}], None)


def test_name_order_when_ranking_fails(known, monkeypatch, caplog):
    """계산이 실패하거나 이력을 못 읽었어도 찾은 사람은 그대로 보여 준다. 로그에 질문이나 이름을 남기지 않는다."""
    expected = ["V2", "V3", "V1", "V4"]
    monkeypatch.setattr(order, "Ranking", lambda *_: {}["가람"])
    got, by = order.arrange(rows(), BOTH, TODAY)
    assert (by, [r["person_id"] for r in got]) == ("name", expected)
    assert caplog.messages == ["추천순을 계산하지 못함: KeyError"]
    monkeypatch.setattr(history, "_held", None)
    got, by = order.arrange(rows(), BOTH, TODAY)
    assert (by, [r["person_id"] for r in got]) == ("name", expected)


def test_reasons_only_for_shown_people(known):
    many = [{"person_id": f"V{n}", "person_name": f"{n:03}"} for n in range(1, SHOW_ROWS + 21)]
    got, _ = order.arrange(many, BOTH, TODAY)
    assert len(got) == len(many) and [("reasons" in r) for r in got] == [True] * SHOW_ROWS + [False] * 20
    assert {r["person_id"] for r in got} == {r["person_id"] for r in many}


# ---------------------------------------------------------------- 메모리에 두기

@pytest.fixture
def reads(monkeypatch):
    """그래프를 읽은 횟수를 센다."""
    seen = []
    monkeypatch.setattr(history, "read", lambda: seen.append(1) or KNOWN)
    return seen


def refreshed(version):
    """뒤에서 읽는 일이 끝날 때까지 기다린다."""
    refresh(version)
    if reading := history._reading:
        reading[0].result(timeout=5)


def test_reads_again_only_when_graph_changes(reads):
    for version in ("1", "1", "1", "2", "2"):
        refreshed(version)
        assert history.current() is KNOWN
    assert len(reads) == 2


def test_failed_read_keeps_the_old_one(reads, monkeypatch, caplog):
    refreshed("1")

    def down():
        raise OSError("bolt://graph.example.com 연결 실패")
    monkeypatch.setattr(history, "read", down)
    refreshed("2")
    assert history.current() is KNOWN and caplog.messages == ["이력을 읽지 못함: OSError"]
    monkeypatch.setattr(history, "read", lambda: reads.append(1) or KNOWN)
    refreshed("2")  # 바로 또 읽지 않고 잠시 쉰다. 그동안 검색은 기다리지 않는다
    assert len(reads) == 1 and history._reading is None
    monkeypatch.setattr(history, "RETRY_SECONDS", 0)
    refreshed("2")
    assert len(reads) == 2 and history._failed is None


def test_first_search_waits_a_little(monkeypatch):
    """서버가 뜬 뒤 첫 검색은 읽기를 잠깐 기다리고, 오래 걸리면 이력 없이 답한다."""
    ready = threading.Event()
    monkeypatch.setattr(history, "read", lambda: ready.wait(5) and KNOWN)
    monkeypatch.setattr(history, "WAIT_SECONDS", 0.2)
    refresh("1")
    started = time.monotonic()
    for _ in range(4):  # 본 검색과 기간 탭 셋. 한 번씩 기다리지 않고, 읽기 시작한 때부터 합쳐서 그만큼만
        assert history.current() is None
    assert time.monotonic() - started < 0.4
    ready.set()
    monkeypatch.setattr(history, "WAIT_SECONDS", 5)
    assert history.current() is KNOWN


def test_base_date_starts_reading(monkeypatch):
    seen = []
    monkeypatch.setattr(history, "refresh", lambda version, then: seen.append(version))
    monkeypatch.setattr(server, "run_cypher", lambda *_: [{"loaded_at": "a", "patched_at": None}])
    token = data.version.set(None)
    try:
        server.base_date()
    finally:
        data.version.reset(token)
    assert seen == ["[{'loaded_at': 'a', 'patched_at': None}]"]


# ---------------------------------------------------------------- 네 곳이 같은 순서

EXPECTED = ["V2", "V1", "V4"]


@pytest.fixture
def searched(known, monkeypatch):
    """검색은 늘 사람 코드순으로 세 명을 찾고, 근거 그래프는 비운다."""
    empty = {"context": {"program": None, "client": None, "criteria": None, "period": None}, "people": [],
             "evidence": {"nodes": [], "edges": [], "paths": {}}}
    monkeypatch.setattr(server, "run_cypher", lambda *_: rows("V1", "V2", "V4"))
    monkeypatch.setattr(server, "details", lambda *_: (empty, []))
    monkeypatch.setattr(server, "base_date", lambda **_: TODAY)


def codes(found):
    return [r["person_id"] for r in found]


def test_search_and_periods(searched):
    body = server.shown({"status": "ready", "session": "s", "result": BOTH, "notes": []}, {"s": {"question": "질문", "decomposed": {"blocks": []}}}, TODAY)
    assert body["order"] == "recommended" and codes(body["rows"]) == EXPECTED and body["rows"][0]["reasons"]
    assert body["periods"]["all"]["person_ids"] == EXPECTED
    y1 = body["periods"]["y1"]  # 최근 1년(2025~2026) 안에서는 다온의 PM 경험이 없다
    assert codes(y1["rows"]) == y1["person_ids"] and y1["person_ids"][0] == "V2"
    assert y1["rows"][0]["reasons"] == ["기간 안에 PM 18개월", "기간 안에 Kafka 18개월 (해 본 사람 보통 18개월)"]


def test_replay(searched, monkeypatch):
    monkeypatch.setattr(server, "store", FakeRedis)
    session = {"question": "질문", "decomposed": {"blocks": []}, "decided": []}
    body = server.Replay(questions=[], cypher="", cypher_params={"result": BOTH, "session": session}, user_id="u1")
    out, _, _ = server.replayed(body)
    assert out["order"] == "recommended" and codes(out["rows"]) == EXPECTED


def test_graph_query(searched):
    got = graph.query_graph("s", "PM 하고 Kafka 쓴 사람", {"question": "질문"}, today=TODAY,
                            ask=lambda *_: {"status": "ready", "session": "t", "notes": [], "result": BOTH},
                            run_query=lambda *_: rows("V1", "V2", "V4"),
                            build_evidence=lambda result, ids, today: (
                                {"nodes": [{"id": i, "kind": "person", "name": i, "attrs": {}} for i in ids], "edges": [], "paths": {}}, []))
    assert codes(got["items"]) == EXPECTED


def test_neo4j_dates():
    got = history.history([person("V1", "가", hire=Date(2015, 1, 1), career=None)], PROJECTS, [
        worked("V1", "P1", Date(2020, 1, 1), Date(2020, 1, 31), tech=[JAVA])], [])
    assert got.people["V1"] == Person("가", date(2015, 1, 1), None)
    assert got.table.lines[0].end - got.table.lines[0].start == 31
