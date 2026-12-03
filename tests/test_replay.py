"""저장된 검색 결과 다시 열기 API 테스트 (#115, #77)."""
import json
import os
import time

import pytest
from fastapi.responses import JSONResponse
from neo4j.exceptions import ServiceUnavailable
from neo4j.time import Date
from pydantic import ValidationError

from agent import result as result_mod, server
from tests.test_agent import FakeRedis, SKT, TTL, evidence, output
from text2cypher import guard
from text2cypher.guard import CypherRejected, check_cypher


def call_result(got):
    return (got.status_code, json.loads(got.body)) if isinstance(got, JSONResponse) else (200, got)


@pytest.fixture
def replay_env(monkeypatch):
    redis = FakeRedis()
    for key in server.REPLAY_REQUIRED:
        monkeypatch.setenv(key, os.environ.get(key) or "test")
    monkeypatch.delenv("INTERNAL_API_TOKEN", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("JEV_API_KEY", raising=False)
    monkeypatch.setattr(server, "store", lambda: redis)
    monkeypatch.setattr(server, "base_date", lambda: "2026-12-01")
    monkeypatch.setattr(result_mod, "nodes", lambda ids, today: [{"id": i, "name": "이름"} for i in ids])
    monkeypatch.setattr(result_mod, "graph", lambda query, ids, today: evidence(ids))
    return redis


def stored_params(fallback=None, extra=None, notes=None):
    res = {
        "mode": "new",
        "blocks": [{"type": "participation", "client": {"match": "any", "values": [{"status": "confirmed", "codes": ["C0001"]}]}}],
        "answer_shape": {"type": "find"},
        "fallback": fallback,
    }
    sess = {"question": "SKT 프로젝트 한 사람", "decomposed": output(SKT), "previous_id": "old-prev", "decided": []}
    out = {**(extra or {}), "result": res, "session": sess}
    if notes is not None:
        out["notes"] = notes
    return out


def test_replay_block_query_rebuilds_from_result_and_bounds_rows(replay_env, monkeypatch):
    """조건 블록 재실행은 저장된 cypher 문자열 대신 result에서 build_cypher로 다시 만들어 실행한다."""
    redis = replay_env
    seen = []

    def fake_run_checked(cypher, params, max_rows=500, timeout=3, include_columns=False):
        seen.append((cypher, params, max_rows, timeout))
        return [{"person_id": "V0001", "person_name": "김민수", "start": Date(2024, 3, 1)}], True

    monkeypatch.setattr(server, "run_checked", fake_run_checked)
    monkeypatch.setattr(server, "count_total", lambda c, p, t: 142)

    body = server.Replay(
        questions=["SKT 프로젝트 한 사람"],
        # 저장된 cypher가 변조돼 있더라도 조건 블록 경로는 result에서 재생성한 쿼리만 실행
        cypher="MATCH (n) RETURN n.id AS person_id",
        cypher_params=stored_params(notes=["'SKT'는 SK텔레콤으로 찾았어요."]),
        user_id="u1",
    )

    status, got = call_result(server.post_replay(body, x_internal_token=None))
    assert status == 200
    assert got["status"] == "ready"
    assert got["session_id"]
    assert got["total"] == 142
    assert got["notes"] == ["'SKT'는 SK텔레콤으로 찾았어요."]
    assert got["rows"] == [{"person_id": "V0001", "person_name": "김민수", "start": "2024-03-01"}]
    assert [p["person_id"] for p in got["people"]] == ["V0001"]
    assert "evidence" in got and "context" in got
    # build_cypher로 재생성된 쿼리 + SHOW_ROWS 상한이 적용됨
    assert "PARTICIPATED_IN" in seen[0][0] and "$v0" in seen[0][0]
    assert seen[0][1]["v0"] == ["C0001"]
    assert seen[0][2] == server.SHOW_ROWS
    saved = redis.session(got["session_id"])
    assert saved["user_id"] == "u1"
    assert saved["question"] == "SKT 프로젝트 한 사람"
    assert saved["previous_id"] is None
    assert redis.ttl[server.SESSION_KEY.format(got["session_id"])] == TTL


def test_replay_fallback_preserves_zero_row_shape_and_handles_no_answer(replay_env, monkeypatch):
    redis = replay_env

    # 1. 정상 표 결과
    monkeypatch.setattr(
        server,
        "run_checked",
        lambda cypher, params, include_columns=False: (
            [{"person_id": "V0001", "person_name": "김민수", "days": 100}],
            False,
            ["person_id", "person_name", "days"],
        ),
    )
    body = server.Replay(
        questions=["가장 최근 투입자"],
        cypher="MATCH (p:Person) RETURN p.id AS person_id, p.name AS person_name, 100 AS days",
        cypher_params=stored_params(fallback={"reason": "ORDER"}),
        user_id="u1",
    )
    status, got = call_result(server.post_replay(body, x_internal_token=None))
    assert status == 200 and got["status"] == "ready"
    assert got["shape"] == {"type": "table", "kind": "person"}
    assert got["columns"] == ["person_id", "person_name", "days"]
    assert got["total"] == 1
    assert redis.session(got["session_id"])["user_id"] == "u1"

    # 2. 프로젝트 표가 0행으로 바뀌어도 shape(project table)와 columns 유지
    monkeypatch.setattr(
        server,
        "run_checked",
        lambda cypher, params, include_columns=False: ([], False, ["project_id", "project_name"]),
    )
    status2, got2 = call_result(server.post_replay(body, x_internal_token=None))
    assert status2 == 200 and got2["status"] == "ready"
    assert got2["shape"] == {"type": "table", "kind": "project"}
    assert got2["columns"] == ["project_id", "project_name"]
    assert got2["rows"] == [] and got2["total"] == 0

    # 3. OPTIONAL MATCH가 null id 행만 돌려줘도 no_answer로 0건 ready 처리 (502 아님)
    monkeypatch.setattr(
        server,
        "run_checked",
        lambda cypher, params, include_columns=False: (
            [{"person_id": None, "person_name": None}],
            False,
            ["person_id", "person_name"],
        ),
    )
    status3, got3 = call_result(server.post_replay(body, x_internal_token=None))
    assert status3 == 200 and got3["status"] == "ready"
    assert got3["shape"] == {"type": "table", "kind": "person"}
    assert got3["rows"] == [] and got3["total"] == 0

    # 4. count 질문은 늘 한 줄이어야 해서 0행이나 다른 칸이면 0건으로 덮지 않고 거절 (answer()와 같은 검사)
    count_body = server.Replay(
        questions=["몇 명"],
        cypher="MATCH (p:Person) RETURN count(p) AS count",
        cypher_params=stored_params(fallback={"reason": "AGG"}, extra=None),
        user_id="u1",
    )
    count_body.cypher_params["result"]["answer_shape"] = {"type": "count"}
    for bad_rows, bad_columns in (([], ["count"]), ([], ["person_id", "person_name"])):
        monkeypatch.setattr(
            server,
            "run_checked",
            lambda cypher, params, include_columns=False, r=bad_rows, c=bad_columns: (r, False, c),
        )
        assert call_result(server.post_replay(count_body, x_internal_token=None)) == (502, {"error": "UPSTREAM_FAILED"})

    # 5. 정상 count 한 줄은 value 모양
    monkeypatch.setattr(
        server,
        "run_checked",
        lambda cypher, params, include_columns=False: ([{"count": 3}], False, ["count"]),
    )
    status5, got5 = call_result(server.post_replay(count_body, x_internal_token=None))
    assert status5 == 200 and got5["shape"] == {"type": "value"} and got5["rows"] == [{"count": 3}]


@pytest.mark.parametrize(
    "bad_cypher",
    [
        "CREATE (:Person {id: $v0}) RETURN 1",
        "MATCH (p:Person) DETACH DELETE p",
        "MATCH (p:Person) RETURN p; MATCH (p:Person) RETURN p",
        "CALL db.labels()",
        "RETURN apoc.cypher.runFirstColumnSingle('CREATE (n) RETURN n', {})",
        "RETURN db.labels()",
        "MATCH (p:Person) WHERE p.id = 'V0001' RETURN p.id AS person_id",
    ],
)
def test_replay_rejects_unsafe_fallback_cypher_before_neo4j(replay_env, monkeypatch, bad_cypher):
    with pytest.raises(CypherRejected):
        check_cypher(bad_cypher, {"v0": ["C0001"]})

    def unexpected_driver():
        pytest.fail("거부된 Cypher가 드라이버까지 도달함")

    monkeypatch.setattr(guard, "driver", unexpected_driver)
    body = server.Replay(
        questions=["질문"],
        cypher=bad_cypher,
        cypher_params=stored_params(fallback={"reason": "OTHER"}, extra={"v0": ["C0001"]}),
        user_id="u1",
    )
    assert call_result(server.post_replay(body, x_internal_token=None)) == (502, {"error": "UPSTREAM_FAILED"})


def test_replay_rejects_corrupted_metadata_bounds_auth_config_and_timeout(replay_env, monkeypatch):
    redis = replay_env

    # 손상된 메타데이터 (누락, 비객체 block, 문자열 answer_shape, 리스트 client, 잘못된 period/decided) → DB 실행 전 502
    bad_params_list = [
        {},
        {"result": {"blocks": ["not-a-dict"]}, "session": {"question": "q", "decomposed": {}}},
        {"result": {"blocks": [], "answer_shape": "find", "fallback": {"reason": "OTHER"}}, "session": {"question": "q", "decomposed": {}}},
        {"result": {"blocks": [{"type": "participation", "client": ["C0001"]}], "fallback": {"reason": "OTHER"}}, "session": {"question": "q", "decomposed": {}}},
        {"result": {"blocks": [{"type": "participation", "period": {"kind": "range", "from": "not-a-date"}}], "fallback": {"reason": "OTHER"}}, "session": {"question": "q", "decomposed": {}}},
        {"result": {"blocks": []}, "session": {"question": 123, "decomposed": {}}},
        {"result": {"blocks": []}, "session": {"question": "q", "decomposed": {}, "decided": "not-a-list"}},
        {"result": {"blocks": []}, "session": {"question": "q", "decomposed": {}, "decided": [{"field": "client", "value": "bad"}]}},
        # values: null + codes — 검증을 통과하면 value_objects()가 None을 돌다 TypeError
        {"result": {"blocks": [{"type": "participation", "client": {"values": None, "codes": ["C0001"]}}]}, "session": {"question": "q", "decomposed": {}}},
        # decided의 to 누락·엉뚱한 값, 모르는 field — 이어지는 질문에서 block[hit["to"]] KeyError
        {"result": {"blocks": []}, "session": {"question": "q", "decomposed": {}, "decided": [{"field": "project", "value": {"text": "KEPLA", "codes": ["P0001"]}}]}},
        {"result": {"blocks": []}, "session": {"question": "q", "decomposed": {}, "decided": [{"field": "tech", "to": "role", "value": {"text": "Java", "codes": ["S0001"]}}]}},
        {"result": {"blocks": []}, "session": {"question": "q", "decomposed": {}, "decided": [{"field": "unknown", "to": "unknown", "value": {"text": "x", "codes": []}}]}},
    ]
    for bad_params in bad_params_list:
        bad_body = server.Replay(questions=["q"], cypher="MATCH (p:Person) RETURN p.id AS person_id", cypher_params=bad_params, user_id="u1")
        assert call_result(server.post_replay(bad_body, x_internal_token=None)) == (502, {"error": "UPSTREAM_FAILED"})

    # cypher 길이 상한 검증
    with pytest.raises(ValidationError):
        server.Replay(questions=["q"], cypher="a" * 10_001, cypher_params={}, user_id="u1")

    valid_body = server.Replay(
        questions=["q"],
        cypher="MATCH (p:Person) RETURN p.id AS person_id",
        cypher_params=stored_params(),
        user_id="u1",
    )

    monkeypatch.setenv("INTERNAL_API_TOKEN", "secret")
    assert call_result(server.post_replay(valid_body, x_internal_token="wrong")) == (401, {"error": "UNAUTHORIZED"})
    monkeypatch.delenv("INTERNAL_API_TOKEN")

    monkeypatch.setattr(server, "run_checked", lambda *a, **kw: (_ for _ in ()).throw(ServiceUnavailable("down")))
    assert call_result(server.post_replay(valid_body, x_internal_token=None)) == (502, {"error": "UPSTREAM_FAILED"})
    assert redis.data == {}

    monkeypatch.setattr(server, "DEADLINE_SECONDS", 0.05)
    monkeypatch.setattr(server, "run_checked", lambda *a, **kw: time.sleep(0.25) or ([], False))
    assert call_result(server.post_replay(valid_body, x_internal_token=None)) == (502, {"error": "UPSTREAM_FAILED"})
    time.sleep(0.3)
    assert redis.data == {}

    monkeypatch.delenv("REDIS_URL")
    assert call_result(server.post_replay(valid_body, x_internal_token=None)) == (500, {"error": "CONFIG_MISSING"})


def test_replay_block_query_returns_none_total_when_count_times_out(replay_env, monkeypatch):
    monkeypatch.setattr(server, "run_checked", lambda *a, **kw: ([{"person_id": "V0067", "person_name": "김민수"}], True))
    monkeypatch.setattr(server, "count_total", lambda *a, **kw: None)
    body = server.Replay(
        questions=["q"],
        cypher="MATCH (p:Person) RETURN p.id AS person_id",
        cypher_params=stored_params(),
        user_id="u1",
    )
    status, data = call_result(server.post_replay(body, x_internal_token=None))
    assert status == 200
    assert data["status"] == "ready"
    assert data["total"] is None
    assert data["rows"] == [{"person_id": "V0067", "person_name": "김민수"}]
