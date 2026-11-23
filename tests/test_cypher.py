"""조건 블록 → Cypher (이슈 #6).

- Neo4j 없이: 만든 Cypher와 파라미터 모양을 확인한다.
- Neo4j가 있으면: 실행 결과를 normalized 데이터로 직접 계산한 결과(tests/reference.py)와 비교한다.
  접속 정보(.env의 NEO4J_*)가 없거나 접속이 안 되면 건너뛴다.
"""
from datetime import date, timedelta

import pytest

from cypher_conversion import build
from cypher_conversion.build import build_cypher
from tests import reference


def v(*codes, text="표현"):
    return {"text": text, "codes": list(codes), "status": "confirmed", "method": "name"}


def any_of(*values):
    return {"match": "any", "values": list(values)}


def all_of(*values):
    return {"match": "all", "values": list(values)}


def part(**fields):
    return {"type": "participation", "negate": False, **fields}


def block(kind, **fields):
    return {"type": kind, "negate": False, **fields}


def query(*blocks, shape="find", **shape_fields):
    return {"mode": "new", "blocks": list(blocks), "answer_shape": {"type": shape, **shape_fields}, "fallback": None}


SKT, SK_INNO = "C0001", "C0009"
PM, PL, DEVELOPER = "R0001", "R0003", "R0013"
JAVA, PYTHON, SPRING, ORACLE, REDIS, K8S = "S0036", "S0037", "S0041", "S0067", "S0074", "S0116"
PUBLIC = "D0006"

