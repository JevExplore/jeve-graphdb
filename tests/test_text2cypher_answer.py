"""Text2Cypher 조회와 실패 처리 (이슈 #28).

LLM은 가짜 클라이언트로 바꿔 OpenAI를 부르지 않는다.
- Neo4j 없이: LLM 실패, 안전장치 차단, 실행 오류(가짜), 결과 모양 오류
- Neo4j가 있으면: 실제로 실행해 표 모양, 0명, 시간 초과를 본다
"""
import json
from types import SimpleNamespace

import openai
import pytest
from neo4j.exceptions import Neo4jError, ServiceUnavailable

from text2cypher import answer as answer_module
from text2cypher.answer import MESSAGES, answer
from text2cypher.guard import MAX_ROWS, TIMEOUT_SECONDS
from text2cypher.llm import LLM_TIMEOUT_SECONDS
from text2cypher.result import SHOW_ROWS

READY = {
    "question": "차혜인이랑 같이 일했던 사람들이 또 같이 일한 사람은?",
    "names": [{"field": "person", "text": "차혜인", "codes": ["V0152"]}],
    "blocks": [],
    "answer_shape": {"type": "find"},
    "fallback": {"reason": "PATH"},
}
TWO_HOPS = ("MATCH (x:Person) WHERE x.id IN $person1 "
            "MATCH (x)-[:WORKED_WITH]-(:Person)-[:WORKED_WITH]-(o:Person) WHERE o <> x "
            "RETURN DISTINCT o.id AS person_id, o.name AS person_name ORDER BY person_id")


class FakeLLM:
    """responses.create만 흉내 낸다. output은 돌려줄 글 또는 낼 예외."""

    def __init__(self, output):
        self.output = output
        self.sent = None
        self.responses = self

    def create(self, **kwargs):
        self.sent = kwargs
        if isinstance(self.output, Exception):
            raise self.output
        return SimpleNamespace(output_text=self.output, usage=None)


def llm(cypher):
    return FakeLLM(json.dumps({"cypher": cypher}))


def error(cls, text):
    e = cls.__new__(cls)
    Exception.__init__(e, text)
    return e


def fake_run(monkeypatch, result):
    def run(cypher, params, timeout=None):
        if isinstance(result, Exception):
            raise result
        return result
    monkeypatch.setattr(answer_module, "run_checked", run)


def test_prompt_sent_without_codes():
    fake = llm("CREATE (n)")
    answer(READY, llm=fake)
    assert "V0152" not in fake.sent["input"] and "$person1" in fake.sent["input"]


def test_llm_timeout():
    out = answer(READY, llm=FakeLLM(error(openai.APITimeoutError, "Request timed out.")))
    assert out["status"] == "failed" and out["reason"] == "llm_timeout"
    assert out["message"] == MESSAGES["llm_timeout"]


@pytest.mark.parametrize("output", ["코드가 아님", json.dumps({"query": "x"}), json.dumps(["x"])])
def test_llm_error(output):
    assert answer(READY, llm=FakeLLM(output))["reason"] == "llm_error"


def test_llm_time_limit():
    """LLM 제한과 실행 제한(전체 수 세기 포함)을 합쳐 약 14초 안."""
    assert LLM_TIMEOUT_SECONDS + TIMEOUT_SECONDS <= 14


def test_rejected_by_guard():
    out = answer(READY, llm=llm("MATCH (p:Person) DETACH DELETE p"))
    assert out["reason"] == "rejected" and out["cypher"].startswith("MATCH")


@pytest.mark.parametrize("code, reason", [
    ("Neo.ClientError.Statement.SyntaxError", "query_error"),
    ("Neo.ClientError.Statement.ArithmeticError", "query_error"),
    ("Neo.ClientError.Transaction.TransactionTimedOutClientConfiguration", "timeout"),
])
def test_neo4j_errors(monkeypatch, code, reason):
    fake_run(monkeypatch, Neo4jError._hydrate_neo4j(code=code, message="x"))
    assert answer(READY, llm=llm(TWO_HOPS))["reason"] == reason


