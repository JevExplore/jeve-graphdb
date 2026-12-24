"""저장된 검색 결과 다시 열기 API 테스트 (#115, #77)."""
import copy
import json
import os
import time

import pytest
from fastapi.responses import JSONResponse
from neo4j.exceptions import ServiceUnavailable
from neo4j.time import Date
from pydantic import ValidationError

from agent import result as result_mod
from agent import server
from tests.test_agent import SKT, TTL, FakeRedis, evidence, output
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
    monkeypatch.setattr(server, "base_date", lambda **_: "2026-12-01")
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


def test_replay_block_query_rebuilds_from_result_and_keeps_full_total(replay_env, monkeypatch):
    """조건 블록 재실행은 저장된 cypher 문자열 대신 result에서 build_cypher로 다시 만들어,
    처음 검색(shown)처럼 한 번 조회하고 전체 건수는 그대로, 화면 행은 SHOW_ROWS까지만 준다."""
    redis = replay_env
    seen = []
    first = {"person_id": "V0001", "person_name": "김민수", "start": Date(2024, 3, 1)}
    more = [{"person_id": f"V{n:04}", "person_name": "이름"} for n in range(2, 143)]

    def fake_run_cypher(cypher, params):
        seen.append((cypher, params))
        return [first, *more]

    monkeypatch.setattr(server, "run_cypher", fake_run_cypher)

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
    assert got["total"] == 142   # 화면은 100줄이어도 전체 건수는 처음 검색과 같게
    assert got["notes"] == ["'SKT'는 SK텔레콤으로 찾았어요.", "사람이 많아 관계 그래프에는 142명 중 100명만 보여 드려요. 기간마다 목록 앞쪽 사람부터 담았어요."]
    assert len(got["rows"]) == server.SHOW_ROWS
    assert got["rows"][0] == {"person_id": "V0001", "person_name": "김민수", "start": "2024-03-01"}
    assert len(got["people"]) == server.SHOW_ROWS and got["people"][0]["person_id"] == "V0001"
    assert "evidence" in got and "context" in got
    # build_cypher로 재생성된 쿼리로 실행 (변조된 저장 문자열은 안 씀, 건수 세려고 다시 실행하지 않음).
    # 기간 필터 대상 질문이라 최근 1, 3, 5년 결과를 한 번씩 더 돈다 (#186)
    assert len(seen) == 4
    assert all("PARTICIPATED_IN" in c for c, _ in seen) and "$v1" not in seen[0][0]
    assert "PARTICIPATED_IN" in seen[0][0] and "$v0" in seen[0][0]
    assert seen[0][1]["v0"] == ["C0001"]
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
        assert call_result(server.post_replay(count_body, x_internal_token=None)) == (409, {"error": "NOT_REPLAYABLE"})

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
    assert call_result(server.post_replay(body, x_internal_token=None)) == (409, {"error": "NOT_REPLAYABLE"})


@pytest.mark.parametrize("group", [[], {}, "1", 0, True, 1.0])
def test_replay_rejects_bad_or_group(replay_env, monkeypatch, group):
    """Text2Cypher 기록은 check_block을 거치지 않는다. 잘못된 or_group이 조회 뒤 context()에서 500으로 새지 않고 409 (#142)."""
    monkeypatch.setattr(server, "run_checked", lambda cypher, params, include_columns=False: (
        [{"person_id": "V0001", "person_name": "김민수"}], False, ["person_id", "person_name"]))
    params = stored_params(fallback={"reason": "AGG"})
    params["result"]["blocks"] = [{**b, "or_group": group} for b in params["result"]["blocks"] * 2]
    body = server.Replay(questions=["q"], cypher="MATCH (p:Person) RETURN p.id AS person_id, p.name AS person_name",
                         cypher_params=params, user_id="u1")
    assert call_result(server.post_replay(body, x_internal_token=None)) == (409, {"error": "NOT_REPLAYABLE"})