CASES = {
    "고객사": query(part(client=any_of(v(SKT)))),
    "고객사 + 그 프로젝트 기술": query(part(client=any_of(v(SKT)), tech=all_of(v(K8S)))),
    "역할 + 최근 3년": query(part(role=any_of(v(PM)), period={"kind": "recent_years", "value": 3})),
    "사업": query(part(program=v("B0011"))),
    "프로젝트": query(part(project=v("P0815"))),
    "도메인 + 역할 둘 중 하나": query(part(domain=any_of(v(PUBLIC)), role=any_of(v(PM), v(PL)))),
    "기술 둘 다 같은 프로젝트": query(part(tech=all_of(v(JAVA), v(SPRING)))),
    "역할 묶음 (값 하나에 코드 여럿)": query(part(role=any_of(v(PM, PL)))),
    "고객사 3번 이상": query(part(client=any_of(v(SK_INNO)), min_count=3)),
    "기술 5년 이상 (입사 전 포함, 겹침 한 번)": query(part(tech=all_of(v(JAVA)), min_years=5)),
    "역할 1년 이하": query(part(role=any_of(v(PM)), max_years=1)),
    "고객사 + 기간 범위": query(part(client=any_of(v(SK_INNO)), period={"kind": "range", "from": "2020-01-01", "to": "2022-12-31"})),
    "2020년 이후": query(part(client=any_of(v(SKT)), period={"kind": "range", "from": "2020-01-01"})),
    "NOT": query({**part(client=any_of(v(SKT))), "negate": True}),
    "블록 둘 (다른 프로젝트여도 됨)": query(part(client=any_of(v(SKT))), part(tech=all_of(v(K8S)))),
    "블록 둘 + NOT": query(part(program=v("B0011")), {**part(tech=all_of(v(JAVA))), "negate": True}),
    "세기": query(part(client=any_of(v(SKT)), tech=all_of(v(K8S))), shape="count"),

    "보유 기술": query(block("has_skill", tech=any_of(v(REDIS)))),
    "보유 기술 + 숙련도 중 이상": query(block("has_skill", tech=any_of(v(REDIS)), min_proficiency="중")),
    "보유 기술 둘 다 중 이상": query(block("has_skill", tech=all_of(v(JAVA), v(SPRING)), min_proficiency="중")),
    "보유 기술 숙련도 하만": query(block("has_skill", tech=any_of(v(JAVA)), max_proficiency="하")),
    "보유 기술 프로젝트 5개 이상": query(block("has_skill", tech=any_of(v(PYTHON)), min_project_count=5)),
    "기술 상관없이 숙련도 상": query(block("has_skill", min_proficiency="상")),

    "함께 일함": query(block("worked_with", person=v("V0001"))),
    "함께 일함 3번 이상": query(block("worked_with", person=v("V0001"), min_shared_projects=3)),

    "사업 전 단계 (프로젝트 3개)": query(block("program_all_stages", program=v("B0012"))),
    "사업 전 단계 (프로젝트 7개)": query(block("program_all_stages", program=v("B0003"))),

    "입사 전 고객사": query(block("pre_hire", client=any_of(v("C0014")))),
    "입사 전 도메인 + 역할": query(block("pre_hire", domain=any_of(v("D0005")), role=any_of(v("R0013")))),
    "입사 전 기술 + 기간": query(block("pre_hire", tech=all_of(v("S0054")), period={"kind": "range", "to": "2005-12-31"})),

    "사람": query(block("person", person=v("V0001"))),

    "입사 2020년 이후": query(block("hire_period", basis="hire", period={"kind": "range", "from": "2020-01-01"})),
    "입사 기간 범위": query(block("hire_period", basis="hire", period={"kind": "range", "from": "2010-01-01", "to": "2014-12-31"})),
    "입사 15년 이상": query(block("hire_period", basis="hire", min_years=15)),
    "입사 5년 이하": query(block("hire_period", basis="hire", max_years=5)),
    "경력 25년 이상": query(block("hire_period", basis="career", min_years=25)),

    "참여 + 보유 기술": query(part(client=any_of(v(SKT))), block("has_skill", tech=any_of(v(REDIS)), min_proficiency="중")),
    "입사 시기 + 입사 전 이력 없음": query(block("hire_period", min_years=15), {**block("pre_hire", client=any_of(v("C0014"))), "negate": True}),
    "함께 일함 + 세기": query(block("worked_with", person=v("V0001")), part(tech=all_of(v(JAVA))), shape="count"),

    "역할별 몇 명": query(part(client=any_of(v(SKT))), shape="group_count", by="role"),
    "고객사별 몇 명 (조건 고객사만)": query(part(client=any_of(v(SKT), v(SK_INNO))), shape="group_count", by="client"),
    "사업별 몇 명": query(part(tech=all_of(v(K8S))), shape="group_count", by="program"),
    "도메인별 몇 명 (기준 블록 없음)": query(block("hire_period", max_years=5), shape="group_count", by="domain"),
    "보유 기술별 몇 명": query(block("has_skill", tech=any_of(v(JAVA), v(PYTHON), v(REDIS)), min_proficiency="중"),
                         shape="group_count", by="tech"),
    "잘하는 사람 3명 (기준 없음 → 프로젝트 수)": query(block("has_skill", tech=any_of(v(REDIS)), min_proficiency="중"),
                                          shape="top_n", n=3),
    "프로젝트 제일 많이 한 5명": query(part(client=any_of(v(SKT))), shape="top_n", n=5, by="project_count"),
    "제일 오래 한 5명": query(part(domain=any_of(v(PUBLIC)), tech=all_of(v(JAVA))), shape="top_n", n=5, by="days"),
    "같이 제일 많이 한 3명": query(block("worked_with", person=v("V0001")), shape="top_n", n=3, by="shared_project_count"),
    "경력 많은 순 10명 (이력 전체)": query(block("hire_period", basis="career", min_years=25), shape="top_n", n=10, by="days"),
    # 입사 전 이력이 결과를 바꾸는 경우 (2026-11-23 합의: 프로젝트 수, 묶어 세기 모두 입사 전 포함)
    "프로젝트 수에 입사 전 포함 (사내만이면 27명)": query(part(tech=all_of(v(ORACLE)), min_count=3)),
    "묶어 세기에 입사 전 고객사 포함": query(part(role=any_of(v(DEVELOPER))), shape="group_count", by="client"),
    "사업별은 사내만": query(part(role=any_of(v(DEVELOPER))), shape="group_count", by="program"),
    "프로젝트 수 순위에 입사 전 포함": query(part(tech=all_of(v(ORACLE))), shape="top_n", n=10, by="project_count"),
    "평균 참여 기간": query(part(client=any_of(v(SKT))), shape="aggregate", func="avg", field="days"),
    "참여 기간 합": query(block("has_skill", tech=any_of(v(K8S))), shape="aggregate", func="sum", field="days"),
}


# ---------------------------------------------------------------- Neo4j 없이