@pytest.mark.parametrize("failure", [
    Neo4jError._hydrate_neo4j(code="Neo.ClientError.Security.Unauthorized", message="x"),
    Neo4jError._hydrate_neo4j(code="Neo.ClientError.Database.DatabaseNotFound", message="x"),
    Neo4jError._hydrate_neo4j(code="Neo.TransientError.General.DatabaseUnavailable", message="x"),
    ServiceUnavailable("접속 안 됨"),
], ids=["인증 실패", "DB 이름 틀림", "DB 사용 불가", "접속 안 됨"])
def test_db_failure_raised(monkeypatch, failure):
    """DB 장애는 질문 탓이 아니라 안내 문구로 바꾸지 않고 넘긴다."""
    fake_run(monkeypatch, failure)
    with pytest.raises(type(failure)):
        answer(READY, llm=llm(TWO_HOPS))


@pytest.mark.parametrize("cls", [openai.APIConnectionError, openai.AuthenticationError])
def test_llm_failure_raised(cls):
    with pytest.raises(cls):
        answer(READY, llm=FakeLLM(error(cls, "장애")))


def test_empty(monkeypatch):
    fake_run(monkeypatch, ([], False))
    out = answer(READY, llm=llm(TWO_HOPS))
    assert out["status"] == "empty" and out["message"] == MESSAGES["empty"]


def test_null_row_is_empty(monkeypatch):
    """OPTIONAL MATCH가 못 찾아 id가 빈 한 줄만 나오면 0건이다."""
    fake_run(monkeypatch, ([{"person_id": None, "person_name": None}], False))
    assert answer(READY, llm=llm(TWO_HOPS))["status"] == "empty"


def test_cut_null_rows_not_empty(monkeypatch):
    """500줄에서 잘렸으면 뒤에 답이 있을 수 있어 0건으로 보지 않는다."""
    fake_run(monkeypatch, ([{"person_id": None, "person_name": None}] * MAX_ROWS, True))
    assert answer(READY, llm=llm(TWO_HOPS))["reason"] == "bad_shape"


def test_count_with_null_id_is_bad_shape(monkeypatch):
    fake_run(monkeypatch, ([{"person_id": None, "person_name": None}], False))
    assert answer({**READY, "answer_shape": {"type": "count"}}, llm=llm(TWO_HOPS))["reason"] == "bad_shape"


def test_bad_shape(monkeypatch):
    fake_run(monkeypatch, ([{"id": "V0001", "name": "a"}], False))
    assert answer(READY, llm=llm(TWO_HOPS))["reason"] == "bad_shape"


def test_ok(monkeypatch):
    fake_run(monkeypatch, ([{"person_id": "V0001", "person_name": "a"}], False))
    out = answer(READY, llm=llm(TWO_HOPS))
    assert out["status"] == "ok" and out["shape"]["type"] == "table" and out["total"] == 1


def test_total_counted_when_cut(monkeypatch):
    rows = [{"person_id": f"V{i:04d}", "person_name": "a"} for i in range(MAX_ROWS)]

    def run(cypher, params, timeout=None):
        return ([{"total": 1234}], False) if cypher.startswith("CALL {") else (rows, True)
    monkeypatch.setattr(answer_module, "run_checked", run)
    out = answer(READY, llm=llm(TWO_HOPS))
    assert out["total"] == 1234 and len(out["rows"]) == SHOW_ROWS


def test_total_none_when_count_fails(monkeypatch):
    rows = [{"person_id": f"V{i:04d}", "person_name": "a"} for i in range(MAX_ROWS)]
    timed_out = Neo4jError._hydrate_neo4j(code="Neo.ClientError.Transaction.TransactionTimedOutClientConfiguration",
                                          message="x")

    def run(cypher, params, timeout=None):
        if cypher.startswith("CALL {"):
            raise timed_out
        return rows, True
    monkeypatch.setattr(answer_module, "run_checked", run)
    out = answer(READY, llm=llm(TWO_HOPS))
    assert out["status"] == "ok" and out["total"] is None


def test_count_failure_raised_when_db_fails(monkeypatch):
    """전체 수를 세다 장애가 나면 total을 비우지 않고 넘긴다."""
    rows = [{"person_id": f"V{i:04d}", "person_name": "a"} for i in range(MAX_ROWS)]
    not_found = Neo4jError._hydrate_neo4j(code="Neo.ClientError.Database.DatabaseNotFound", message="x")

    def run(cypher, params, timeout=None):
        if cypher.startswith("CALL {"):
            raise not_found
        return rows, True
    monkeypatch.setattr(answer_module, "run_checked", run)
    with pytest.raises(type(not_found)):
        answer(READY, llm=llm(TWO_HOPS))


