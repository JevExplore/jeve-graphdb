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


def grouped(number, b):
    return {**b, "or_group": number}


def compare(metric, left, right):
    return {"type": "compare", "negate": False, "metric": metric, "left": left, "right": right}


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
    # 같이 일한 곳 (#144). 같이 한 프로젝트 중 그 곳의 프로젝트만 본다
    "함께 일함 + 고객사 (하이닉스에서 같이)": query(block("worked_with", person=v("V0001"), client=any_of(v("C0007")))),
    "함께 일함 + 도메인": query(block("worked_with", person=v("V0001"), domain=any_of(v(PUBLIC)))),
    "함께 일함 + 사업": query(block("worked_with", person=v("V0001"), program=v("B0017"))),
    "함께 일함 + 고객사 2번 이상": query(block("worked_with", person=v("V0001"), client=any_of(v(SK_INNO)), min_shared_projects=2)),
    "함께 일함 + 고객사 + 세기": query(block("worked_with", person=v("V0001"), client=any_of(v("C0007"))), shape="count"),
    "고객사에서 같이 제일 많이 한 3명": query(block("worked_with", person=v("V0001"), client=any_of(v(SK_INNO))),
                                   shape="top_n", n=3, by="shared_project_count"),
    "같이 일한 곳 NOT": query(part(client=any_of(v(SK_INNO))),
                         {**block("worked_with", person=v("V0001"), client=any_of(v(SK_INNO))), "negate": True}),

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
    # 같이 일한 사람 항목별 세기는 같이 한 프로젝트에서 센다 (#162). 순위는 그 사람 전체 이력
    "같이 일한 곳 + 고객사별 (같이 한 프로젝트에서)": query(block("worked_with", person=v("V0001"), domain=any_of(v(PUBLIC))),
                                             shape="group_count", by="client"),
    "함께 일함 + 역할별 (곳 없어도 같이 한 프로젝트에서)": query(block("worked_with", person=v("V0001")), shape="group_count", by="role"),
    # 동명이인 후보 둘 중 최소 횟수를 채운 쪽과 같이 한 프로젝트만 센다 (V0015와는 한 번만 같이 한 사람이 있다)
    "후보 둘 + 최소 2번 + 고객사별 (채운 상대와 한 것만)": query(
        block("worked_with", person=v("V0003", "V0015"), min_shared_projects=2), shape="group_count", by="client"),
    "자바나 파이썬으로 같이 일한 사람 기술별 (그 두 기술만)": query(
        block("worked_with", person=v("V0001"), tech=any_of(v(JAVA), v(PYTHON))), shape="group_count", by="tech"),
    # 입사 전 이력 블록이 있으면 같이 한 프로젝트(사내)로 좁히지 않고 입사 전 포함 전체 이력에서 센다
    "함께 일함 + 입사 전 이력 + 역할별 (전체 이력)": query(
        block("worked_with", person=v("V0001")), block("pre_hire"), shape="group_count", by="role"),
    # 함께 일함 블록이 여럿이면 블록마다 센 값을 합친다 (V0010과 두 사업 모두 같이 일한 사람이 있다)
    "두 사업 모두 같이 일한 사람 사업별 (두 사업 다)": query(
        block("worked_with", person=v("V0010"), program=v("B0036")),
        block("worked_with", person=v("V0010"), program=v("B0037")), shape="group_count", by="program"),
    # 사업별은 입사 전 이력에 사업이 없어 입사 전 이력 블록이 있어도 같이 한 프로젝트(D0001)에서 센다
    "입사 전 이력 + 같이 일한 곳 + 사업별 (같이 한 곳의 사업만)": query(
        block("pre_hire"), block("worked_with", person=v("V0010"), domain=any_of(v("D0001"))),
        shape="group_count", by="program"),
    "함께 일함 + 자바 (찾는 사람이 같이 한 프로젝트에서 쓴 기술)": query(block("worked_with", person=v("V0001"), tech=all_of(v(JAVA)))),
    "같이 일한 사람 중 프로젝트 제일 많이 한 3명 (전체 이력)": query(block("worked_with", person=v("V0001")), shape="top_n", n=3),
    "경력 많은 순 10명 (이력 전체)": query(block("hire_period", basis="career", min_years=25), shape="top_n", n=10, by="days"),
    # 입사 전 이력이 결과를 바꾸는 경우 (2026-11-23 합의: 프로젝트 수, 묶어 세기 모두 입사 전 포함)
    "프로젝트 수에 입사 전 포함 (사내만이면 27명)": query(part(tech=all_of(v(ORACLE)), min_count=3)),
    "묶어 세기에 입사 전 고객사 포함": query(part(role=any_of(v(DEVELOPER))), shape="group_count", by="client"),
    "사업별은 사내만": query(part(role=any_of(v(DEVELOPER))), shape="group_count", by="program"),
    "프로젝트 수 순위에 입사 전 포함": query(part(tech=all_of(v(ORACLE))), shape="top_n", n=10, by="project_count"),
    "보유 기술 기준 역할별 (그 기술 쓴 이력에서)": query(block("has_skill", tech=any_of(v(JAVA))), shape="group_count", by="role"),
    "보유 기술 기준 고객사별 (그 기술 쓴 이력에서)": query(block("has_skill", tech=any_of(v(REDIS)), min_proficiency="중"),
                                          shape="group_count", by="client"),
    "블록 없음 (전원)": query(shape="count"),
    "입사 1.5년 이상 (소수 연수)": query(block("hire_period", min_years=1.5), shape="count"),
    "최근 0.5년 참여": query(part(client=any_of(v(SKT)), period={"kind": "recent_years", "value": 0.5}), shape="count"),
    "진행 중 참여자": query(part(period={"kind": "current"}), shape="count"),
    "진행 중 + 역할": query(part(role=any_of(v(PM)), period={"kind": "current"})),
    "진행 중 프로젝트 수 (입사 전 이력은 진행 중이 없음)": query(part(period={"kind": "current"}, min_count=1), shape="count"),
    # 재는 질문의 기준 참여 블록은 입사 전 이력만 있어도 후보 (#150). V0001은 HP-UX(S0096)를 입사 전에만 씀
    "입사 전에만 쓴 기술도 순위 후보": query(part(tech=all_of(v("S0096"))), shape="top_n", n=3, by="days"),
    "입사 전에만 쓴 기술도 역할별 세기": query(part(tech=all_of(v("S0096"))), shape="group_count", by="role"),
    "입사 전에만 쓴 기술도 평균": query(part(tech=all_of(v("S0096"))), shape="aggregate", func="avg", field="days"),
    "일반 검색은 사내 이력만": query(part(tech=all_of(v("S0096")))),
    "협업 횟수 순위의 참여 블록은 사내 이력만": query(part(tech=all_of(v("S0096"))), block("worked_with", person=v("V0002")),
                                       shape="top_n", n=3, by="shared_project_count"),
    "평균 참여 기간": query(part(client=any_of(v(SKT))), shape="aggregate", func="avg", field="days"),
    "참여 기간 합": query(block("has_skill", tech=any_of(v(K8S))), shape="aggregate", func="sum", field="days"),

    # "또는" 묶음 (#142). 번호가 같은 블록끼리 OR, 나머지는 AND
    "또는: 역할이나 기술": query(grouped(1, part(role=any_of(v(PM)))), grouped(1, part(tech=all_of(v(JAVA))))),
    "또는: 고객사이면서 (역할이나 기술)": query(part(client=any_of(v(SKT))), grouped(1, part(role=any_of(v(PM)))),
                                   grouped(1, part(tech=all_of(v(JAVA))))),
    "또는: 고객사나 도메인 + 세기": query(grouped(2, part(client=any_of(v(SK_INNO)))), grouped(2, part(domain=any_of(v(PUBLIC)))),
                                 shape="count"),
    "또는: 묶음 둘": query(grouped(1, part(client=any_of(v(SKT)))), grouped(1, part(domain=any_of(v(PUBLIC)))),
                       grouped(2, part(role=any_of(v(PM)))), grouped(2, block("has_skill", tech=any_of(v(REDIS))))),
    "또는: NOT이 든 묶음": query(grouped(1, part(role=any_of(v(PM)))), grouped(1, {**part(tech=all_of(v(JAVA))), "negate": True})),
    "또는: 혼자인 번호는 AND": query(part(client=any_of(v(SKT))), grouped(3, part(tech=all_of(v(K8S))))),

    # 두 경험 비교 (#129). left가 right보다 큰 사람, right 이력이 없으면 0
    "비교: PM 프로젝트가 PL보다 많은 (T08)": query(compare("count", left=dict(role=any_of(v(PM))), right=dict(role=any_of(v(PL))))),
    "비교: Python 프로젝트가 Java보다 많은 (T09)": query(compare("count", left=dict(tech=all_of(v(PYTHON))),
                                                         right=dict(tech=all_of(v(JAVA))))),
    "비교: PL 기간이 개발자보다 긴 (T10)": query(compare("days", left=dict(role=any_of(v(PL))), right=dict(role=any_of(v(DEVELOPER))))),
    "비교: 통신 기간이 금융보다 긴 (T23, 입사 전 포함)": query(compare("days", left=dict(domain=any_of(v("D0001"))),
                                                              right=dict(domain=any_of(v("D0007", "D0008"))))),
    "비교: 최근 3년 안에서": query(compare("count", left=dict(tech=all_of(v(PYTHON)), period={"kind": "recent_years", "value": 3}),
                                    right=dict(tech=all_of(v(JAVA)), period={"kind": "recent_years", "value": 3}))),
    "비교: 사업끼리 (입사 전 없음)": query(compare("days", left=dict(program=v("B0003")), right=dict(program=v("B0011")))),
    "비교: 같은 고객사 안에서 역할": query(compare("days", left=dict(client=any_of(v(SKT)), role=any_of(v(PM))),
                                         right=dict(client=any_of(v(SKT)), role=any_of(v(DEVELOPER))))),
    "비교: NOT (많지 않은)": query({**compare("count", left=dict(role=any_of(v(PM))), right=dict(role=any_of(v(PL)))), "negate": True}),
    "비교 + 다른 블록 + 세기": query(part(client=any_of(v(SKT))),
                              compare("days", left=dict(tech=all_of(v(PYTHON))), right=dict(tech=all_of(v(JAVA)))), shape="count"),
    "비교 + 재는 블록 순위 (D71)": query(part(tech=all_of(v(PYTHON))),
                                  compare("count", left=dict(tech=all_of(v(PYTHON))), right=dict(tech=all_of(v(JAVA)))),
                                  shape="top_n", n=3, by="days"),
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


