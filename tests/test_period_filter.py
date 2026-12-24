"""검색 결과 기간 필터 (#184). 기간 kind filter, 기간 넣을 블록, 최근 N년 기간.

- Neo4j 없이: 만든 조건, 블록에 넣은 기간, 대상 판정, 프리셋 날짜를 본다.
- Neo4j가 있으면: 예시 A~E 이력을 쿼리 안 값으로 만들어 filter 조건을 실행해 본다 (그래프 데이터는 안 씀).
"""
import pytest

from agent.period_filter import filterable, presets, with_period
from agent.result import period
from cypher_conversion.build import FILTER_IN_HOUSE, Params, build_cypher, check_period, period_conditions


def v(*codes):
    return {"text": "표현", "codes": list(codes), "status": "confirmed", "method": "name"}


def any_of(*values):
    return {"match": "any", "values": list(values)}


def part(**fields):
    return {"type": "participation", "negate": False, **fields}


def block(kind, **fields):
    return {"type": kind, "negate": False, **fields}


def query(*blocks, shape="find"):
    return {"mode": "new", "blocks": list(blocks), "answer_shape": {"type": shape}, "fallback": None}


SHINHAN, FRONT, BACK = "C0100", "R0020", "R0021"
FILTER = {"kind": "filter", "from": "2021-01-01", "to": "2026-12-31"}


# ---------------------------------------------------------------- 기간 kind filter

def test_check_period_takes_filter():
    check_period(FILTER)


@pytest.mark.parametrize("bad", [
    {"kind": "filter", "from": "2021-01-01"},
    {"kind": "filter", "from": None, "to": "2026-12-31"},
    {"kind": "filter", "from": "2026-12-31", "to": "2021-01-01"},
    {"kind": "filter", "from": "2021", "to": "2026-12-31"},
    {"kind": "filter", "from": "2021-01-01", "to": "2026-12-31", "value": 5},
])
def test_check_period_rejects_broken_filter(bad):
    with pytest.raises(ValueError):
        check_period(bad)


def test_in_house_filter_looks_at_project_dates_first():
    params = Params()
    got = period_conditions(FILTER, params)
    assert got == [FILTER_IN_HOUSE.format(since="$v0", until="$v1")]
    assert params.values == {"v0": "2021-01-01", "v1": "2026-12-31"}
    assert "pj.start" in got[0] and "r.start" in got[0]


def test_pre_hire_filter_is_same_as_range():
    """입사 전 이력은 프로젝트가 없어 그 이력 날짜만 본다."""
    range_ = {"kind": "range", "from": FILTER["from"], "to": FILTER["to"]}
    assert period_conditions(FILTER, Params(), in_house=False) == period_conditions(range_, Params(), in_house=False)


def test_pre_hire_block_with_filter_has_no_project():
    cypher, _ = build_cypher(query(block("pre_hire", client=any_of(v(SHINHAN)), period=FILTER)), "2026-12-09")
    assert "pj." not in cypher


# 이 작업 전 Cypher. range, recent_years, current는 그대로여야 한다
OLD = {
    "range": ({"kind": "range", "from": "2020-01-01", "to": "2022-12-31"},
              ["(r.start IS NOT NULL OR r.end IS NOT NULL)", "coalesce(r.end, date($today)) >= date($v0)", "r.start <= date($v1)"]),
    "recent_years": ({"kind": "recent_years", "value": 3},
                     ["(r.start IS NOT NULL OR r.end IS NOT NULL)",
                      "coalesce(r.end, date($today)) >= date($today) - duration({months: $v0})"]),
    "current": ({"kind": "current"}, ["r.start IS NOT NULL", "r.start <= date($today)", "(r.end IS NULL OR r.end > date($today))"]),
}


@pytest.mark.parametrize("kind", OLD)
@pytest.mark.parametrize("in_house", [True, False])
def test_other_kinds_unchanged(kind, in_house):
    asked, expected = OLD[kind]
    assert period_conditions(asked, Params(), in_house=in_house) == expected


# ---------------------------------------------------------------- 기간 넣을 블록

def test_with_period_puts_filter_on_history_blocks_only():
    result = query(part(client=any_of(v(SHINHAN))),
                   block("pre_hire", client=any_of(v(SHINHAN))),
                   {**part(role=any_of(v(BACK))), "negate": True},
                   block("has_skill", tech=any_of(v("S0036"))),
                   block("hire_period", min_years=3),
                   block("worked_with", person=v("V0001")),
                   block("person", person=v("V0002")),
                   block("program_all_stages", program=v("B0001")))
    got = with_period(result, "2021-01-01", "2026-12-31")
    marked = [b["type"] for b in got["blocks"] if (b.get("period") or {}).get("kind") == "filter"]
    assert marked == ["participation", "pre_hire"]
    assert not got["blocks"][2].get("period")  # 부정 블록
    assert "period" not in result["blocks"][0]  # 원본은 안 바뀜