@pytest.mark.parametrize("compare", [
    {"type": "compare", "negate": False, "metric": "days", "right": {"tech": {"match": "all", "values": []}}},
    {"type": "compare", "negate": False, "metric": "days", "left": {}, "right": {}},
    {"type": "compare", "negate": False, "metric": "days",
     "left": {"tech": {"match": "all", "values": [{"text": "Python", "codes": ["S0037"], "status": "confirmed"}]},
              "period": {"kind": "range", "from": "2020-01-01", "value": []}},
     "right": {"tech": {"match": "all", "values": [{"text": "Java", "codes": ["S0036"], "status": "confirmed"}]}}},
    {"type": "compare", "negate": False, "metric": "days",  # 값 하나 칸에 목록용 values가 섞임
     "left": {"program": {"text": "KEPLA", "codes": ["B0003"], "status": "confirmed", "values": None}},
     "right": {"tech": {"match": "all", "values": [{"text": "Java", "codes": ["S0036"], "status": "confirmed"}]}}},
    {"type": "compare", "negate": False, "metric": "years",
     "left": {"tech": {"match": "all", "values": [{"text": "Python", "codes": ["S0037"], "status": "confirmed"}]}},
     "right": {"tech": {"match": "all", "values": [{"text": "Java", "codes": ["S0036"], "status": "confirmed"}]}}},
])
def test_replay_rejects_broken_compare(replay_env, monkeypatch, compare):
    """Text2Cypher 기록의 비교 블록(#129)이 깨져 있으면 조회 뒤 context()에서 500이 나지 않게 조회 전에 409."""
    def no_query(*_, **__):
        raise AssertionError("검증 전에 조회하면 안 된다")
    monkeypatch.setattr(server, "run_checked", no_query)
    params = stored_params(fallback={"reason": "ORDER"})
    params["result"]["blocks"] = [compare]
    body = server.Replay(questions=["q"], cypher="MATCH (p:Person) RETURN p.id AS person_id, p.name AS person_name",
                         cypher_params=params, user_id="u1")
    assert call_result(server.post_replay(body, x_internal_token=None)) == (409, {"error": "NOT_REPLAYABLE"})


@pytest.mark.parametrize("side", [[], None, "자바"])
def test_replay_rejects_broken_compare_in_decomposed(replay_env, monkeypatch, side):
    """분해 결과는 이어 묻기 때 다시 정규화된다. 비교 블록 한쪽이 dict가 아니면 그때 500이 나서 조회 전에 409 (#129)."""
    def no_query(*_, **__):
        raise AssertionError("검증 전에 조회하면 안 된다")
    monkeypatch.setattr(server, "run_checked", no_query)
    monkeypatch.setattr(server, "run_cypher", no_query)
    params = stored_params(fallback={"reason": "AGG"})
    params["session"]["decomposed"]["blocks"] = [{"type": "compare", "negate": False, "metric": "days", "left": side,
                                                  "right": {"tech": {"match": "all", "texts": ["Java"]}}}]
    body = server.Replay(questions=["q"], cypher="MATCH (p:Person) RETURN p.id AS person_id, p.name AS person_name",
                         cypher_params=params, user_id="u1")
    assert call_result(server.post_replay(body, x_internal_token=None)) == (409, {"error": "NOT_REPLAYABLE"})


@pytest.mark.parametrize("group", [[], {}, "1", 0])
def test_replay_rejects_bad_or_group_in_decomposed(replay_env, monkeypatch, group):
    """분해 결과는 새 세션에 그대로 저장되어 이어 묻기 때 다시 정규화된다. 거기만 잘못된 번호가 있어도 조회 전에 409."""
    def no_query(*_, **__):
        raise AssertionError("검증 전에 조회하면 안 된다")
    monkeypatch.setattr(server, "run_checked", no_query)
    monkeypatch.setattr(server, "run_cypher", no_query)
    params = stored_params(fallback={"reason": "AGG"})
    params["session"]["decomposed"]["blocks"] = [{**b, "or_group": group} for b in params["session"]["decomposed"]["blocks"] * 2]
    body = server.Replay(questions=["q"], cypher="MATCH (p:Person) RETURN p.id AS person_id, p.name AS person_name",
                         cypher_params=params, user_id="u1")
    assert call_result(server.post_replay(body, x_internal_token=None)) == (409, {"error": "NOT_REPLAYABLE"})