def test_or_group_joins_with_or():
    """번호가 같은 블록은 OR 한 덩어리가 되어 나머지 블록과 AND로 묶인다."""
    cypher, _ = build_cypher(CASES["또는: 고객사이면서 (역할이나 기술)"])
    where = cypher.split("WHERE ", 1)[1].split("\nRETURN")[0]
    parts = where.split("\n  AND ")
    assert len(parts) == 2 and " OR " not in parts[0] and parts[1].count(") OR (") == 1


def test_or_group_alone_is_and():
    """번호가 같은 블록이 하나뿐이면 묶음 없이 AND."""
    alone, _ = build_cypher(CASES["또는: 혼자인 번호는 AND"])
    plain, _ = build_cypher(CASES["블록 둘 (다른 프로젝트여도 됨)"])
    assert alone == plain


def test_or_group_keeps_negate_inside():
    cypher, _ = build_cypher(CASES["또는: NOT이 든 묶음"])
    assert ") OR NOT (" in cypher


def test_and_blocks_leave_out_or_groups():
    blocks = CASES["또는: 고객사이면서 (역할이나 기술)"]["blocks"]
    assert build.and_blocks(blocks) == blocks[:1]
    assert build.and_blocks(CASES["또는: 혼자인 번호는 AND"]["blocks"]) == CASES["또는: 혼자인 번호는 AND"]["blocks"]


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


