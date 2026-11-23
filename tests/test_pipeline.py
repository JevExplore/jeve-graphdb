import copy

import pytest

from query_normalization import pipeline


def output(*blocks, mode="new", fallback=None):
    return {"mode": mode, "blocks": list(blocks), "answer_shape": {"type": "find"}, "fallback": fallback}


@pytest.fixture
def model(monkeypatch):
    """질문 분해 대신 정해 둔 출력을 차례로 돌려주고, 받은 입력을 calls에 남긴다."""
    calls, outputs = [], []

    def fake(question, previous=None):
        calls.append((question, previous))
        return copy.deepcopy(outputs.pop(0)), None

    monkeypatch.setattr(pipeline, "decompose", fake)
    return calls, outputs


def test_ready(model):
    calls, outputs = model
    outputs.append(output({"type": "participation", "client": {"match": "any", "texts": ["[고객사1]"]},
                           "tech": {"match": "all", "texts": ["k8s"]}}))
    got = pipeline.ask("SKT 프로젝트에서 k8s 쓴 사람")
    result = got["result"]
    assert got["status"] == "ready" and calls == [("[고객사1] 프로젝트에서 k8s 쓴 사람", None)]
    assert result["query_id"] == got["session"] and result["previous_query_id"] is None
    assert result["placeholders"] == {"[고객사1]": {"type": "Client", "codes": ["C0001"]}}
    assert result["blocks"][0]["tech"]["values"][0]["status"] == "confirmed"
    assert "question" not in result


def test_ask_then_reply_then_continue(model):
    calls, outputs = model
    first = pipeline.ask("김민수님이랑 일한 사람")
    assert first["status"] == "ask" and calls == []

    outputs.append(output({"type": "worked_with", "person": "[사람1]"}))
    ready = pipeline.reply(first["session"], {"q1": [1]})
    assert ready["result"]["placeholders"] == {"[사람1]": {"type": "Person", "codes": ["V0074"]}}

    outputs.append(output({"type": "worked_with", "person": "[사람1]"},
                          {"type": "participation", "client": {"match": "any", "texts": ["[고객사1]"]}}, mode="continue"))
    again = pipeline.ask("그중에 김민수님이랑 SKT 한 사람", previous_id=first["session"])
    result = again["result"]
    assert again["status"] == "ready" and calls[-1][1][0] == "[사람1]님이랑 일한 사람"
    assert result["masked_question"] == "그중에 [사람1]님이랑 [고객사1] 한 사람"
    assert result["previous_query_id"] == first["session"]
    assert result["previous_masked_question"] == "[사람1]님이랑 일한 사람"
    assert result["blocks"][0]["person"]["codes"] == ["V0074"]


def test_placeholders_only_in_use(model):
    _, outputs = model
    outputs.append(output({"type": "participation", "client": {"match": "any", "texts": ["[고객사1]"]}}))
    first = pipeline.ask("SKT 프로젝트 한 사람")
    outputs.append(output({"type": "participation", "program": "[사업1]"}))
    second = pipeline.ask("SOFA 해 본 사람", previous_id=first["session"])
    assert second["result"]["previous_query_id"] is None and second["result"]["previous_masked_question"] is None
    assert list(second["result"]["placeholders"]) == ["[사업1]"]

    outputs.append(output({"type": "participation", "program": "[사업1]", "role": {"match": "any", "texts": ["PL"]}},
                          mode="continue"))
    third = pipeline.ask("그중에 PL만", previous_id=second["session"])["result"]
    assert third["previous_masked_question"] == "[사업1] 해 본 사람" and list(third["placeholders"]) == ["[사업1]"]


def test_previous_must_be_ready(model):
    first = pipeline.ask("김민수님이랑 일한 사람")
    with pytest.raises(ValueError):
        pipeline.ask("그중에 PL만", previous_id=first["session"])


def test_none_answer_ends(model):
    calls, _ = model
    first = pipeline.ask("김민수님이랑 일한 사람")
    assert pipeline.reply(first["session"], {"q1": [2]})["status"] == "end"
    assert calls == [] and first["session"] not in pipeline.SESSIONS


def test_no_data_ends(model):
    _, outputs = model
    outputs.append(output(fallback={"reason": "NO_DATA", "missing": ["거주지"]}))
    assert pipeline.ask("서울 사는 개발자") == {
        "status": "end", "message": "거주지 정보는 데이터에 없어요. 프로젝트 이력, 고객사, 역할, 기술, 입사일로 찾을 수 있어요."}


def test_unresolved_ends(model):
    _, outputs = model
    outputs.append(output({"type": "has_skill", "tech": {"match": "all", "texts": ["오라클"]}}))
    assert pipeline.ask("오라클 해 본 사람")["message"] == (
        "'오라클'에 맞는 항목이 목록에 없어서 검색할 수 없어요. 다른 표현으로 다시 질문해 주세요.")


def test_guard_stops_before_sending(model, monkeypatch):
    calls, _ = model
    monkeypatch.setattr(pipeline, "mask", lambda question, names=None: (question, {}))
    assert pipeline.ask("이서연이랑 일한 사람") == {"status": "end", "message": pipeline.GUARD_MESSAGE}
    assert calls == []
