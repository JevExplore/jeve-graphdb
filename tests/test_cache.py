"""같은 질문이면 LLM 답을 다시 쓴다 (#217)."""
import json
from types import SimpleNamespace

import pytest
import redis

from agent import server
from query_normalization import cache, jev, pipeline
from query_normalization import decompose as decomposing
from tests import test_agent
from tests.test_agent import SKT, call, output, question, timed_question
from text2cypher import answer as answering
from text2cypher.llm import generate_cypher

agent = test_agent.agent  # LLM, Redis, 검색을 가짜로 바꾼 검색 API fixture
real_decompose = decomposing.decompose  # agent fixture가 pipeline.decompose를 바꾸기 전 함수


class Model:
    """받은 요청을 기록하고 정해 둔 답을 차례로 준다. 답이 하나 남으면 그 답을 계속 준다."""

    def __init__(self, *outputs):
        self.outputs, self.requests, self.responses = list(outputs), [], self

    def create(self, **request):
        self.requests.append(request)
        out = self.outputs.pop(0) if len(self.outputs) > 1 else self.outputs[0]
        return SimpleNamespace(output_text=json.dumps(out, ensure_ascii=False), usage="사용량")


@pytest.fixture
def model(monkeypatch):
    made = Model(output(SKT))
    monkeypatch.setattr(decomposing, "default_client", lambda: made)
    return made


@pytest.fixture
def searching(agent, model, monkeypatch):
    """LLM만 가짜이고 질문 해석은 그대로인 검색 API. 검색에는 한 사람이 나온다."""
    store, _, rows = agent
    rows.append({"person_id": "V0001", "person_name": "이름"})
    monkeypatch.setattr(pipeline, "decompose", real_decompose)
    monkeypatch.setattr(jev, "ask", lambda *_: {})  # 목록에 없는 표현은 Jev도 못 찾는다
    return store, model


def kept(store):
    return {k: v for k, v in store.data.items() if k.startswith("ask:llm:")}


ASKED = "SKT 프로젝트 한 사람"


@pytest.mark.usefixtures("fixed_names")
def test_same_question_calls_llm_once(searching):
    store, model = searching
    first, second = question(ASKED)[1], question(ASKED, user="u2")[1]
    assert len(model.requests) == 1
    assert first["rows"] == second["rows"] and first["session_id"] != second["session_id"]
    [(key, text)] = kept(store).items()
    assert store.ttl[key] == 86400 and "SKT" not in key and json.loads(text) == output(SKT)


@pytest.mark.usefixtures("fixed_names")
def test_anything_different_calls_llm(searching, monkeypatch):
    """질문이 같아도 앞 질문, 날짜, 프롬프트 중 하나라도 다르면 새로 부른다."""
    _, model = searching
    first = question(ASKED)[1]
    question(ASKED, previous=first["session_id"])
    assert len(model.requests) == 2
    monkeypatch.setattr(server, "base_date", lambda **_: "2026-12-02")
    question(ASKED)
    assert len(model.requests) == 3
    monkeypatch.setattr(decomposing, "SYSTEM_PROMPT", "바꾼 프롬프트")
    question(ASKED)
    assert len(model.requests) == 4


@pytest.mark.usefixtures("fixed_names")
def test_only_answers_that_led_to_a_search_are_kept(searching):
    """목록에 없는 이름, 데이터에 없는 정보로 끝난 답은 저장하지 않는다. 잘못 나눈 답이 하루 동안 굳지 않게."""
    store, model = searching
    unknown = {**SKT, "client": {"match": "any", "texts": ["없는회사"]}}
    for out in (output(unknown), {**output(), "fallback": {"reason": "NO_DATA", "missing": ["자격증"]}}):
        model.outputs[:] = [out]
        assert question("없는회사 프로젝트 한 사람")[1]["status"] == "end"
    assert not kept(store)


@pytest.mark.usefixtures("fixed_names")
@pytest.mark.parametrize("shape, found, saved", [
    ({"type": "find"}, [], 0), ({"type": "count"}, [{"count": 0}], 0), ({"type": "count"}, [{"count": 3}], 1),
    ({"type": "group_count", "by": "role"}, [], 0), ({"type": "group_count", "by": "role"}, [{"id": "R1", "name": "PM", "count": 2}], 1),
    ({"type": "aggregate", "func": "avg", "field": "days"}, [{"value": None, "people": 0}], 0),
    ({"type": "aggregate", "func": "avg", "field": "days"}, [{"value": 30.0, "people": 4}], 1),
])
def test_nobody_found_is_not_kept(searching, monkeypatch, shape, found, saved):
    """0명이면 잘못 나눈 탓일 수 있다. 저장하면 다음 사람도 하루 동안 0명을 본다."""
    store, model = searching
    model.outputs[:] = [{**output(SKT), "answer_shape": shape}]
    monkeypatch.setattr(server, "run_cypher", lambda *_: found)
    for _ in range(2):
        assert question(ASKED)[1]["status"] == "ready"
    assert len(kept(store)) == saved and len(model.requests) == 2 - saved


