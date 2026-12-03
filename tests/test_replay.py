"""저장된 검색 결과 다시 열기 API 테스트 (#115, #77)."""
import json
import os
import time

import pytest
from fastapi.responses import JSONResponse
from neo4j.exceptions import ServiceUnavailable
from neo4j.time import Date

from agent import result as result_mod, server
from tests.test_agent import FakeRedis, SKT, TTL, evidence, output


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


def stored_params(fallback=None, extra=None):
    res = {
        "mode": "new",
        "blocks": [{"type": "participation", "client": {"match": "any", "values": [{"status": "confirmed", "codes": ["C0001"]}]}}],
        "answer_shape": {"type": "find"},
        "fallback": fallback,
    }
    sess = {"question": "SKT 프로젝트 한 사람", "decomposed": output(SKT), "previous_id": "old-prev", "decided": []}
    return {**(extra or {}), "result": res, "session": sess}


def test_replay_block_query_rebuilds_ready_and_saves_new_session(replay_env, monkeypatch):
    redis = replay_env
    seen = []

    def fake_run(cypher, params):
        seen.append((cypher, params))
        return [{"person_id": "V0001", "person_name": "김민수", "start": Date(2024, 3, 1)}]

    monkeypatch.setattr(server, "run_cypher", fake_run)
    body = server.Replay(
        questions=["SKT 프로젝트 한 사람"],
        cypher="MATCH (p:Person)-[:PARTICIPATED_IN]->(:Project)-[:FOR_CLIENT]->(c:Client) WHERE c.id IN $v0 AND p.start_year <= date($today) RETURN p.id AS person_id, p.name AS person_name",
        cypher_params=stored_params(extra={"v0": ["C0001"], "today": "2025-01-01"}),
        user_id="u1",
    )

    status, got = call_result(server.post_replay(body, x_internal_token=None))
    assert status == 200
    assert got["status"] == "ready"
    assert got["session_id"]
    assert got["total"] == 1
    assert got["rows"] == [{"person_id": "V0001", "person_name": "김민수", "start": "2024-03-01"}]
    assert [p["person_id"] for p in got["people"]] == ["V0001"]
    assert "evidence" in got and "context" in got
    # $today는 저장 당시 날짜(2025-01-01) 대신 현재 기준일(2026-12-01)로 갱신됨
    assert seen[0][1] == {"v0": ["C0001"], "today": "2026-12-01"}
    # 새 세션이 Redis에 저장되고 previous_id는 None으로 정리됨
    saved = redis.session(got["session_id"])
    assert saved["user_id"] == "u1"
    assert saved["question"] == "SKT 프로젝트 한 사람"
    assert saved["previous_id"] is None
    assert redis.ttl[server.SESSION_KEY.format(got["session_id"])] == TTL


def test_replay_fallback_query_uses_run_checked_and_handles_empty(replay_env, monkeypatch):
    redis = replay_env
    monkeypatch.setattr(
        server,
        "run_checked",
        lambda cypher, params: ([{"person_id": "V0001", "person_name": "김민수", "days": 100}], False),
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

    # 그래프가 바뀌어 fallback 결과가 0건이어도 ready + 새 session_id 반환
    monkeypatch.setattr(server, "run_checked", lambda cypher, params: ([], False))
    status2, got2 = call_result(server.post_replay(body, x_internal_token=None))
    assert status2 == 200 and got2["status"] == "ready" and got2["rows"] == [] and got2["total"] == 0


@pytest.mark.parametrize(
    "bad_cypher",
    [
        "CREATE (:Person {id: $v0}) RETURN 1",
        "MATCH (p:Person) DETACH DELETE p",
        "MATCH (p:Person) RETURN p; MATCH (p:Person) RETURN p",
        "CALL db.labels()",
        "MATCH (p:Person) WHERE p.id = 'V0001' RETURN p.id AS person_id",
    ],
)
def test_replay_rejects_unsafe_cypher_before_neo4j(replay_env, monkeypatch, bad_cypher):
    called = []
    monkeypatch.setattr(server, "run_cypher", lambda *a: called.append(a))
    body = server.Replay(
        questions=["질문"],
        cypher=bad_cypher,
        cypher_params=stored_params(extra={"v0": ["C0001"]}),
        user_id="u1",
    )
    assert call_result(server.post_replay(body, x_internal_token=None)) == (502, {"error": "UPSTREAM_FAILED"})
    assert called == []


def test_replay_rejects_missing_metadata_auth_config_and_timeout(replay_env, monkeypatch):
    redis = replay_env
    # cypher_params에 result/session 없음 → 502
    bad_body = server.Replay(questions=["q"], cypher="MATCH (p:Person) RETURN p.id AS person_id", cypher_params={}, user_id="u1")
    assert call_result(server.post_replay(bad_body, x_internal_token=None)) == (502, {"error": "UPSTREAM_FAILED"})

    valid_body = server.Replay(
        questions=["q"],
        cypher="MATCH (p:Person) RETURN p.id AS person_id",
        cypher_params=stored_params(),
        user_id="u1",
    )

    # 내부 토큰 검증
    monkeypatch.setenv("INTERNAL_API_TOKEN", "secret")
    assert call_result(server.post_replay(valid_body, x_internal_token="wrong")) == (401, {"error": "UNAUTHORIZED"})
    monkeypatch.delenv("INTERNAL_API_TOKEN")

    # Neo4j 장애 → 502, 세션 미저장
    monkeypatch.setattr(server, "run_cypher", lambda *a: (_ for _ in ()).throw(ServiceUnavailable("down")))
    assert call_result(server.post_replay(valid_body, x_internal_token=None)) == (502, {"error": "UPSTREAM_FAILED"})
    assert redis.data == {}

    # 제한 시간 초과 → 502, 세션 미저장
    monkeypatch.setattr(server, "DEADLINE_SECONDS", 0.05)
    monkeypatch.setattr(server, "run_cypher", lambda *a: time.sleep(0.25) or [])
    assert call_result(server.post_replay(valid_body, x_internal_token=None)) == (502, {"error": "UPSTREAM_FAILED"})
    time.sleep(0.3)
    assert redis.data == {}

    # 필수 설정 누락 → 500
    monkeypatch.delenv("REDIS_URL")
    assert call_result(server.post_replay(valid_body, x_internal_token=None)) == (500, {"error": "CONFIG_MISSING"})