def test_values_are_parameters():
    cypher, params = build_cypher(CASES["고객사 + 그 프로젝트 기술"])
    assert SKT not in cypher and K8S not in cypher
    assert sorted(params.values()) == [[SKT], [K8S]]


def test_one_block_one_row():
    """블록 하나의 조건은 같은 이력 선 r 하나에서 함께 확인한다."""
    cypher, _ = build_cypher(CASES["고객사 + 그 프로젝트 기술"])
    assert cypher.count("PARTICIPATED_IN") == 1


def test_two_blocks_two_rows():
    cypher, _ = build_cypher(CASES["블록 둘 (다른 프로젝트여도 됨)"])
    assert cypher.count("PARTICIPATED_IN") == 2


def test_negate():
    cypher, _ = build_cypher(CASES["NOT"])
    assert "NOT (EXISTS" in cypher


def test_any_merges_codes_all_checks_each():
    _, params = build_cypher(CASES["도메인 + 역할 둘 중 하나"])
    assert [PM, PL] in params.values()
    _, params = build_cypher(CASES["기술 둘 다 같은 프로젝트"])
    assert [JAVA] in params.values() and [SPRING] in params.values()


def test_years_include_pre_hire_unless_project():
    cypher, _ = build_cypher(CASES["기술 5년 이상 (입사 전 포함, 겹침 한 번)"])
    assert "PRE_HIRE_SERVED" in cypher
    cypher, _ = build_cypher(query(part(program=v("B0011"), min_years=1)))
    assert "PRE_HIRE_SERVED" not in cypher


def test_unconfirmed_value_rejected():
    with pytest.raises(ValueError):
        build_cypher(query(part(client=any_of({"text": "LG전자", "codes": [], "status": "ask_user"}))))


def test_unknown_field_rejected():
    """칸 이름이 바뀌거나 틀리면 그 조건을 빼고 실행하지 않고 멈춘다."""
    with pytest.raises(ValueError, match="clients"):
        build_cypher(query(part(clients=any_of(v(SKT)))))


def test_worked_with_either_direction():
    """WORKED_WITH는 한 방향으로만 적재돼 있어 방향 없이 찾아야 한다."""
    cypher, _ = build_cypher(CASES["함께 일함"])
    assert "-[w:WORKED_WITH]-(" in cypher


def test_skill_all_checks_each_skill():
    cypher, _ = build_cypher(CASES["보유 기술 둘 다 중 이상"])
    assert cypher.count("HAS_SKILL") == 2


def test_unknown_field_rejected_for_every_block():
    with pytest.raises(ValueError, match="client"):
        build_cypher(query(block("has_skill", client=any_of(v(SKT)))))


def test_shared_count_needs_worked_with():
    with pytest.raises(ValueError):
        build_cypher(query(part(client=any_of(v(SKT))), shape="top_n", n=3, by="shared_project_count"))


def test_pre_hire_block_never_drops_project_condition():
    """칸 검사를 거치지 않고 불려도 사내 프로젝트 조건을 빼고 실행하지 않는다."""
    with pytest.raises(ValueError):
        build.pre_hire(block("pre_hire", program=v("B0011")), build.Params())


@pytest.mark.parametrize("bad", [
    {"negate": False, "client": any_of(v(SKT))},                                        # type 없음
])
def test_block_without_type_rejected(bad):
    with pytest.raises(ValueError):
        build_cypher(query(bad))


@pytest.mark.parametrize("n", [None, 0, -1, 2.5, "3", True])
def test_top_n_needs_positive_int(n):
    with pytest.raises(ValueError):
        build_cypher(query(part(client=any_of(v(SKT))), shape="top_n", n=n))


def test_fallback_rejected():
    with pytest.raises(ValueError):
        build_cypher({**CASES["고객사"], "fallback": {"reason": "PATH"}})


# ---------------------------------------------------------------- Neo4j에서 실행

@pytest.fixture(scope="module")
def run_cypher():
    try:
        from cypher_conversion import run
        run.run_cypher("RETURN 1", {})
    except Exception as e:  # 접속 정보 없음, 서버 꺼짐
        pytest.skip(f"Neo4j에 접속할 수 없어 건너뜀: {type(e).__name__}")
    return run.run_cypher