def test_replay_opens_legacy_group_count(replay_env, monkeypatch):
    """#142 전에 저장된 Text2Cypher 항목별 세기(role_id, role_name, count)는 다시 열린다. 사람 목록은 409."""
    params = stored_params(fallback={"reason": "AGG"})
    params["result"]["answer_shape"] = {"type": "group_count", "by": "role"}
    body = server.Replay(questions=["q"], cypher="MATCH (r:Role) RETURN r.id AS role_id, r.name AS role_name, 1 AS count",
                         cypher_params=params, user_id="u1")
    monkeypatch.setattr(server, "run_checked", lambda cypher, params, include_columns=False: (
        [{"role_id": "R0001", "role_name": "PM", "count": 3}], False, ["role_id", "role_name", "count"]))
    status, got = call_result(server.post_replay(body, x_internal_token=None))
    assert status == 200 and got["shape"] == {"type": "table", "kind": "role"}
    for rows in ([{"role_id": "R0001", "role_name": "PM", "person_count": 3}], []):  # 인원수 칸 이름이 다른 기록, 지금은 0행
        monkeypatch.setattr(server, "run_checked", lambda cypher, params, include_columns=False, rows=rows: (
            rows, False, ["role_id", "role_name", "person_count"]))
        status, got = call_result(server.post_replay(body, x_internal_token=None))
        assert status == 200 and got["shape"] == {"type": "table", "kind": "role"} and got["total"] == len(rows)
    monkeypatch.setattr(server, "run_checked", lambda cypher, params, include_columns=False: (
        [{"person_id": "V0001", "person_name": "김민수"}], False, ["person_id", "person_name"]))
    assert call_result(server.post_replay(body, x_internal_token=None)) == (409, {"error": "NOT_REPLAYABLE"})


def test_replay_opens_legacy_aggregate_table(replay_env, monkeypatch):
    """#142 전에 저장된 Text2Cypher 평균 표(role_id, role_name, avg_days)는 지금 0행이어도 다시 열린다 (#145)."""
    params = stored_params(fallback={"reason": "AGG"})
    params["result"]["answer_shape"] = {"type": "aggregate", "func": "avg", "field": "days"}
    body = server.Replay(questions=["q"], cypher="MATCH (r:Role) RETURN r.id AS role_id, r.name AS role_name, 1.0 AS avg_days",
                         cypher_params=params, user_id="u1")
    for rows in ([{"role_id": "R0001", "role_name": "PM", "avg_days": 700.5}], []):
        monkeypatch.setattr(server, "run_checked", lambda cypher, params, include_columns=False, rows=rows: (
            rows, False, ["role_id", "role_name", "avg_days"]))
        status, got = call_result(server.post_replay(body, x_internal_token=None))
        assert status == 200 and got["shape"] == {"type": "table", "kind": "role"} and got["total"] == len(rows)


def test_replay_rejects_broken_group_count_by(replay_env, monkeypatch):
    """지금 칸(group_id, group_name, count)이어도 저장된 by가 깨져 있으면 409 (#145)."""
    params = stored_params(fallback={"reason": "AGG"})
    params["result"]["answer_shape"] = {"type": "group_count", "by": ["role"]}
    body = server.Replay(questions=["q"], cypher="MATCH (r:Role) RETURN r.id AS group_id, r.name AS group_name, 1 AS count",
                         cypher_params=params, user_id="u1")
    monkeypatch.setattr(server, "run_checked", lambda cypher, params, include_columns=False: (
        [{"group_id": "R0001", "group_name": "PM", "count": 3}], False, ["group_id", "group_name", "count"]))
    assert call_result(server.post_replay(body, x_internal_token=None)) == (409, {"error": "NOT_REPLAYABLE"})