def test_no_blocks_means_everyone():
    cypher, params = build_cypher(query(shape="count"))
    assert cypher == "MATCH (p:Person)\nRETURN count(p) AS count" and params == {}


def test_group_keys_from_pre_hire_never_null():
    """입사 전 이력에서 꺼낸 도메인이 빈 값이면 key가 null인 줄로 세지 않는다 (사내 쪽은 MATCH로 저절로 빠진다)."""
    cypher, _ = build_cypher(query(part(role=any_of(v(DEVELOPER))), shape="group_count", by="domain"))
    assert "WITH r.domain_id AS key WHERE key IS NOT NULL" in cypher


def test_years_and_count_built_once():
    cypher, params = build_cypher(query(part(client=any_of(v(SKT)), min_count=2, min_years=1, max_years=5)))
    assert cypher.count("reduce(n = 0") == 1
    assert len(params) == 6  # SKT(사내), SKT(입사 전), min_count, min_years, max_years, today. 입사 전 조건은 한 번만


SKT_ANY = any_of(v(SKT))
BAD_QUERIES = {
    "조건 블록 결과가 아님": None,
    "blocks 없음": {"answer_shape": {"type": "find"}},
    "blocks가 목록이 아님": {"blocks": {}, "answer_shape": {"type": "find"}},
    "answer_shape 없음": {"blocks": []},
    "결과 형태 type 없음": query(shape=None),
    "모르는 결과 형태": query(shape="median"),
    "조건 없는 사람 찾기": query(),
    "참여 블록이 빈 사람 찾기": query(part()),
    "기간이 빈 사람 찾기": query(part(period={"kind": "range"})),
    "입사 기준만 있는 사람 찾기": query(block("hire_period", basis="career")),
    "한쪽이 빈 또는 묶음": query(part(client=any_of(v(SKT)), or_group=1), part(or_group=1)),
    "group_count by 없음": query(part(client=SKT_ANY), shape="group_count"),
    "group_count 모르는 by": query(part(client=SKT_ANY), shape="group_count", by="team"),
    "top_n 모르는 by": query(part(client=SKT_ANY), shape="top_n", n=3, by="salary"),
    "aggregate 모르는 func": query(part(client=SKT_ANY), shape="aggregate", func="max", field="days"),
    "블록이 dict가 아님": query("participation"),
    "모르는 블록 종류": query(block("team")),
    "type이 문자열이 아님": query(block(["participation"])),
    "기간 kind 없음": query(part(client=SKT_ANY, period={"from": "2020-01-01"})),
    "기간 모르는 kind": query(part(client=SKT_ANY, period={"kind": "since"})),
    "기간 from이 연도만": query(part(client=SKT_ANY, period={"kind": "range", "from": "2024"})),
    "기간 to가 말": query(part(client=SKT_ANY, period={"kind": "range", "to": "작년"})),
    "기간 from이 월까지만": query(part(client=SKT_ANY, period={"kind": "range", "from": "2024-01"})),
    "기간 없는 날짜": query(part(client=SKT_ANY, period={"kind": "range", "from": "2024-02-30"})),
    "기간 주 단위 날짜": query(part(client=SKT_ANY, period={"kind": "range", "from": "2024-W01-1"})),
    "기간 from이 숫자": query(part(client=SKT_ANY, period={"kind": "range", "from": 2024})),
    "입사 기간 from이 연도만": query(block("hire_period", period={"kind": "range", "from": "2020"})),
    "입사 전 기간 to가 말": query(block("pre_hire", client=SKT_ANY, period={"kind": "range", "to": "작년"})),
    "current에 다른 칸": query(part(client=SKT_ANY, period={"kind": "current", "value": 1})),
    "입사 전 이력 current": query(block("pre_hire", client=SKT_ANY, period={"kind": "current"})),
    "입사 시기 current": query(block("hire_period", period={"kind": "current"})),
    "recent_years value 없음": query(part(client=SKT_ANY, period={"kind": "recent_years"})),
    "recent_years value 0": query(part(client=SKT_ANY, period={"kind": "recent_years", "value": 0})),
    "모르는 숙련도": query(block("has_skill", tech=any_of(v(JAVA)), min_proficiency="최상")),
    "모르는 입사 기준": query(block("hire_period", basis="birth", min_years=1)),
    "함께 일함 상대 없음": query(block("worked_with", min_shared_projects=2)),
    "사업 전 단계 사업 없음": query(block("program_all_stages")),
    "사람 블록 사람 없음": query(block("person")),
    "빈 값 목록": query(part(client=any_of())),
    "values 없음": query(part(client={"match": "any"})),
    "모르는 match": query(part(client={"match": "some", "values": [v(SKT)]})),
    "값 목록 자리에 값 하나": query(part(client=v(SKT))),
    "값 자리에 문자열": query(part(project="P0815")),
    "값 목록 안에 문자열": query(part(client={"match": "any", "values": [SKT]})),
    "숫자 칸에 문자열": query(part(client=SKT_ANY, min_count="3")),
    "숫자 칸에 음수": query(part(client=SKT_ANY, min_years=-1)),
    "숫자 칸에 True": query(part(client=SKT_ANY, min_count=True)),
    "negate가 문자열": query({**part(client=SKT_ANY), "negate": "false"}),
    "negate가 숫자": query({**part(client=SKT_ANY), "negate": 0}),
    "숫자 칸에 nan": query(part(client=SKT_ANY, min_years=float("nan"))),
    "숫자 칸에 inf": query(part(client=SKT_ANY, min_count=float("inf"))),
    "recent_years value inf": query(part(client=SKT_ANY, period={"kind": "recent_years", "value": float("inf")})),
    "recent_years 100년 넘음": query(part(client=SKT_ANY, period={"kind": "recent_years", "value": 101})),
    "연수 100년 넘음": query(part(client=SKT_ANY, min_years=101)),
    "입사 연수 100년 넘음": query(block("hire_period", min_years=1e9)),
    "top_n n 1000 넘음": query(part(client=SKT_ANY), shape="top_n", n=1001),
    "codes가 문자열": query(part(client=any_of({**v(SKT), "codes": "C0001"}))),
    "codes 안에 숫자": query(part(client=any_of({**v(SKT), "codes": [1]}))),
    "codes 안에 빈 문자열": query(part(project={**v("P0815"), "codes": [""]})),
    "연수 범위 거꾸로": query(part(client=SKT_ANY, min_years=5, max_years=1)),
    "입사 연수 범위 거꾸로": query(block("hire_period", min_years=10, max_years=3)),
    "프로젝트 수 범위 거꾸로": query(block("has_skill", tech=any_of(v(JAVA)), min_project_count=5, max_project_count=2)),
    "숙련도 범위 거꾸로": query(block("has_skill", tech=any_of(v(JAVA)), min_proficiency="상", max_proficiency="하")),
    "기간 범위 거꾸로": query(part(client=SKT_ANY, period={"kind": "range", "from": "2023-01-01", "to": "2020-12-31"})),
    "입사 전 기간 범위 거꾸로": query(block("pre_hire", client=SKT_ANY,
                                           period={"kind": "range", "from": "2023-01-01", "to": "2020-12-31"})),
    "함께 일함 고객사 확정 안 됨": query(block("worked_with", person=v("V0001"),
                                             client=any_of({**v("C0007"), "status": "candidates"}))),
    "함께 일함 역할 칸": query(block("worked_with", person=v("V0001"), role=any_of(v(PM)))),
    "or_group 0": query(grouped(0, part(client=SKT_ANY)), grouped(0, part(role=any_of(v(PM))))),
    "or_group 문자열": query(grouped("1", part(client=SKT_ANY)), grouped("1", part(role=any_of(v(PM))))),
    "or_group True": query(grouped(True, part(client=SKT_ANY))),
    "or_group 소수": query(grouped(1.0, part(client=SKT_ANY))),
    "또는 묶음 + top_n": query(grouped(1, part(role=any_of(v(PM)))), grouped(1, part(tech=all_of(v(JAVA)))),
                           shape="top_n", n=3, by="days"),
    "또는 묶음 + group_count": query(grouped(1, part(role=any_of(v(PM)))), grouped(1, part(tech=all_of(v(JAVA)))),
                                 shape="group_count", by="client"),
    "또는 묶음 + aggregate": query(grouped(1, part(role=any_of(v(PM)))), grouped(1, part(tech=all_of(v(JAVA)))),
                               shape="aggregate", func="avg", field="days"),
    "비교 right 없음": query({k: v for k, v in compare("days", dict(role=any_of(v(PM))), {}).items() if k != "right"}),
    "비교 left 빈 칸": query(compare("days", {}, dict(role=any_of(v(PL))))),
    "비교 left 값이 다 null": query(compare("days", dict(role=None), dict(role=any_of(v(PL))))),
    "비교 쪽이 목록": query(compare("days", [dict(role=any_of(v(PM)))], dict(role=any_of(v(PL))))),
    "비교 metric 모름": query(compare("years", dict(role=any_of(v(PM))), dict(role=any_of(v(PL))))),
    "비교 쪽에 min_years": query(compare("days", dict(role=any_of(v(PM)), min_years=3), dict(role=any_of(v(PL))))),
    "비교 쪽에 type": query(compare("days", dict(type="participation", role=any_of(v(PM))), dict(role=any_of(v(PL))))),
    "비교 쪽 확정 안 된 값": query(compare("days", dict(role=any_of({**v(PM), "status": "candidates"})),
                                        dict(role=any_of(v(PL))))),
    "비교 쪽 기간 날짜 없음": query(compare("days", dict(role=any_of(v(PM)), period={"kind": "range"}),
                                         dict(role=any_of(v(PL))))),
    "비교 쪽 기간 거꾸로": query(compare("days", dict(role=any_of(v(PM)), period={"kind": "range", "from": "2023-01-01",
                                                                                   "to": "2020-12-31"}),
                                      dict(role=any_of(v(PL))))),
}


