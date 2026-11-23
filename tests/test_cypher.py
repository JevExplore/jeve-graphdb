"""조건 블록 → Cypher (이슈 #6).

- Neo4j 없이: 만든 Cypher와 파라미터 모양을 확인한다.
- Neo4j가 있으면: 실행 결과를 normalized 데이터로 직접 계산한 결과(tests/reference.py)와 비교한다.
  접속 정보(.env의 NEO4J_*)가 없거나 접속이 안 되면 건너뛴다.
"""
import pytest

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


def query(*blocks, shape="find"):
    return {"mode": "new", "blocks": list(blocks), "answer_shape": {"type": shape}, "fallback": None}


SKT, SK_INNO = "C0001", "C0009"
PM, PL = "R0001", "R0003"
JAVA, SPRING, K8S = "S0036", "S0041", "S0116"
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
    assert got == expected