def test_count_uses_remaining_time(monkeypatch):
    """첫 실행이 1초 걸렸으면 전체 수 세기에는 남은 2초만 준다."""
    rows = [{"person_id": f"V{i:04d}", "person_name": "a"} for i in range(MAX_ROWS)]
    clock = iter([100.0, 101.0])
    given = {}

    def run(cypher, params, timeout=None):
        if cypher.startswith("CALL {"):
            given["timeout"] = timeout
            return [{"total": 1234}], False
        return rows, True
    monkeypatch.setattr(answer_module, "run_checked", run)
    monkeypatch.setattr(answer_module, "monotonic", lambda: next(clock))
    assert answer(READY, llm=llm(TWO_HOPS))["total"] == 1234
    assert given["timeout"] == pytest.approx(TIMEOUT_SECONDS - 1)


def test_no_count_when_time_used_up(monkeypatch):
    """첫 실행이 시간을 다 쓰면 세지 않고 화면용 줄과 total=None을 돌려준다."""
    rows = [{"person_id": f"V{i:04d}", "person_name": "a"} for i in range(MAX_ROWS)]
    clock = iter([100.0, 100.0 + TIMEOUT_SECONDS])

    def run(cypher, params, timeout=None):
        assert not cypher.startswith("CALL {"), "남은 시간이 없는데 세기를 실행함"
        return rows, True
    monkeypatch.setattr(answer_module, "run_checked", run)
    monkeypatch.setattr(answer_module, "monotonic", lambda: next(clock))
    out = answer(READY, llm=llm(TWO_HOPS))
    assert out["status"] == "ok" and out["total"] is None and len(out["rows"]) == SHOW_ROWS


# ---------------------------------------------------------------- Neo4j에서 실행

@pytest.fixture(scope="module")
def neo4j():
    try:
        from cypher_conversion import run
        run.run_cypher("RETURN 1", {})
    except Exception as e:  # 접속 정보 없음, 서버 꺼짐
        pytest.skip(f"Neo4j에 접속할 수 없어 건너뜀: {type(e).__name__}")


def test_run_two_hops(neo4j):
    out = answer(READY, llm=llm(TWO_HOPS))
    assert out["status"] == "ok" and out["columns"] == ["person_id", "person_name"]
    assert out["total"] == len(out["rows"]) or len(out["rows"]) == SHOW_ROWS


def test_run_total_over_limit(neo4j):
    """500줄이 넘는 결과는 끊고, 전체 수는 따로 센다. 끝에 주석이 있어도 센다."""
    every = "MATCH (p:Person)-[r:PARTICIPATED_IN]->() RETURN p.id AS person_id, p.name AS person_name, r.start AS start"
    from cypher_conversion.run import run_cypher
    expected = run_cypher("MATCH (:Person)-[r:PARTICIPATED_IN]->() RETURN count(r) AS n", {})[0]["n"]
    assert expected > MAX_ROWS
    out = answer(READY, llm=llm(every + " // 모든 참여 이력"))
    assert out["total"] == expected and len(out["rows"]) == SHOW_ROWS


def test_run_empty(neo4j):
    out = answer(READY, llm=llm(TWO_HOPS.replace("o <> x", "o <> x AND o.id IN []")))
    assert out["status"] == "empty"


def test_run_timeout(neo4j):
    # 가상 데이터에서 세 다리는 경로가 2천만 개라 빠른 컴퓨터면 3초 안에 끝난다. 네 다리는 10억 개라 늘 시간 제한에 걸린다
    heavy = ("MATCH (a:Person)-[:WORKED_WITH]-(b)-[:WORKED_WITH]-(c)-[:WORKED_WITH]-(d)-[:WORKED_WITH]-(e) "
             "WITH a, count(DISTINCT e) AS n RETURN a.id AS person_id, a.name AS person_name, n")
    assert answer(READY, llm=llm(heavy))["reason"] == "timeout"