def test_with_period_puts_filter_on_both_compare_sides():
    result = query({"type": "compare", "negate": False, "metric": "count",
                    "left": {"client": any_of(v(SHINHAN))}, "right": {"client": any_of(v("C0001"))}})
    got = with_period(result, "2019-01-01", "2020-12-31")["blocks"][0]
    expected = {"kind": "filter", "from": "2019-01-01", "to": "2020-12-31"}
    assert got["left"]["period"] == expected and got["right"]["period"] == expected
    build_cypher(with_period(result, "2019-01-01", "2020-12-31"), "2026-12-09")  # 비교 블록 검사도 지나감


def test_with_period_puts_filter_on_each_or_group_block():
    result = query({**part(role=any_of(v(FRONT))), "or_group": 1}, {**part(role=any_of(v(BACK))), "or_group": 1})
    got = with_period(result, "2021-01-01", "2026-12-31")
    assert all(b["period"]["kind"] == "filter" for b in got["blocks"])


def test_with_period_all_is_plain_copy():
    result = query(part(client=any_of(v(SHINHAN))))
    got = with_period(result, None, None)
    assert got == result and got is not result


def test_filterable():
    assert filterable(query(part(client=any_of(v(SHINHAN))))) is None
    assert filterable(query(block("has_skill", tech=any_of(v("S0036"))))) == "no_history"
    assert filterable(query({**part(client=any_of(v(SHINHAN))), "negate": True})) == "no_history"
    assert filterable(query(part(client=any_of(v(SHINHAN)), period={"kind": "range", "from": "2018-01-01"}))) == "asked_period"
    # "지금 투입 중이 아닌"은 다른 이력을 언제에서 찾을지 정하지 않는다
    busy = {"type": "participation", "negate": True, "period": {"kind": "current"}}
    assert filterable(query(part(client=any_of(v(SHINHAN))), busy)) is None
    assert filterable(query(busy)) == "no_history"
    assert filterable(query(part(client=any_of(v(SHINHAN))), {**busy, "period": {"kind": "range", "from": "2018-01-01"}})) == "asked_period"
    assert filterable(query(part(client=any_of(v(SHINHAN)), period={"kind": "current"}))) == "asked_period"
    # 입사 시기의 기간은 질문 이력 기간이 아니다
    assert filterable(query(part(client=any_of(v(SHINHAN))),
                            block("hire_period", period={"kind": "range", "from": "2020-01-01"}))) is None
    compared = {"type": "compare", "negate": False, "metric": "days",
                "left": {"client": any_of(v(SHINHAN)), "period": {"kind": "recent_years", "value": 3}},
                "right": {"client": any_of(v("C0001"))}}
    assert filterable(query(compared)) == "asked_period"


def test_presets_follow_screen_recent_period():
    assert presets("2026-12-09") == {
        "all": (None, None),
        "y1": ("2025-01-01", "2026-12-31"),
        "y3": ("2023-01-01", "2026-12-31"),
        "y5": ("2021-01-01", "2026-12-31"),
    }


def test_context_period_skips_filter():
    assert period([part(period=FILTER)], "2026-12-09") is None
    assert period([part(period={"kind": "range", "from": "2018-01-01", "to": "2018-12-31"})], "2026-12-09") == {
        "from": "2018-01", "to": "2018-12"}


# ---------------------------------------------------------------- Neo4j에서 filter 조건 실행 (예시 A~E)
# 신한은행 P1(2016-01 ~ 2026-06), P2(2019-03 ~ 2020-12), P3(2024-01 ~ 2025-06). 프론트 참여만 둔다 (C의 P3는 백엔드)

PROJECTS = {"P1": ("2016-01-01", "2026-06-30"), "P2": ("2019-03-01", "2020-12-31"), "P3": ("2024-01-01", "2025-06-30")}
FRONT_LINES = [("A", "P1", "2016-01-01", "2017-12-31"), ("B", "P1", "2025-01-01", "2026-06-30"),
               ("C", "P2", "2019-03-01", "2020-12-31"), ("D", "P3", None, None), ("E", "P1", None, None)]
EXAMPLE = """UNWIND $lines AS x
WITH x.person AS person, x.project AS project,
     {start: date(x.pj_start), end: date(x.pj_end)} AS pj, {start: date(x.start), end: date(x.end)} AS r
WHERE {condition}
RETURN DISTINCT person ORDER BY person"""


@pytest.fixture(scope="module")
def run_cypher():
    try:
        from cypher_conversion import run
        run.run_cypher("RETURN 1", {})
    except Exception as e:  # 접속 정보 없음, 서버 꺼짐
        pytest.skip(f"Neo4j에 접속할 수 없어 건너뜀: {type(e).__name__}")
    return run.run_cypher


@pytest.mark.parametrize("window, expected", [
    (("2021-01-01", "2026-12-31"), ["B", "D", "E"]),
    (("2019-01-01", "2020-12-31"), ["C", "E"]),
])
def test_example_people(run_cypher, window, expected):
    lines = [{"person": p, "project": j, "pj_start": PROJECTS[j][0], "pj_end": PROJECTS[j][1], "start": s, "end": e}
             for p, j, s, e in FRONT_LINES]
    cypher = EXAMPLE.replace("{condition}", FILTER_IN_HOUSE.format(since="$since", until="$until"))
    rows = run_cypher(cypher, {"lines": lines, "since": window[0], "until": window[1], "today": "2026-12-09"})
    assert [r["person"] for r in rows] == expected