def test_compare_left_greater_than_right():
    """두 쪽 크기를 같은 식으로 재서 > 로 비교한다. 같으면 빠지고, 이력이 없는 쪽은 0."""
    cypher, params = build_cypher(CASES["비교: PL 기간이 개발자보다 긴 (T10)"])
    assert cypher.count("reduce(n = 0") == 2 and " > " in cypher
    assert [params[k] for k in params if params[k] in (["R0003"], ["R0013"])] == [["R0003"], ["R0003"], ["R0013"], ["R0013"]]
    cypher, _ = build_cypher(CASES["비교: PM 프로젝트가 PL보다 많은 (T08)"])
    assert cypher.count("RETURN DISTINCT pj.id") == 2 and "reduce(n = 0" not in cypher


def test_compare_is_not_measured():
    """순위, 항목별 세기는 맨 앞 참여 블록을 잰다. 비교 블록은 재는 기준이 아니다 (D71)."""
    q = CASES["비교 + 재는 블록 순위 (D71)"]
    assert build.anchor(q) is q["blocks"][0]
    assert build.anchor(query(*q["blocks"][1:])) is None


def test_measured_anchor_takes_pre_hire_only_people():
    """순위, 항목별 세기, 평균의 기준 참여 블록은 입사 전 이력만 있어도 맞는다 (#150). 일반 검색과 나머지 블록은 사내 이력."""
    pre_only = "EXISTS { MATCH (p)-[r:PRE_HIRE_SERVED]->(c:Client)"
    cypher, _ = build_cypher(CASES["입사 전에만 쓴 기술도 순위 후보"])
    where = cypher[cypher.index("WHERE"):cypher.index("WITH")]
    assert f"OR {pre_only}" in where
    cypher, _ = build_cypher(CASES["일반 검색은 사내 이력만"])
    assert pre_only not in cypher
    cypher, _ = build_cypher(query(part(tech=all_of(v(JAVA))), part(tech=all_of(v("S0096"))), shape="top_n", n=3, by="days"))
    where = cypher[cypher.index("WHERE"):cypher.index("WITH")]
    assert where.count(f"OR {pre_only}") == 1  # 맨 앞 블록만
    cypher, _ = build_cypher(query(part(program=v("B0011")), shape="top_n", n=3, by="days"))
    assert pre_only not in cypher  # 사업 조건은 입사 전 이력에 걸 수 없다
    cypher, _ = build_cypher(CASES["협업 횟수 순위의 참여 블록은 사내 이력만"])
    assert pre_only not in cypher  # 함께 일함 선을 재니 참여 블록은 거르기만 한다


