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

SKT = {"type": "participation", "client": {"match": "any", "texts": ["[고객사1]"]}}
PERSON = {"type": "worked_with", "person": "[사람1]"}
TTL = 1800


def output(*blocks, fallback=None):
    return {"mode": "new", "blocks": list(blocks), "answer_shape": {"type": "find"}, "fallback": fallback}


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
    """Redis, 질문 분해, Neo4j 검색, Text2Cypher를 정해 둔 값으로 바꾼다. 되묻기는 끈다."""
    redis, outputs, rows = FakeRedis(), [], []
    for key in server.REQUIRED:
        monkeypatch.setenv(key, os.environ.get(key) or "test")
    monkeypatch.setenv("ASK_USER", "0")
    monkeypatch.delenv("INTERNAL_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "store", lambda: redis)
    monkeypatch.setattr(pipeline, "decompose", lambda *_: (copy.deepcopy(outputs.pop(0)), None))
    monkeypatch.setattr(server, "run", lambda result: rows)
    return redis, outputs, rows


def call(endpoint, body, token=None):
    """(HTTP 상태, 본문)."""
    got = endpoint(body, x_internal_token=token)
    return (got.status_code, json.loads(got.body)) if isinstance(got, JSONResponse) else (200, got)


def question(text, previous=None, user="u1", token=None):
    body = server.Question(question=text, previous_session_id=previous, user_id=user)
    return call(server.post_question, body, token)


def answers(sid, picked, user="u1"):
    return call(server.post_answers, server.Answers(session_id=sid, answers=picked, user_id=user))


def test_ready_cuts_rows_and_saves_session(agent):
    redis, outputs, rows = agent
    outputs.append(output(SKT))
    rows += [{"id": f"V{i:04}", "name": "이름"} for i in range(120)]
    status, got = question("SKT 프로젝트 한 사람")
    assert status == 200 and got["status"] == "ready"
    assert (len(got["rows"]), got["total"], got["shape"]) == (100, 120, {"type": "find"})
    assert "result" not in got and redis.session(got["session_id"])["user_id"] == "u1"
    assert redis.ttl[server.SESSION_KEY.format(got["session_id"])] == TTL


def test_previous_session(agent):
    redis, outputs, _ = agent
    outputs += [output(SKT), output(SKT)]
    first = question("SKT 프로젝트 한 사람")[1]["session_id"]
    assert question("그중에 PL만", previous=first, user="u2") == (400, {"error": "INVALID_PREVIOUS"})
    assert question("그중에 PL만", previous="없는-id") == (400, {"error": "INVALID_PREVIOUS"})
    status, got = question("그중에 PL만", previous=first)
    assert status == 200 and redis.session(got["session_id"])["previous_id"] == first


def test_ask_then_answers(agent, monkeypatch):
    redis, outputs, _ = agent
    monkeypatch.setenv("ASK_USER", "1")
    status, asked = question("김민수님이랑 일한 사람")
    sid = asked["session_id"]
    assert status == 200 and asked["status"] == "ask" and redis.session(sid)["asked"]
    assert answers(sid, {"q1": [9]}) == (400, {"error": "INVALID_ANSWER"})
    assert answers(sid, {"q1": [0]}, user="u2") == (404, {"error": "SESSION_NOT_FOUND"})
    outputs.append(output(PERSON))
    status, got = answers(sid, {"q1": [0]})
    assert status == 200 and got["status"] == "ready" and got["session_id"] == sid
    assert redis.session(sid)["asked"] is None
    assert answers(sid, {"q1": [0]}) == (404, {"error": "SESSION_NOT_FOUND"})


def test_none_answer_ends_and_deletes(agent, monkeypatch):
    redis, _, _ = agent
    monkeypatch.setenv("ASK_USER", "1")
    sid = question("김민수님이랑 일한 사람")[1]["session_id"]
    status, got = answers(sid, {"q1": [2]})
    assert status == 200 and got["status"] == "end" and got["guide"]
    assert redis.session(sid) is None


def test_fallback_failure_ends_without_session(agent, monkeypatch):
    redis, outputs, _ = agent
    outputs.append(output(SKT, fallback={"reason": "ORDER"}))
    monkeypatch.setattr(server, "answer", lambda result: {"status": "empty", "message": "결과 없음"})
    assert question("SKT 프로젝트 가장 최근에 한 사람") == (200, {"status": "end", "guide": "결과 없음"})
    assert redis.data == {}


def test_fallback_rows_become_plain(agent, monkeypatch):
    _, outputs, _ = agent
    outputs.append(output(SKT, fallback={"reason": "ORDER"}))
    found = {"status": "ok", "shape": {"type": "table", "kind": "person"}, "columns": ["person_id", "person_name", "start"],
             "rows": [{"person_id": "V0001", "person_name": "이름", "start": Date(2024, 3, 1)}], "total": 1}
    monkeypatch.setattr(server, "answer", lambda result: found)
    got = question("SKT 프로젝트 가장 최근에 한 사람")[1]
    assert got["rows"] == [{"person_id": "V0001", "person_name": "이름", "start": "2024-03-01"}]
    assert got["columns"] == found["columns"] and got["total"] == 1


def test_upstream_failure_keeps_nothing(agent, monkeypatch):
    redis, outputs, _ = agent
    outputs.append(output(SKT))

    def down(result):
        raise ServiceUnavailable("Neo4j 꺼짐")

    monkeypatch.setattr(server, "run", down)
    assert question("SKT 프로젝트 한 사람") == (502, {"error": "UPSTREAM_FAILED"})
    assert redis.data == {}


def test_deadline(agent, monkeypatch):
    redis, outputs, rows = agent
    outputs.append(output(SKT))
    monkeypatch.setattr(server, "DEADLINE_SECONDS", 0.05)
    monkeypatch.setattr(server, "run", lambda result: time.sleep(0.3) or rows)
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
    assert answers("없는-id", {"q1": [0]}) == unauthorized
    assert question("SKT 프로젝트 한 사람", token="secret")[0] == 200


def test_config_missing(agent, monkeypatch):
    monkeypatch.delenv("REDIS_URL")
    assert question("SKT 프로젝트 한 사람") == (500, {"error": "CONFIG_MISSING"})


def test_health():
    assert server.health() == {"status": "ok"}
