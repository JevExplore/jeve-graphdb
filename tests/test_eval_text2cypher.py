"""Text2Cypher 평가 스크립트 채점 (#157). LLM, Neo4j 없이 가짜로 돈다. 실제 평가는 scripts/eval_text2cypher.py."""
import json
from types import SimpleNamespace

import pytest
from neo4j.exceptions import Neo4jError

from scripts.eval_text2cypher import CASES, MAX_ROWS, run_case, score
from text2cypher.guard import CypherRejected

CASE = json.loads(CASES.read_text(encoding="utf-8"))["cases"][0]
WANT = CASE["expected"]["ids"]


class FakeLLM:
    def __init__(self, output):
        self.output = output
        self.responses = self

    def create(self, **kwargs):
        return SimpleNamespace(output_text=self.output, usage=None)


def llm(cypher="MATCH (p:Person) RETURN p.id AS person_id"):
    return FakeLLM(json.dumps({"cypher": cypher}))


def rows(ids):
    return [{"person_id": i, "person_name": "이름"} for i in ids]


def returning(result, cut=False):
    def run(cypher, params, max_rows):
        assert max_rows == MAX_ROWS  # 화면용 100줄에서 끊지 않는다
        if isinstance(result, Exception):
            raise result
        return result, cut
    return run


def test_same_ids_in_any_order_is_correct():
    assert score(CASE, rows(reversed(WANT))) == []


def test_extra_and_missing_ids_reported():
    problems = score(CASE, rows([*WANT[1:], "V9999"]))
    assert problems == ["정답에 없는 1개: ['V9999']", f"빠진 1개: ['{WANT[0]}']"]


def test_wrong_shape_is_wrong_even_with_right_ids():
    """서비스와 같은 결과 모양 검사. 칸 이름이 틀리면 id가 맞아도 오답이고, 목록 값이 와도 멈추지 않는다."""
    assert score(CASE, [{"id": i, "name": "이름"} for i in WANT])[0].startswith("결과 모양 오류")
    assert score(CASE, [{"person_id": WANT, "person_name": "이름"}])  # collect(p.id)


def test_run_case_scores_query_result():
    cypher, problems = run_case(CASE, "2026-12-01", llm=llm(), run=returning(rows(WANT)))
    assert cypher.startswith("MATCH") and problems == []


def test_run_case_reports_failures_instead_of_stopping():
    assert run_case(CASE, "2026-12-01", llm=FakeLLM("not json"), run=returning([]))[1][0].startswith("LLM 오류")
    assert run_case(CASE, "2026-12-01", llm=llm(), run=returning(CypherRejected("CREATE")))[1] == ["안전장치 차단: CREATE"]
    syntax = Neo4jError._hydrate_neo4j(code="Neo.ClientError.Statement.SyntaxError", message="x")
    assert run_case(CASE, "2026-12-01", llm=llm(), run=returning(syntax))[1] == [
        "쿼리 오류: Neo.ClientError.Statement.SyntaxError"]
    assert run_case(CASE, "2026-12-01", llm=llm(), run=returning(rows(WANT), cut=True))[1] == [f"{MAX_ROWS}줄에서 잘림"]


def test_run_case_stops_on_outage():
    """인증 실패 같은 장애는 케이스마다 오류로 적지 않고 멈춘다 (30개가 다 같은 오류로 찍히지 않게)."""
    unauthorized = Neo4jError._hydrate_neo4j(code="Neo.ClientError.Security.Unauthorized", message="x")
    with pytest.raises(Neo4jError):
        run_case(CASE, "2026-12-01", llm=llm(), run=returning(unauthorized))