def test_measured_days_takes_only_started_pre_hire():
    """기간을 재는 질문(기간 순위, 평균)은 시작한 입사 전 이력이 있어야 그것만으로 후보가 된다.
    시작일이 없는 입사 전 이력만 있는 사람이 0일로 끼지 않게. 횟수 순위, 항목별 세기는 시작 안 한 이력도 센다."""
    def pre_only(cypher):
        i = cypher.index("OR EXISTS { MATCH (p)-[r:PRE_HIRE_SERVED]->(c:Client)")
        return cypher[i:cypher.index("}", i)]

    started = "r.start <= date($today)"
    for name in ("입사 전에만 쓴 기술도 순위 후보", "입사 전에만 쓴 기술도 평균"):
        assert started in pre_only(build_cypher(CASES[name])[0])
    for q in (CASES["입사 전에만 쓴 기술도 역할별 세기"], query(part(tech=all_of(v("S0096"))), shape="top_n", n=3)):
        assert started not in pre_only(build_cypher(q)[0])


def test_worked_with_place_counts_shared_projects_there():
    """"OO님이랑 하이닉스에서 같이 일한"(#144): 같이 한 프로젝트(w.project_ids) 중 하이닉스 프로젝트가 하나 이상.
    곳이 없으면 지금처럼 선의 shared_project_count를 그대로 본다."""
    cypher, params = build_cypher(CASES["함께 일함 + 고객사 (하이닉스에서 같이)"])
    assert ("size(COLLECT { MATCH (p)-[r:PARTICIPATED_IN]->(pj:Project) WHERE pj.id IN w.project_ids "
            "AND EXISTS { (pj)-[:FOR_CLIENT]->") in cypher and "RETURN DISTINCT pj.id" in cypher
    assert ["C0007"] in params.values()
    cypher, _ = build_cypher(CASES["함께 일함 + 고객사 2번 이상"])
    assert "w.shared_project_count" not in cypher
    cypher, _ = build_cypher(CASES["함께 일함 3번 이상"])
    assert "w.shared_project_count >= " in cypher and "pj.id IN w.project_ids" not in cypher
    cypher, _ = build_cypher(CASES["고객사에서 같이 제일 많이 한 3명"])
    assert cypher.count("pj.id IN w.project_ids") == 2  # 거르기와 순위 모두 그 고객사 프로젝트만


def test_worked_with_tech_is_on_searched_persons_shared_project():
    """"박서준이랑 자바 프로젝트 같이 한"(#144): 같이 한 프로젝트 중 찾는 사람이 자바를 쓴 프로젝트가 하나 이상.
    기술은 찾는 사람의 참여 선(r)에 있어서 선부터 잇는다."""
    cypher, params = build_cypher(query(block("worked_with", person=v("V0001"), tech=all_of(v("T0001")))))
    assert "MATCH (p)-[r:PARTICIPATED_IN]->(pj:Project) WHERE pj.id IN w.project_ids AND " in cypher
    assert "r.tech_ids" in cypher and ["T0001"] in params.values()