@pytest.mark.parametrize("period", [None, {"from": "2019-01-01", "to": "2020-12-31"}], ids=["기간 없이", "기간 골라"])
def test_replay_rejects_find_without_condition(replay_env, monkeypatch, period):
    """예전에 전체 인원으로 저장된 기록은 검색하지 않고 409로 끝낸다 (#209)."""
    monkeypatch.setattr(server, "run_cypher", lambda *_: pytest.fail("검색하면 안 된다"))
    params = stored_params()
    params["result"]["blocks"] = [{"type": "participation", "negate": False}]
    body = server.Replay(questions=["q"], cypher="MATCH (p:Person) RETURN p.id AS person_id", cypher_params=params, user_id="u1",
                         period=period)
    assert call_result(server.post_replay(body, x_internal_token=None)) == (409, {"error": "NOT_REPLAYABLE"})


def test_replay_tells_which_condition(replay_env, monkeypatch, fixed_names):
    """0명이던 기록을 다시 열어도 조건별 인원이 온다 (#212). 기간을 골라 열었거나 사전을 못 읽으면 결과만 준다."""
    two = [SKT, {"type": "has_skill", "tech": {"match": "all", "texts": ["Java"]}}]
    params = stored_params()
    params["session"]["decomposed"] = output(*two)
    monkeypatch.setattr(server, "run_cypher", lambda *_: [])

    def reopen(params, **more):
        body = server.Replay(questions=["q"], cypher="", cypher_params=copy.deepcopy(params), user_id="u1", **more)
        status, got = call_result(server.post_replay(body, x_internal_token=None))
        assert status == 200 and got["total"] == 0
        return got["conditions"]

    assert [(c["key"], c["label"], c["total"]) for c in reopen(params)] == [("0", "SKT", 0), ("1", "Java", 0)]
    assert reopen(params, period={"from": "2019-01-01", "to": "2020-12-31"}) == []
    monkeypatch.setattr(server.pipeline, "removable", lambda _: (_ for _ in ()).throw(RuntimeError("RDS 조회 실패")))
    assert reopen(params) == []  # 사전을 못 읽어도 결과는 연다


def test_replay_with_broken_decomposed(replay_env, monkeypatch, fixed_names):
    """이어 묻기에만 쓰는 분해 결과가 깨졌으면 조건별 인원만 빼고 연다."""
    params = stored_params()
    params["session"]["decomposed"] = {"blocks": [{"client": "깨짐"}]}
    monkeypatch.setattr(server, "run_cypher", lambda *_: [])
    body = server.Replay(questions=["q"], cypher="", cypher_params=params, user_id="u1")
    status, got = call_result(server.post_replay(body, x_internal_token=None))
    assert status == 200 and got["conditions"] == []


def test_replay_keeps_good_or_group_in_decomposed(replay_env, monkeypatch):
    """번호가 맞으면(1 이상 정수) 그대로 다시 연다."""
    monkeypatch.setattr(server, "run_checked", lambda cypher, params, include_columns=False: (
        [{"person_id": "V0001", "person_name": "김민수"}], False, ["person_id", "person_name"]))
    params = stored_params(fallback={"reason": "AGG"})
    params["session"]["decomposed"]["blocks"] = [{**b, "or_group": 1} for b in params["session"]["decomposed"]["blocks"] * 2]
    body = server.Replay(questions=["q"], cypher="MATCH (p:Person) RETURN p.id AS person_id, p.name AS person_name",
                         cypher_params=params, user_id="u1")
    status, got = call_result(server.post_replay(body, x_internal_token=None))
    assert status == 200 and got["status"] == "ready"


def test_replay_rejects_corrupted_metadata_bounds_auth_config_and_timeout(replay_env, monkeypatch):
    redis = replay_env

    # 손상된 메타데이터 (누락, 비객체 block, 문자열 answer_shape, 리스트 client, 잘못된 period/decided) → DB 실행 전 409 NOT_REPLAYABLE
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
        assert call_result(server.post_replay(bad_body, x_internal_token=None)) == (409, {"error": "NOT_REPLAYABLE"})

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

    monkeypatch.setattr(server, "run_cypher", lambda *a, **kw: (_ for _ in ()).throw(ServiceUnavailable("down")))
    assert call_result(server.post_replay(valid_body, x_internal_token=None)) == (502, {"error": "UPSTREAM_FAILED"})
    assert redis.data == {}

    monkeypatch.setattr(server, "DEADLINE_SECONDS", 0.05)
    monkeypatch.setattr(server, "PERIOD_SECONDS", 0)  # 시간이 지난 뒤에도 뒤에서 이어 돌아 다음 테스트의 가짜 검색을 부르지 않게
    monkeypatch.setattr(server, "run_cypher", lambda *a, **kw: time.sleep(0.25) or [])
    assert call_result(server.post_replay(valid_body, x_internal_token=None)) == (502, {"error": "UPSTREAM_FAILED"})
    time.sleep(0.3)
    assert redis.data == {}

    monkeypatch.delenv("REDIS_URL")
    assert call_result(server.post_replay(valid_body, x_internal_token=None)) == (500, {"error": "CONFIG_MISSING"})