@pytest.mark.parametrize("name", CASES)
def test_same_as_reference(run_cypher, name):
    got = run_cypher(*build_cypher(CASES[name]))
    expected = reference.answer(CASES[name])
    if CASES[name]["answer_shape"]["type"] == "aggregate":  # 평균은 소수 계산 순서에 따라 끝자리가 다를 수 있다
        assert len(got) == 1 and got[0] == pytest.approx(expected[0])
    else:
        assert got == expected


# ---------------------------------------------------------------- 날짜 규칙 (지금 데이터와 무관하게)
#
# 그래프 대신 값을 직접 넣어 Neo4j에서 계산하고, 같은 규칙의 Python 계산과 비교한다.
# 종료일 없음 = 진행 중(오늘까지), 시작일 없음 = 기간을 모름.

TODAY = date.today()
D = date.fromisoformat

INTERVALS = {
    "떨어짐": [(D("2020-01-01"), D("2020-01-31")), (D("2020-03-01"), D("2020-03-10"))],
    "겹침": [(D("2020-01-01"), D("2020-12-31")), (D("2020-06-01"), D("2021-06-30"))],
    "안에 들어감": [(D("2020-01-01"), D("2020-12-31")), (D("2020-03-01"), D("2020-03-31"))],
    "바로 이어짐": [(D("2020-01-01"), D("2020-01-31")), (D("2020-02-01"), D("2020-02-29"))],
    "같은 기간": [(D("2021-01-01"), D("2021-01-10"))] * 3,
    "순서 섞임": [(D("2022-05-01"), D("2022-05-31")), (D("2020-01-01"), D("2020-01-10")), (D("2022-04-20"), D("2022-05-05"))],
    "셋이 이어서 겹침": [(D("2020-01-01"), D("2020-01-20")), (D("2020-03-01"), D("2020-03-20")), (D("2020-01-15"), D("2020-03-05"))],
    "하루": [(D("2020-01-01"), D("2020-01-01"))],
    "없음": [],
}


@pytest.mark.parametrize("name", INTERVALS)
def test_merged_days_rule(run_cypher, name):
    got = run_cypher(f"RETURN {build.merged_days('$iv')} AS days", {"iv": [list(x) for x in INTERVALS[name]]})
    assert got[0]["days"] == reference.merged_days(INTERVALS[name])


ROWS = {
    "기간 있음": {"start": D("2019-01-01"), "end": D("2021-06-30")},
    "종료일 없음 (진행 중)": {"start": D("2019-01-01"), "end": None},
    "시작일 없음": {"start": None, "end": D("2021-06-30")},
    "둘 다 없음": {"start": None, "end": None},
}
PERIODS = {
    "최근 3년": {"kind": "recent_years", "value": 3},
    "~부터": {"kind": "range", "from": "2022-01-01"},
    "~까지": {"kind": "range", "to": "2020-12-31"},
    "범위": {"kind": "range", "from": "2020-01-01", "to": "2020-12-31"},
}


@pytest.mark.parametrize("row", ROWS)
@pytest.mark.parametrize("period", PERIODS)
def test_period_rule_with_missing_dates(run_cypher, row, period):
    params = build.Params()
    conditions = build.period_conditions(PERIODS[period], params)
    got = run_cypher(f"WITH $row AS r RETURN coalesce({' AND '.join(conditions)}, false) AS ok",
                     {**params.values, "row": ROWS[row]})
    assert got[0]["ok"] == reference.period_ok(PERIODS[period], ROWS[row])


def test_ongoing_row_counts_until_today(run_cypher):
    start = TODAY - timedelta(days=99)
    got = run_cypher(f"WITH $row AS r RETURN {build.merged_days(f'[{build.SPAN}]')} AS days",
                     {"row": {"start": start, "end": None}})
    assert got[0]["days"] == 100


@pytest.mark.parametrize("negate", [False, True])
def test_unknown_hire_date(run_cypher, negate):
    """입사일을 모르면 '입사 15년 이상'에 들지 않고, NOT('15년 이상 제외')이면 남는다."""
    b = {**block("hire_period", min_years=15), "negate": negate}
    params = build.Params()
    condition = build.block_condition(b, params)
    got = run_cypher(f"WITH {{ax_start_year: null, start_year: null}} AS p RETURN coalesce({condition}, false) AS ok",
                     params.values)
    assert got[0]["ok"] == negate