def test_worked_with_place_needs_overlapping_lines():
    """같이 일한 곳은 찾는 사람의 선(r)이 상대의 같은 프로젝트 선(r2)과 기간이 겹쳐야 센다 (#161).
    같은 프로젝트에 다시 투입된 기간에 쓴 기술은 같이 한 게 아니다. 곳이 없으면 적재된 선의 횟수를 그대로 본다."""
    overlapping = ("EXISTS { MATCH (o)-[r2:PARTICIPATED_IN]->(pj) WHERE r.start <= r.end AND r2.start <= r2.end "
                   "AND r.start <= r2.end AND r2.start <= r.end }")  # 날짜가 거꾸로 된 선은 겹친 게 아니다
    cypher, _ = build_cypher(query(block("worked_with", person=v("V0001"), tech=all_of(v("T0001")))))
    assert f"AND {overlapping} RETURN DISTINCT pj.id" in cypher
    cypher, _ = build_cypher(CASES["고객사에서 같이 제일 많이 한 3명"])
    assert cypher.count(overlapping) == 2  # 거르기와 순위 모두
    cypher, _ = build_cypher(CASES["함께 일함 3번 이상"])
    assert "r2:PARTICIPATED_IN" not in cypher



def test_worked_with_group_count_counts_shared_rows():
    """"홍길동이랑 공공에서 같이 일한 사람 고객사별"(#162): 그 사람 전체 이력이 아니라 같이 한 공공 프로젝트에서,
    상대와 기간이 겹친 참여 줄만 센다. 같이 한 프로젝트는 사내라 입사 전 이력은 없다. 곳이 없어도 같이 한 프로젝트에서."""
    for name in ("같이 일한 곳 + 고객사별 (같이 한 프로젝트에서)", "함께 일함 + 역할별 (곳 없어도 같이 한 프로젝트에서)"):
        cypher, _ = build_cypher(CASES[name])
        counted = cypher[cypher.index("CALL (p)"):]
        assert "pj.id IN w.project_ids AND EXISTS { MATCH (o)-[r2:PARTICIPATED_IN]->(pj)" in counted
        assert "PRE_HIRE_SERVED" not in counted
    cypher, _ = build_cypher(CASES["같이 일한 곳 + 고객사별 (같이 한 프로젝트에서)"])
    assert "IN_DOMAIN" in cypher[cypher.index("CALL (p)"):]  # 같이 일한 곳(공공) 조건도 센 줄에
    # 상대는 최소 횟수까지 채운 사람만 (같이 한 수를 세는 조건이 센 줄 안에)
    cypher, params = build_cypher(CASES["후보 둘 + 최소 2번 + 고객사별 (채운 상대와 한 것만)"])
    assert "w.shared_project_count >= $" in cypher[cypher.index("CALL (p)"):]
    # 같이 일한 곳의 기술로 묶으면 그 기술만 보여 준다
    cypher, params = build_cypher(CASES["자바나 파이썬으로 같이 일한 사람 기술별 (그 두 기술만)"])
    assert "AS key WITH key WHERE key IN $" in cypher and [JAVA, PYTHON] in params.values()
    cypher, _ = build_cypher(CASES["함께 일함 + 입사 전 이력 + 역할별 (전체 이력)"])
    counted = cypher[cypher.index("CALL (p)"):]
    assert "PRE_HIRE_SERVED" in counted and "WORKED_WITH" not in counted


def test_worked_with_ranking_measures_whole_history():
    """"홍길동이랑 같이 일한 사람 중 프로젝트 제일 많이 한 3명"은 같이 일한 사람 중에서 전체 프로젝트 수로 매긴다.
    같이 한 수로 매기는 건 by: shared_project_count (#162)."""
    cypher, _ = build_cypher(CASES["같이 일한 사람 중 프로젝트 제일 많이 한 3명 (전체 이력)"])
    assert cypher.count("WORKED_WITH") == 1 and "PRE_HIRE_SERVED" in cypher[cypher.index("WITH"):]


@pytest.mark.parametrize("name, expected", [
    ("두 사업 모두 같이 일한 사람 사업별 (두 사업 다)", ["B0036", "B0037"]),
    ("입사 전 이력 + 같이 일한 곳 + 사업별 (같이 한 곳의 사업만)", ["B0005", "B0006"]),
])
def test_worked_with_group_count_groups(run_cypher, name, expected):
    """정답 계산도 같은 방식으로 집계 범위를 정하므로 묶인 사업 코드를 직접 확인한다 (#162).
    두 블록이면 블록 순서와 상관없이 두 사업 다, 입사 전 이력이 있어도 같이 일한 곳(D0001)의 사업만."""
    query = CASES[name]
    for blocks in (query["blocks"], query["blocks"][::-1]):
        got = run_cypher(*build_cypher({**query, "blocks": blocks}, today=AS_OF))
        assert sorted(g["group_id"] for g in got) == expected


@pytest.mark.parametrize("name", BAD_QUERIES)
def test_bad_input_is_value_error(name):
    """잘못된 입력은 KeyError, TypeError로 새지 않고 모두 ValueError로 멈춘다."""
    with pytest.raises(ValueError):
        build_cypher(BAD_QUERIES[name])