def test_first_search_response_round_trips_into_replay_and_follow_up(replay_env, monkeypatch):
    """실제 첫 검색 응답(shown)의 cypher·cypher_params를 server처럼 JSON으로 저장했다가 그대로 다시 열고,
    새 session_id로 이어 묻기(load)까지 되는지. 주고받는 칸 이름이 어긋나면 여기서 깨진다."""
    redis = replay_env
    monkeypatch.setattr(server, "run_cypher", lambda cypher, params: [{"person_id": "V0001", "person_name": "김민수"}])
    stored = stored_params()
    got = {"status": "ready", "session": "s-first", "result": stored["result"], "notes": ["'SKT'는 SK텔레콤으로 찾았어요."]}
    first = server.shown(got, {"s-first": stored["session"]}, server.base_date())   # 픽스처 기준일 그대로
    assert first["status"] == "ready" and first["cypher"]

    # Spring은 응답의 cypher, cypher_params를 질문 기록에 jsonb로 저장했다가 다시 열 때 그대로 넘긴다
    saved_params = json.loads(json.dumps(first["cypher_params"], ensure_ascii=False, default=str))
    body = server.Replay(questions=[stored["session"]["question"]], cypher=first["cypher"],
                         cypher_params=saved_params, user_id="u1")
    status, again = call_result(server.post_replay(body, x_internal_token=None))
    assert status == 200 and again["status"] == "ready"
    assert again["rows"] == first["rows"] and again["total"] == first["total"]
    assert again["notes"][0] == "'SKT'는 SK텔레콤으로 찾았어요."

    # 다시 연 결과의 session_id로 이어 묻기: 주인만 불러올 수 있고 맥락(question, decomposed)이 살아 있다
    prior = server.load(again["session_id"], "u1")
    assert prior["question"] == stored["session"]["question"]
    assert prior["decomposed"] == stored["session"]["decomposed"]
    assert prior["previous_id"] is None
    assert server.load(again["session_id"], "u2") is None
    assert redis.ttl[server.SESSION_KEY.format(again["session_id"])] == TTL


