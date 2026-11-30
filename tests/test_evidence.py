"""검색 결과의 근거 경로 (이슈 #42)."""
import pytest

from cypher_conversion.build import build_cypher
from cypher_conversion.evidence import evidence_queries
from tests.test_cypher import CASES, any_of, block, part, query, v
from text2cypher.guard import check_cypher

SKT = "C0001"


@pytest.mark.parametrize("name", CASES)
def test_queries_are_read_only_with_params(name):
    """근거 쿼리도 안전장치를 통과한다 (읽기만, 코드는 파라미터로)."""
    cyphers, params = evidence_queries(CASES[name], ["V0001"])
    for cypher in cyphers:
        assert "$ids" in cypher
        check_cypher(cypher, params)


def test_person_and_hire_blocks_have_no_path():
    cyphers, _ = evidence_queries(query(block("person", person=v("V0001")), block("hire_period", min_years=3)), ["V0001"])
    assert cyphers == []


def test_participation_shows_project_surroundings():
    cyphers, _ = evidence_queries(query(part(client=any_of(v(SKT)))), ["V0001"])
    assert len(cyphers) == 1 and "FOR_CLIENT|IN_DOMAIN|IN_PROGRAM" in cyphers[0]


def test_counted_participation_adds_pre_hire():
    """기간, 횟수를 셀 때는 입사 전 이력도 세므로 근거에 넣는다."""
    cyphers, _ = evidence_queries(query(part(client=any_of(v(SKT)), min_years=3)), ["V0001"])
    assert len(cyphers) == 2 and "PRE_HIRE_SERVED" in cyphers[1]


# ---------------------------------------------------------------- Neo4j에서 실행

@pytest.fixture(scope="module")
def run_cypher():
    try:
        from cypher_conversion import run
        run.run_cypher("RETURN 1", {})
    except Exception as e:  # 접속 정보 없음, 서버 꺼짐
        pytest.skip(f"Neo4j에 접속할 수 없어 건너뜀: {type(e).__name__}")
    return run.run_cypher


@pytest.mark.parametrize("name", [n for n in CASES if CASES[n]["answer_shape"]["type"] in ("find", "top_n")])
def test_queries_run_for_answers(run_cypher, name):
    ids = [r["id"] for r in run_cypher(*build_cypher(CASES[name]))][:100]
    cyphers, params = evidence_queries(CASES[name], ids)
    for cypher in cyphers:
        run_cypher(cypher, params)