@pytest.mark.parametrize("q", [
    query(shape="count"),
    query(shape="top_n", n=3),
    query(part(), shape="group_count", by="role"),
    query(part(negate=True)),
    query(block("pre_hire")),
    query(part(period={"kind": "current"})),
    query(part(), block("has_skill", tech=any_of(v(JAVA)))),
    query(part(client=SKT_ANY, or_group=1), block("has_skill", tech=any_of(v(JAVA)), or_group=1)),
], ids=["전체 몇 명", "제일 많이 한 3명", "역할별 인원", "이력 없는 사람", "입사 전 이력 있는 사람", "지금 투입된 사람", "다른 블록이 조건", "또는 묶음"])
def test_answerable_without_narrowing(q):
    """조건 없는 사람 찾기만 막는다 (#209). 답이 정해지는 질문과 부정, 하나라도 조건이 있는 질문은 그대로 검색한다."""
    assert build_cypher(q)[0].startswith("MATCH (p:Person)")


@pytest.mark.parametrize("q", [
    query(part(client=SKT_ANY, min_years=3, max_years=3)),
    query(block("has_skill", tech=any_of(v(JAVA)), min_proficiency="중", max_proficiency="중")),
    query(part(client=SKT_ANY, period={"kind": "range", "from": "2020-01-01", "to": "2020-01-01"})),
], ids=["연수 같음", "숙련도 같음", "기간 하루"])
def test_same_bounds_allowed(q):
    """아래와 위가 같은 범위는 거꾸로 된 범위가 아니다."""
    build_cypher(q)


@pytest.mark.parametrize("block_type, field, anyone, some", [
    ("participation", "min_count", 1, 2),
    ("participation", "min_years", 0, 1),
    ("has_skill", "min_project_count", 1, 2),
    ("hire_period", "min_years", 0, 1),
])
def test_limit_everyone_meets_is_not_a_condition(block_type, field, anyone, some):
    """이력이 하나라도 있으면 맞는 값만 있으면 조건이 없는 것과 같다 (#209)."""
    with pytest.raises(ValueError, match="조건이 없는"):
        build_cypher(query(block(block_type, **{field: anyone})))
    build_cypher(query(block(block_type, **{field: some})))
    build_cypher(query(block(block_type, **{field: anyone}), part(client=SKT_ANY)))


def test_current_is_on_the_base_date():
    """진행 중: 시작일 ≤ 기준일 < 종료일. 기준일은 $today라 넘긴 날 기준이다."""
    cypher, params = build_cypher(CASES["진행 중 참여자"], today=AS_OF)
    assert "r.start <= date($today)" in cypher and "(r.end IS NULL OR r.end > date($today))" in cypher
    assert params["today"] == AS_OF


def test_current_does_not_count_pre_hire():
    """진행 중은 사내 참여만. 프로젝트 수, 기간을 셀 때도 입사 전 이력 줄을 넣지 않는다."""
    for shape_fields in ({"shape": "count"}, {"shape": "top_n", "n": 3, "by": "project_count"}):
        for extra in ({"min_count": 2}, {"min_years": 1}):
            cypher, _ = build_cypher(query(part(period={"kind": "current"}, **extra), **shape_fields), today=AS_OF)
            assert "PRE_HIRE_SERVED" not in cypher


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


@pytest.fixture(scope="module")
def hire_dates_are_text(run_cypher):
    """공용 DB는 입사일이 'YYYYMMDD' 문자열로 들어가 있다. #31 재적재 때 날짜로 바꾼다."""
    return run_cypher("MATCH (p:Person) WHERE p.ax_start_year IS :: STRING RETURN count(p) > 0 AS text", {})[0]["text"]


AS_OF = "2026-12-01"  # n_data 기준일. 실행하는 날과 상관없이 같은 결과가 나오게 고정한다


@pytest.mark.needs_data  # tests/reference.py가 n_data를 읽는다
@pytest.mark.parametrize("name", CASES)
def test_same_as_reference(run_cypher, hire_dates_are_text, name):
    if hire_dates_are_text and any(b["type"] == "hire_period" for b in CASES[name]["blocks"]):
        pytest.skip("그래프의 입사일이 문자열이라 건너뜀 (#31 재적재 때 날짜로 수정)")
    got = run_cypher(*build_cypher(CASES[name], today=AS_OF))
    expected = reference.answer(CASES[name], today=AS_OF)
    if CASES[name]["answer_shape"]["type"] == "aggregate":  # 평균은 소수 계산 순서에 따라 끝자리가 다를 수 있다
        assert len(got) == 1 and got[0] == pytest.approx(expected[0])
    else:
        assert got == expected


# ---------------------------------------------------------------- 날짜 규칙 (지금 데이터와 무관하게)
#
# 그래프 대신 값을 직접 넣어 Neo4j에서 계산하고, 같은 규칙의 Python 계산과 비교한다.
# 종료일 없음 = 진행 중(오늘까지), 시작일 없음 = 기간을 모름, 둘 다 없음(개월 수만) = 날짜 조건에 안 맞음.
# 종료 예정일이 오늘 뒤면 기간 겹침은 예정일까지, 기간 합은 오늘까지.

TODAY = date.today()
NOW = {"today": TODAY.isoformat()}  # build의 $today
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
    "종료 예정 (오늘 뒤)": {"start": TODAY - timedelta(days=100), "end": TODAY + timedelta(days=400)},
    "아직 시작 안 함": {"start": TODAY + timedelta(days=10), "end": TODAY + timedelta(days=400)},
}
PERIODS = {
    "최근 3년": {"kind": "recent_years", "value": 3},
    "~부터": {"kind": "range", "from": "2022-01-01"},
    "~까지": {"kind": "range", "to": "2020-12-31"},
    "범위": {"kind": "range", "from": "2020-01-01", "to": "2020-12-31"},
    "내년부터": {"kind": "range", "from": (TODAY + timedelta(days=200)).isoformat()},
}