def test_fallback_search_response_round_trips_into_replay(replay_env, monkeypatch):
    """Text2Cypher(fallback) 응답도 저장한 cypher·cypher_params 그대로 다시 열리는지.
    shown()은 build_input() 파라미터($today, $b1_client_1 …)를 저장하고, 다시 열기는 그 이름으로 실행하며 $today만 지금 기준일로 바꾼다."""
    cypher = ("MATCH (p:Person)-[:PARTICIPATED_IN]->(:Project)-[:FOR_CLIENT]->(c:Client) "
              "WHERE c.id IN $b1_client_1 AND p.start_year <= date($today) "
              "RETURN p.id AS person_id, p.name AS person_name")
    rows = [{"person_id": "V0001", "person_name": "김민수"}]
    monkeypatch.setattr(server, "answer", lambda result, today: {
        "status": "ok", "shape": {"type": "table", "kind": "person"}, "columns": ["person_id", "person_name"],
        "rows": rows, "total": 1, "cypher": cypher})
    stored = stored_params(fallback={"reason": "ORDER"})
    # 실제 ready 결과처럼 질문 원문과 names(fallback 질문에서 찾은 이름)를 같이 둠 (build_input이 씀)
    stored["result"] |= {"question": stored["session"]["question"], "names": []}
    got = {"status": "ready", "session": "s-fb", "result": stored["result"], "notes": []}
    first = server.shown(got, {"s-fb": stored["session"]}, "2025-01-01")   # 저장 당시 기준일
    assert first["cypher"] == cypher
    assert first["cypher_params"]["b1_client_1"] == ["C0001"] and first["cypher_params"]["today"] == "2025-01-01"

    seen = []

    def fake_run_checked(c, params, include_columns=False, **kw):
        seen.append((c, params))
        return rows, False, ["person_id", "person_name"]

    monkeypatch.setattr(server, "run_checked", fake_run_checked)
    saved_params = json.loads(json.dumps(first["cypher_params"], ensure_ascii=False, default=str))
    body = server.Replay(questions=["q"], cypher=first["cypher"], cypher_params=saved_params, user_id="u1")
    status, again = call_result(server.post_replay(body, x_internal_token=None))
    assert status == 200 and again["status"] == "ready"
    assert again["shape"] == {"type": "table", "kind": "person"} and again["rows"] == rows and again["total"] == 1
    # 저장한 쿼리를 그대로 실행하고, 파라미터 이름은 저장 때와 같고 today만 지금 기준일
    assert seen[0][0] == cypher
    # 기간 필터 대상 질문은 $period_from, $period_to(null = 전체)도 같이 저장된다 (#185)
    assert seen[0][1] == {"b1_client_1": ["C0001"], "today": server.base_date(), "period_from": None, "period_to": None}
    assert server.load(again["session_id"], "u1")["question"] == stored["session"]["question"]


def test_replay_splits_not_replayable_from_retryable_failures(replay_env, monkeypatch):
    """다시 시도해도 같은 실패는 409 NOT_REPLAYABLE, Neo4j 일시 장애는 502 UPSTREAM_FAILED.
    검증기는 블록 종류까지는 안 보므로, 지금 모르는 블록은 build_cypher(check_block)에서 걸려 409가 된다."""
    redis = replay_env

    def unexpected_run(*a, **kw):
        pytest.fail("다시 만들 수 없는 기록이 Neo4j까지 감")

    monkeypatch.setattr(server, "run_cypher", unexpected_run)
    unknown_block = stored_params()
    unknown_block["result"]["blocks"] = [{"type": "removed_block_kind", "client": unknown_block["result"]["blocks"][0]["client"]}]
    body = server.Replay(questions=["q"], cypher="MATCH (p) RETURN p.id AS person_id", cypher_params=unknown_block, user_id="u1")
    assert call_result(server.post_replay(body, x_internal_token=None)) == (409, {"error": "NOT_REPLAYABLE"})

    # fallback 경로에서 Neo4j가 잠깐 안 되면 다시 시도할 수 있으니 502 그대로
    monkeypatch.setattr(server, "run_checked", lambda *a, **kw: (_ for _ in ()).throw(ServiceUnavailable("down")))
    fallback_body = server.Replay(questions=["q"], cypher="MATCH (p:Person) RETURN p.id AS person_id, p.name AS person_name",
                                  cypher_params=stored_params(fallback={"reason": "ORDER"}), user_id="u1")
    assert call_result(server.post_replay(fallback_body, x_internal_token=None)) == (502, {"error": "UPSTREAM_FAILED"})
    assert redis.data == {}


# ---------------------------------------------------------------- 기간 다시 조회 (#186)

def rows_for(*ids):
    return [{"person_id": i, "person_name": "이름"} for i in ids]


def test_replay_without_period_gives_period_results(replay_env, monkeypatch):
    seen, people = [], [f"V{n:04}" for n in range(1, 6)]
    monkeypatch.setattr(server, "run_cypher", lambda c, p: seen.append(p) or rows_for(*people))
    body = server.Replay(questions=["q"], cypher="MATCH (n) RETURN n", cypher_params=stored_params(), user_id="u1")
    status, got = call_result(server.post_replay(body, x_internal_token=None))
    assert status == 200 and got["period_unavailable"] is None
    assert got["periods"]["y5"] == {"from": "2021-01-01", "to": "2026-12-31", "total": 5, "rows": rows_for(*people),
                                    "person_ids": people}
    assert len(seen) == 4


