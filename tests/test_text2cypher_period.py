"""Text2Cypher 기간 필터 파라미터 (#185). LLM은 가짜라 OpenAI를 부르지 않는다. 평가 세트는 안 돌린다."""
import pytest

from cypher_conversion.build import FILTER_IN_HOUSE
from text2cypher import answer as answer_module
from text2cypher.answer import answer
from text2cypher.prompt import SYSTEM_PROMPT, build_input
from tests.test_text2cypher_answer import FakeLLM, fake_run, llm


def v(*codes):
    return {"text": "신한은행", "codes": list(codes), "status": "confirmed", "method": "name"}


SHINHAN = {"type": "participation", "negate": False, "client": {"match": "any", "values": [v("C0100")]}}
READY = {
    "question": "신한은행 프로젝트 제일 많이 한 사람",
    "names": [],
    "blocks": [SHINHAN],
    "answer_shape": {"type": "top_n", "n": 1},
    "fallback": {"reason": "ORDER"},
}
WITH_PERIOD = ("MATCH (p:Person)-[r:PARTICIPATED_IN]->(pj:Project)-[:FOR_CLIENT]->(c:Client) WHERE c.id IN $b1_client_1 "
               "AND ($period_from IS NULL OR pj.start <= date($period_to)) "
               "RETURN p.id AS person_id, p.name AS person_name, count(DISTINCT pj) AS value ORDER BY value DESC")
WITHOUT_PERIOD = WITH_PERIOD.replace("AND ($period_from IS NULL OR pj.start <= date($period_to)) ", "")
ROWS = [{"person_id": "V0001", "person_name": "김민수", "value": 2}]


def test_build_input_adds_period_params_for_target():
    message, params = build_input(READY, today="2026-12-09")
    assert params["period_from"] is None and params["period_to"] is None
    assert "$period_from, $period_to" in message


@pytest.mark.parametrize("blocks", [
    [],  # 참여 조건 없음
    [{**SHINHAN, "negate": True}],
    [{**SHINHAN, "period": {"kind": "range", "from": "2018-01-01", "to": "2018-12-31"}}],  # 질문에 기간
])
def test_build_input_skips_period_params_otherwise(blocks):
    message, params = build_input({**READY, "blocks": blocks}, today="2026-12-09")
    assert "period_from" not in params and "$period_from" not in message


def test_prompt_example_same_as_block_condition():
    """블록 변환과 같은 식을 쓴다 (#184 FILTER_IN_HOUSE)."""
    assert FILTER_IN_HOUSE.format(since="$period_from", until="$period_to") in SYSTEM_PROMPT


def test_answer_keeps_parameterized_cypher(monkeypatch):
    fake_run(monkeypatch, (ROWS, False))
    out = answer(READY, today="2026-12-09", llm=llm(WITH_PERIOD))
    assert out["status"] == "ok" and out["period_unavailable"] is None


def test_answer_marks_not_parameterized_without_calling_llm_again(monkeypatch):
    fake_run(monkeypatch, (ROWS, False))
    fake = llm(WITHOUT_PERIOD)
    calls = []
    original = fake.create
    fake.create = lambda **kw: calls.append(kw) or original(**kw)
    out = answer(READY, today="2026-12-09", llm=fake)
    assert out["status"] == "ok" and out["period_unavailable"] == "not_parameterized"
    assert len(calls) == 1


def test_answer_gives_reason_for_non_target(monkeypatch):
    fake_run(monkeypatch, (ROWS, False))
    out = answer({**READY, "blocks": []}, today="2026-12-09", llm=llm(WITHOUT_PERIOD))
    assert out["period_unavailable"] == "no_history"


def test_answer_runs_with_null_period(monkeypatch):
    """처음 실행은 전체 기간(null)."""
    seen = []
    monkeypatch.setattr(answer_module, "run_checked", lambda c, p, timeout=None: seen.append(p) or (ROWS, False))
    answer(READY, today="2026-12-09", llm=llm(WITH_PERIOD))
    assert seen[0]["period_from"] is None and seen[0]["period_to"] is None