@pytest.mark.parametrize("row", ROWS)
@pytest.mark.parametrize("period", PERIODS)
def test_period_rule_with_missing_dates(run_cypher, row, period):
    params = build.Params()
    conditions = build.period_conditions(PERIODS[period], params)
    got = run_cypher(f"WITH $row AS r RETURN coalesce({' AND '.join(conditions)}, false) AS ok",
                     {**params.values, **NOW, "row": ROWS[row]})
    assert got[0]["ok"] == reference.period_ok(PERIODS[period], ROWS[row])


def test_ongoing_row_counts_until_today(run_cypher):
    start = TODAY - timedelta(days=99)
    got = run_cypher(f"WITH $row AS r RETURN {build.merged_days(f'[{build.SPAN}]')} AS days",
                     {**NOW, "row": {"start": start, "end": None}})
    assert got[0]["days"] == 100


def test_planned_row_counts_until_today(run_cypher):
    """종료 예정일이 오늘 뒤여도 기간 합은 오늘까지만 센다."""
    row = {"start": TODAY - timedelta(days=99), "end": TODAY + timedelta(days=300)}
    got = run_cypher(f"WITH $row AS r RETURN {build.merged_days(f'[{build.SPAN}]')} AS days", {**NOW, "row": row})
    assert got[0]["days"] == 100 == reference.merged_days(reference.spans([row]))


def test_not_started_row_left_out_of_total(run_cypher):
    """아직 시작하지 않은 예정 이력은 기간 합에 넣지 않는다."""
    row = {"start": TODAY + timedelta(days=10), "end": TODAY + timedelta(days=300)}
    got = run_cypher(f"WITH $row AS r RETURN {build.STARTED} AS counted", {**NOW, "row": row})
    assert got[0]["counted"] is False and reference.spans([row]) == []


@pytest.mark.parametrize("negate", [False, True])
def test_unknown_hire_date(run_cypher, negate):
    """입사일을 모르면 '입사 15년 이상'에 들지 않고, NOT('15년 이상 제외')이면 남는다."""
    b = {**block("hire_period", min_years=15), "negate": negate}
    params = build.Params()
    condition = build.block_condition(b, params)
    got = run_cypher(f"WITH {{ax_start_year: null, start_year: null}} AS p RETURN coalesce({condition}, false) AS ok",
                     {**params.values, **NOW})
    assert got[0]["ok"] == negate


@pytest.mark.parametrize("years", [1, 3, 15, 0.5, 1.5, 2.25])
def test_years_ago_rule(run_cypher, years):
    """N년 전: 달력 기준, 소수 연수는 개월로 (1.5년 = 18개월)."""
    params = build.Params()
    got = run_cypher(f"RETURN {build.ago(years, params)} AS day", {**params.values, **NOW})
    assert got[0]["day"].to_native() == reference.years_ago(years)


@pytest.mark.parametrize("func", ["avg", "sum"])
def test_aggregate_nobody_is_null(run_cypher, func):
    """대상이 없으면 평균, 합 모두 value가 null인 한 줄 (sum은 그냥 두면 0이 나온다)."""
    got = run_cypher(*build_cypher(query(part(client=any_of(v("__NO_CLIENT"))), shape="aggregate", func=func, field="days")))
    assert got == [{"value": None, "people": 0}]


def test_top_n_tie_without_latest_goes_last(run_cypher):
    """값이 같으면 최근에 한 사람 먼저, 기간을 아는 이력이 없는 사람(latest 없음)은 동점 중 맨 뒤."""
    rows = [{"id": "V3", "value": 2, "latest": None},
            {"id": "V1", "value": 2, "latest": D("2020-01-01")},
            {"id": "V2", "value": 2, "latest": D("2023-01-01")},
            {"id": "V0", "value": 1, "latest": D("2025-01-01")},
            {"id": "V4", "value": 2, "latest": None}]
    got = run_cypher(f"UNWIND $rows AS x WITH x.id AS person_id, x.value AS value, x.latest AS latest "
                     f"RETURN person_id AS id ORDER BY {build.TOP_ORDER}", {"rows": rows})
    expected = sorted(rows, key=lambda x: (-x["value"], -(x["latest"].toordinal() if x["latest"] else 0), x["id"]))
    assert [r["id"] for r in got] == [r["id"] for r in expected] == ["V2", "V1", "V3", "V4", "V0"]


def test_current_matches_dates_on_graph(run_cypher):
    """진행 중 참여자 수가 기준일에 걸친 사내 참여가 있는 사람 수와 같다 (n_data 없이 그래프만으로 확인)."""
    got = run_cypher(*build_cypher(CASES["진행 중 참여자"], today=AS_OF))
    people = run_cypher("MATCH (p:Person)-[r:PARTICIPATED_IN]->() "
                        "WHERE r.start <= date($day) AND (r.end IS NULL OR r.end > date($day)) "
                        "RETURN count(DISTINCT p) AS n", {"day": AS_OF})[0]["n"]
    assert got == [{"count": people}]


def test_worked_with_place_keeps_scope_with_zero_minimum():
    """최소 횟수 0이어도 같이 일한 곳 조건은 빠지지 않는다 (그 곳 프로젝트 하나 이상). 곳이 없으면 0은 그대로 (#144)."""
    cypher, params = build_cypher(query(block("worked_with", person=v("V0001"), client=any_of(v("C0007")), min_shared_projects=0)))
    assert "pj.id IN w.project_ids" in cypher and ") >= 1" in cypher and 0 not in params.values()
    cypher, params = build_cypher(query(block("worked_with", person=v("V0001"), min_shared_projects=0)))
    assert "w.shared_project_count >= " in cypher and 0 in params.values()