@pytest.mark.usefixtures("fixed_names")
def test_saved_answer_that_stops_working_is_dropped(searching):
    """저장한 답으로 검색이 안 되면 지우고, 다음에는 LLM을 부른다."""
    store, model = searching
    question(ASKED)
    [key] = kept(store)
    store.data[key] = json.dumps({**output(), "fallback": {"reason": "NO_DATA", "missing": ["자격증"]}}, ensure_ascii=False)
    assert question(ASKED)[1]["status"] == "end" and key not in store.data
    calls = len(model.requests)
    assert question(ASKED)[1]["status"] == "ready" and len(model.requests) == calls + 1


@pytest.mark.usefixtures("fixed_names")
def test_retry_does_not_get_the_same_saved_answer(searching):
    """답의 모양이 잘못돼 같은 요청을 다시 보낼 때는 LLM을 부르고, 새로 받은 답을 저장한다."""
    store, model = searching
    question(ASKED)
    [key] = kept(store)
    store.data[key] = json.dumps(output({**SKT, "period": {"kind": "range", "from": "작년"}}), ensure_ascii=False)
    assert question(ASKED)[1]["status"] == "ready" and len(model.requests) == 2
    assert json.loads(store.data[key]) == output(SKT)


@pytest.mark.usefixtures("fixed_names")
def test_evaluation_always_calls_llm(searching):
    store, model = searching
    for _ in range(2):
        assert timed_question(ASKED)[1]["status"] == "ready"
    assert len(model.requests) == 2 and not kept(store)


@pytest.mark.usefixtures("fixed_names")
def test_can_be_turned_off(searching, monkeypatch):
    store, model = searching
    monkeypatch.setenv("LLM_ANSWER_TTL_SECONDS", "0")
    question(ASKED)
    question(ASKED)
    assert len(model.requests) == 2 and not kept(store)


def test_wrong_setting_stops_the_server(monkeypatch):
    for value in ("1d", "86400.0", "-1"):
        monkeypatch.setenv("LLM_ANSWER_TTL_SECONDS", value)
        with pytest.raises(ValueError):
            cache.ttl()


CYPHER = "MATCH (p:Person) RETURN p.id AS person_id, p.name AS person_name ORDER BY person_id"


@pytest.mark.usefixtures("fixed_names")
@pytest.mark.parametrize("rows, calls, saved", [([{"person_id": "V0001", "person_name": "이름"}], 2, 2), ([], 4, 0), ([{"count": 0}], 4, 0)])
def test_text2cypher_question(searching, monkeypatch, rows, calls, saved):
    """질문 해석과 조회문 둘 다 다시 쓴다. 답이 안 나온 질문은 둘 다 저장하지 않는다. 조회문을 못 만든 게 해석 탓일 수 있어서."""
    store, model = searching
    counting = rows == [{"count": 0}]
    ordered = {**output(SKT, fallback={"reason": "ORDER"}), "answer_shape": {"type": "count" if counting else "find"}}
    model.outputs[:] = [ordered, {"cypher": CYPHER}, ordered, {"cypher": CYPHER}]
    monkeypatch.setattr("text2cypher.llm.client", lambda: model)
    ran = []
    monkeypatch.setattr(answering, "run_checked", lambda cypher, params: ran.append(cypher) or (rows, False))
    for _ in range(2):
        got = question("SKT 프로젝트 가장 최근에 한 사람")[1]
        assert got["status"] == ("ready" if rows else "end")
    assert len(model.requests) == calls and len(kept(store)) == saved
    assert ran == [CYPHER] * 2  # 조회는 매번 새로 한다


@pytest.mark.usefixtures("fixed_names")
def test_works_without_store(searching, monkeypatch, caplog):
    """읽기, 쓰기가 실패해도 검색은 그대로다. 로그에 질문이나 이름을 남기지 않는다."""
    store, model = searching

    class Broken:
        def get(self, key):
            raise redis.ConnectionError(f"{ASKED} 연결 실패")

        def set(self, *_, **__):
            raise redis.TimeoutError(ASKED)
    with cache.using(Broken()):
        text, usage = cache.answer(lambda: ("답", "사용량"), "질문")
        cache.settle(True)
    assert (text, usage) == ("답", "사용량")
    assert caplog.messages == ["저장한 답을 읽지 못함: ConnectionError", "받은 답을 저장하지 못함: TimeoutError"]


def test_scripts_always_call_llm(model):
    """저장소를 정하지 않은 평가 스크립트는 늘 LLM을 부른다."""
    for _ in range(2):
        assert real_decompose(ASKED, today="2026-12-01")[1] == "사용량"
        assert generate_cypher("입력", llm=Model({"cypher": CYPHER}))[1] == "사용량"
    assert len(model.requests) == 2


@pytest.mark.usefixtures("fixed_names")
def test_graph_query_shares_answers(searching, monkeypatch):
    """그래프에서 다시 묻기도 같은 저장소를 쓴다."""
    _, model = searching
    session = question(ASKED)[1]["session_id"]
    monkeypatch.setattr(server, "related", lambda *_, **__: ({"nodes": [], "edges": [], "paths": {}}, []))
    monkeypatch.setattr(server, "run", lambda *_: [{"person_id": "V0001", "person_name": "이름"}])
    body = server.GraphQuery(session_id=session, question="SKT 프로젝트 한 다른 부서 사람", user_id="u1")
    for _ in range(2):
        status, got = call(lambda b, x_internal_token: server.post_graph_query(b, SimpleNamespace(add_task=lambda *_: None), x_internal_token), body)
        assert status == 200 and got["items"]
    assert len(model.requests) == 2
