"""ready 결과를 블록 변환이나 Text2Cypher로 조회 (이슈 #41).

Neo4j와 OpenAI 없이 run_cypher, Text2Cypher를 가짜로 바꿔 갈림길과 결과 모양만 본다.
"""
import pytest
from neo4j.exceptions import Neo4jError

from cypher_conversion import search as search_module
from cypher_conversion.search import block_answer, search
from text2cypher.result import SHOW_ROWS

SKT = {"match": "any", "values": [{"text": "SKT", "codes": ["C0001"], "status": "confirmed", "method": "name"}]}


def ready(shape="find", fallback=None, **shape_fields):
    return {
        "query_id": "q",
        "mode": "new",
        "masked_question": "SKT 프로젝트 해 본 사람",
        "placeholders": {},
        "blocks": [{"type": "participation", "negate": False, "client": SKT}],
        "answer_shape": {"type": shape, **shape_fields},
        "fallback": fallback,
    }


def fake_run(monkeypatch, result):
    sent = []

    def run(cypher, params):
        sent.append((cypher, params))
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(search_module, "run_cypher", run)
    return sent


def people(n):
    return [{"person_id": f"V{i:04d}", "person_name": f"사람{i}"} for i in range(n)]


def test_no_fallback_goes_to_blocks(monkeypatch):
    sent = fake_run(monkeypatch, people(2))
    monkeypatch.setattr(search_module.text2cypher, "answer", lambda *a: pytest.fail("Text2Cypher로 가면 안 된다"))
    got = search(ready())
    assert got["status"] == "ok"
    assert len(sent) == 1 and "MATCH (p:Person)" in sent[0][0]


def test_fallback_goes_to_text2cypher(monkeypatch):
    fake_run(monkeypatch, AssertionError("블록 변환으로 가면 안 된다"))
    calls = []
    monkeypatch.setattr(search_module.text2cypher, "answer",
                        lambda r, today, llm: calls.append((r, today, llm)) or {"status": "ok"})
    r = ready(fallback={"reason": "PATH"})
    assert search(r, today="2026-12-01", llm="fake") == {"status": "ok"}
    assert calls == [(r, "2026-12-01", "fake")]


def test_find_shape(monkeypatch):
    fake_run(monkeypatch, people(3))
    got = block_answer(ready())
    assert got["shape"] == {"type": "find"}
    assert got["columns"] == ["person_id", "person_name"]
    assert got["total"] == 3 and len(got["rows"]) == 3
    assert got["cypher"].startswith("MATCH (p:Person)")


def test_top_n_keeps_by(monkeypatch):
    """프론트가 value가 일수인지 프로젝트 수인지 알 수 있게 answer_shape를 그대로 넘긴다."""
    fake_run(monkeypatch, [{"person_id": "V0001", "person_name": "a", "value": 900}])
    got = block_answer(ready("top_n", by="days", n=3))
    assert got["shape"] == {"type": "top_n", "by": "days", "n": 3}


def test_rows_cut_but_total_kept(monkeypatch):
    fake_run(monkeypatch, people(SHOW_ROWS + 20))
    got = block_answer(ready())
    assert len(got["rows"]) == SHOW_ROWS and got["total"] == SHOW_ROWS + 20


def test_group_count_kind(monkeypatch):
    fake_run(monkeypatch, [{"group_id": "S0036", "group_name": "Java", "count": 4}])
    got = block_answer(ready("group_count", by="tech"))
    assert got["shape"] == {"type": "group_count", "by": "tech"}
    assert got["columns"] == ["group_id", "group_name", "count"]


@pytest.mark.parametrize("shape, rows", [
    ("count", [{"count": 0}]),  # 0명도 정상 답
    ("aggregate", [{"value": 120.5, "people": 2}]),
])
def test_value_shapes(monkeypatch, shape, rows):
    fake_run(monkeypatch, rows)
    fields = {"func": "avg", "field": "days"} if shape == "aggregate" else {}
    got = block_answer(ready(shape, **fields))
    assert got["status"] == "ok" and got["shape"] == {"type": shape, **fields} and got["rows"] == rows


@pytest.mark.parametrize("shape, fields, columns", [
    ("find", {}, ["person_id", "person_name"]),
    ("top_n", {"by": "days", "n": 3}, ["person_id", "person_name", "value"]),
    ("group_count", {"by": "role"}, ["group_id", "group_name", "count"]),
])
def test_nobody_is_empty_table(monkeypatch, shape, fields, columns):
    """블록 결과 0명은 안내 문구가 아니라 빈 표다."""
    fake_run(monkeypatch, [])
    got = block_answer(ready(shape, **fields))
    assert got["status"] == "ok" and got["rows"] == [] and got["total"] == 0 and got["columns"] == columns


def test_aggregate_nobody_is_one_row(monkeypatch):
    rows = [{"value": None, "people": 0}]
    fake_run(monkeypatch, rows)
    got = block_answer(ready("aggregate", func="avg", field="days"))
    assert got["status"] == "ok" and got["rows"] == rows and got["total"] == 1


def test_timeout_is_failure(monkeypatch):
    fake_run(monkeypatch, Neo4jError._hydrate_neo4j(code="Neo.ClientError.Transaction.TransactionTimedOut", message="x"))
    got = block_answer(ready())
    assert got["status"] == "failed" and got["reason"] == "timeout" and got["cypher"]


def test_other_query_error_is_raised(monkeypatch):
    # 블록 변환이 만든 쿼리의 문법 오류는 변환기 버그라 숨기지 않는다
    fake_run(monkeypatch, Neo4jError._hydrate_neo4j(code="Neo.ClientError.Statement.SyntaxError", message="x"))
    with pytest.raises(Neo4jError):
        block_answer(ready())
