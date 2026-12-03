import asyncio
import copy
import json
import os
import time

import pytest
from fastapi.responses import JSONResponse
from neo4j.exceptions import ServiceUnavailable
from neo4j.time import Date

from agent import server
from query_normalization import pipeline

SKT = {"type": "participation", "client": {"match": "any", "texts": ["SKT"]}}
TTL = 1800


def output(*blocks, fallback=None):
    return {"mode": "new", "blocks": list(blocks), "names": [], "answer_shape": {"type": "find"}, "fallback": fallback}


class FakeRedis:
    def __init__(self):
        self.data, self.ttl = {}, {}

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value, ex):
        self.data[key], self.ttl[key] = value, ex

    def delete(self, key):
        self.data.pop(key, None)

    def pipeline(self):
        return self

    def execute(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def session(self, sid):
        raw = self.data.get(server.SESSION_KEY.format(sid))
        return raw and json.loads(raw)


@pytest.fixture
def agent(monkeypatch):
    """Redis, 질문 분해, 그래프 기준일, Neo4j 검색, Text2Cypher를 정해 둔 값으로 바꾼다."""
    redis, outputs, rows = FakeRedis(), [], []
    for key in server.REQUIRED:
        monkeypatch.setenv(key, os.environ.get(key) or "test")
    monkeypatch.delenv("INTERNAL_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "store", lambda: redis)
    monkeypatch.setattr(pipeline, "decompose", lambda *_, **__: (copy.deepcopy(outputs.pop(0)), None))
    monkeypatch.setattr(server, "run_cypher", lambda *_: [{"day": Date(2026, 12, 1)}])
    monkeypatch.setattr(server, "run", lambda result, today: rows)
    return redis, outputs, rows


def call(endpoint, body, token=None):
    """(HTTP 상태, 본문)."""
    got = endpoint(body, x_internal_token=token)
    return (got.status_code, json.loads(got.body)) if isinstance(got, JSONResponse) else (200, got)


def question(text, previous=None, user="u1", token=None):
    body = server.Question(question=text, previous_session_id=previous, user_id=user)
    return call(server.post_question, body, token)


def test_ready_cuts_rows_and_saves_session(agent):
    redis, outputs, rows = agent
    outputs.append(output(SKT))
    rows += [{"id": f"V{i:04}", "name": "이름"} for i in range(120)]
    status, got = question("SKT 프로젝트 한 사람")
    assert status == 200 and got["status"] == "ready"
    assert (len(got["rows"]), got["total"], got["shape"]) == (100, 120, {"type": "find"})
    assert "result" not in got and redis.session(got["session_id"])["user_id"] == "u1"
    assert redis.ttl[server.SESSION_KEY.format(got["session_id"])] == TTL



def test_searches_use_graph_base_date(agent, monkeypatch):
    """블록 검색과 Text2Cypher 모두 그래프의 데이터 기준일로 기간을 계산한다. 다시 적재하면 다음 요청부터 바뀐다."""
    _, outputs, rows = agent
    outputs += [output(SKT), output(SKT, fallback={"reason": "ORDER"})]
    dates, days = iter([Date(2026, 12, 1), Date(2026, 12, 2)]), []
    monkeypatch.setattr(server, "run_cypher", lambda *_: [{"day": next(dates)}])
    monkeypatch.setattr(server, "run", lambda result, today: days.append(today) or rows)
    monkeypatch.setattr(server, "answer", lambda result, today: days.append(today) or {"status": "empty", "message": "없음"})
    question("SKT 프로젝트 한 사람")
    question("SKT 프로젝트 가장 최근에 한 사람")
    assert days == ["2026-12-01", "2026-12-02"]


@pytest.mark.parametrize("found, day", [([{"day": Date(2026, 12, 1)}], "2026-12-01"), ([{"day": None}], None), ([], None)])
def test_base_date(monkeypatch, found, day):
    """Meta가 없거나 기준일이 비면 None이라 실제 오늘로 계산한다."""
    monkeypatch.setattr(server, "run_cypher", lambda *_: found)
    assert server.base_date() == day

def test_previous_session(agent):
    redis, outputs, _ = agent
    outputs += [output(SKT), output(SKT)]
    first = question("SKT 프로젝트 한 사람")[1]["session_id"]
    assert question("그중에 PL만", previous=first, user="u2") == (400, {"error": "INVALID_PREVIOUS"})
    assert question("그중에 PL만", previous="없는-id") == (400, {"error": "INVALID_PREVIOUS"})
    redis.set(server.SESSION_KEY.format("옛"), json.dumps({"masked": "[고객사1] 프로젝트 한 사람", "decomposed": output(SKT),
                                                            "user_id": "u1"}), TTL)
    assert question("그중에 PL만", previous="옛") == (400, {"error": "INVALID_PREVIOUS"})
    status, got = question("그중에 PL만", previous=first)
    assert status == 200 and redis.session(got["session_id"])["previous_id"] == first


def test_fallback_failure_ends_without_session(agent, monkeypatch):
    redis, outputs, _ = agent
    outputs.append(output(SKT, fallback={"reason": "ORDER"}))
    monkeypatch.setattr(server, "answer", lambda result, today: {"status": "empty", "message": "결과 없음"})
    assert question("SKT 프로젝트 가장 최근에 한 사람") == (200, {"status": "end", "guide": "결과 없음", "not_found": []})
    assert redis.data == {}


@pytest.mark.needs_data
def test_not_found_ends_with_list(agent):
    redis, outputs, _ = agent
    outputs.append(output({"type": "participation", "client": {"match": "any", "texts": ["LG전자"]}}))
    assert question("LG전자 프로젝트 한 사람") == (200, {
        "status": "end", "guide": "고객사 목록에서 'LG전자'에 맞는 회사를 찾지 못해 검색할 수 없어요.",
        "not_found": [{"field": "client", "text": "LG전자", "spans": [{"start": 0, "end": 4}]}]})
    assert redis.data == {}


def test_fallback_rows_become_plain(agent, monkeypatch):
    _, outputs, _ = agent
    outputs.append(output(SKT, fallback={"reason": "ORDER"}))
    found = {"status": "ok", "shape": {"type": "table", "kind": "person"}, "columns": ["person_id", "person_name", "start"],
             "rows": [{"person_id": "V0001", "person_name": "이름", "start": Date(2024, 3, 1)}], "total": 1}
    monkeypatch.setattr(server, "answer", lambda result, today: found)
    got = question("SKT 프로젝트 가장 최근에 한 사람")[1]
    assert got["rows"] == [{"person_id": "V0001", "person_name": "이름", "start": "2024-03-01"}]
    assert got["columns"] == found["columns"] and got["total"] == 1


def test_upstream_failure_keeps_nothing(agent, monkeypatch):
    redis, outputs, _ = agent
    outputs.append(output(SKT))

    def down(result, today):
        raise ServiceUnavailable("Neo4j 꺼짐")

    monkeypatch.setattr(server, "run", down)
    assert question("SKT 프로젝트 한 사람") == (502, {"error": "UPSTREAM_FAILED"})
    assert redis.data == {}


def test_deadline(agent, monkeypatch):
    redis, outputs, rows = agent
    outputs.append(output(SKT))
    monkeypatch.setattr(server, "DEADLINE_SECONDS", 0.05)
    monkeypatch.setattr(server, "run", lambda result, today: time.sleep(0.3) or rows)
    assert question("SKT 프로젝트 한 사람") == (502, {"error": "UPSTREAM_FAILED"})
    time.sleep(0.4)
    assert redis.data == {}


def test_internal_token(agent, monkeypatch):
    _, outputs, _ = agent
    outputs.append(output(SKT))
    monkeypatch.setenv("INTERNAL_API_TOKEN", "secret")
    unauthorized = (401, {"error": "UNAUTHORIZED"})
    assert question("SKT 프로젝트 한 사람") == unauthorized
    assert question("SKT 프로젝트 한 사람", token="wrong") == unauthorized
    assert question("SKT 프로젝트 한 사람", token="secret")[0] == 200


def test_config_missing(agent, monkeypatch):
    monkeypatch.delenv("REDIS_URL")
    assert question("SKT 프로젝트 한 사람") == (500, {"error": "CONFIG_MISSING"})


def test_health():
    assert asyncio.run(server.health()) == {"status": "ok"}


class Ping:
    def __init__(self, error=None):
        self.error = error

    def ping(self):
        if self.error:
            raise self.error
        return True


def test_ready(agent, monkeypatch):
    monkeypatch.setattr(server, "probe", lambda: Ping())
    assert server.ready() == {"status": "ok"}


def test_ready_config_missing(agent, monkeypatch):
    monkeypatch.setattr(server, "probe", lambda: Ping())
    monkeypatch.delenv("JEV_API_KEY")
    assert server.ready().status_code == 503


@pytest.mark.parametrize("error", [server.redis.AuthenticationError(), server.redis.ConnectionError(), TimeoutError(), ValueError()])
def test_ready_redis_down(agent, monkeypatch, error):
    monkeypatch.setattr(server, "probe", lambda: Ping(error))
    assert server.ready().status_code == 503