def test_replay_with_period_gives_that_period_only(replay_env, monkeypatch):
    seen = []
    monkeypatch.setattr(server, "run_cypher", lambda c, p: seen.append((c, p)) or rows_for("V0003"))
    body = server.Replay(questions=["q"], cypher="MATCH (n) RETURN n", cypher_params=stored_params(), user_id="u1",
                         period={"from": "2019-01-01", "to": "2020-12-31"})
    status, got = call_result(server.post_replay(body, x_internal_token=None))
    assert status == 200
    assert got["periods"] is None and got["period_unavailable"] is None
    assert got["rows"] == rows_for("V0003") and got["total"] == 1
    assert [p["person_id"] for p in got["people"]] == ["V0003"]
    assert len(seen) == 1 and "pj.start" in seen[0][0]
    assert "2019-01-01" in seen[0][1].values() and "2020-12-31" in seen[0][1].values()
    # 세션에는 기간 없는 원래 결과로 이어 묻기를 한다
    assert replay_env.session(got["session_id"])["question"] == "SKT 프로젝트 한 사람"


def test_replay_fallback_with_period_sets_only_period_values(replay_env, monkeypatch):
    cypher = ("MATCH (p:Person)-[r:PARTICIPATED_IN]->(pj:Project) WHERE ($period_from IS NULL OR pj.start <= date($period_to)) "
              "RETURN p.id AS person_id, p.name AS person_name")
    seen = []

    def fake_run_checked(c, params, include_columns=False, **kw):
        seen.append(params)
        return rows_for("V0001"), False, ["person_id", "person_name"]

    monkeypatch.setattr(server, "run_checked", fake_run_checked)
    stored = stored_params(fallback={"reason": "ORDER"}, extra={"today": "2025-01-01", "period_from": None, "period_to": None})
    body = server.Replay(questions=["q"], cypher=cypher, cypher_params=stored, user_id="u1",
                         period={"from": "2019-01-01", "to": "2020-12-31"})
    status, got = call_result(server.post_replay(body, x_internal_token=None))
    assert status == 200 and got["periods"] is None and got["total"] == 1
    assert len(seen) == 1 and (seen[0]["period_from"], seen[0]["period_to"]) == ("2019-01-01", "2020-12-31")


def test_replay_old_fallback_record_with_period_is_409(replay_env, monkeypatch):
    """이 작업 전에 저장된 Text2Cypher 기록에는 $period_from이 없다."""
    monkeypatch.setattr(server, "run_checked", lambda *a, **k: pytest.fail("실행하면 안 됨"))
    body = server.Replay(questions=["q"], cypher="MATCH (p:Person) RETURN p.id AS person_id, p.name AS person_name",
                         cypher_params=stored_params(fallback={"reason": "ORDER"}), user_id="u1",
                         period={"from": "2019-01-01", "to": "2020-12-31"})
    status, got = call_result(server.post_replay(body, x_internal_token=None))
    assert (status, got) == (409, {"error": "PERIOD_UNAVAILABLE"})


def test_replay_period_on_non_target_is_409(replay_env, monkeypatch):
    stored = stored_params()
    stored["result"]["blocks"][0]["negate"] = True
    monkeypatch.setattr(server, "run_cypher", lambda *a: pytest.fail("실행하면 안 됨"))
    body = server.Replay(questions=["q"], cypher="MATCH (n) RETURN n", cypher_params=stored, user_id="u1",
                         period={"from": "2019-01-01", "to": "2020-12-31"})
    assert call_result(server.post_replay(body, x_internal_token=None)) == (409, {"error": "PERIOD_UNAVAILABLE"})


@pytest.mark.parametrize("period", [
    {"from": "2020-12-31", "to": "2019-01-01"},
    {"from": "2019", "to": "2020-12-31"},
    {"from": "2019-02-30", "to": "2020-12-31"},
    {"from": "2019-01-01"},
])
def test_replay_period_shape_checked(period):
    with pytest.raises(ValidationError):
        server.Replay(questions=["q"], cypher="MATCH (n) RETURN n", cypher_params={}, user_id="u1", period=period)
