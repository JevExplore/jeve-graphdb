import copy
import json

import pytest

from query_normalization import jev, pipeline
from query_normalization.masking import leaked_names

MONGO = {"type": "participation", "client": {"match": "any", "texts": ["[고객사1]"]},
         "tech": {"match": "all", "texts": ["몽고"]}}


SHARED = {"type": "top_n", "n": 3, "by": "shared_project_count"}
SKT = {"type": "participation", "client": {"match": "any", "texts": ["[고객사1]"]}}
INVALID = {**SKT, "min_proficiency": "상"}  # 참여 블록에는 숙련도 칸이 없다


def output(*blocks, mode="new", fallback=None, shape=None):
    return {"mode": mode, "blocks": list(blocks), "answer_shape": shape or {"type": "find"}, "fallback": fallback}


@pytest.fixture
def model(monkeypatch):
    """질문 분해 대신 정해 둔 출력을 차례로 돌려주고, 받은 입력을 calls에 남긴다. Jev는 부르면 실패한다. 되묻기는 켠다."""
    calls, outputs = [], []

    def fake(question, previous=None):
        calls.append((question, previous))
        return copy.deepcopy(outputs.pop(0)), None

    monkeypatch.setattr(pipeline, "decompose", fake)
    monkeypatch.setattr(jev, "ask", lambda *_: pytest.fail("Jev를 부르면 안 된다"))
    monkeypatch.setenv("ASK_USER", "1")
    return calls, outputs


@pytest.fixture
def quiet(model, monkeypatch):
    """.env와 상관없이 ASK_USER가 없는 기본 상태 (되묻지 않음)."""
    monkeypatch.setattr(pipeline, "load_dotenv", lambda *_: None)
    monkeypatch.delenv("ASK_USER", raising=False)


@pytest.fixture
def judge(model, monkeypatch):
    """Jev 대신 정해 둔 답을 차례로 돌려주고, 받은 요청을 judged에 남긴다."""
    judged, answers = [], []

    def fake(state, questions):
        judged.append((state, questions))
        return {qid: answers.pop(0) for qid in questions}

    monkeypatch.setattr(jev, "ask", fake)
    return judged, answers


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
    with pytest.raises(ValueError, match="아직 결과가"):
        pipeline.ask("그중에 PL만", previous_id=first["session"])
    with pytest.raises(ValueError, match="없거나 만료된"):
        pipeline.ask("그중에 PL만", previous_id="없는-id")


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


@pytest.mark.parametrize("blocks, preset, first, fallback", [
    ([{"type": "participation"}, {"type": "worked_with", "person": "[사람1]"}], None, "worked_with", None),
    ([{"type": "participation"}, {"type": "worked_with", "negate": True}], None, "participation", {"reason": "AGG"}),
    ([{"type": "participation"}], {"reason": "PATH"}, "participation", {"reason": "PATH"}),
])
def test_check_shared(blocks, preset, first, fallback):
    got = output(*blocks, fallback=preset, shape=SHARED)
    pipeline.check_shared(got)
    assert got["blocks"][0]["type"] == first and got["fallback"] == fallback


def test_shared_without_partner_falls_back(model):
    _, outputs = model
    outputs.append(output({"type": "participation", "client": {"match": "any", "texts": ["[고객사1]"]}}, shape=SHARED))
    assert pipeline.ask("SKT 해 본 사람 중 같이 한 프로젝트 제일 많은 3명")["result"]["fallback"] == {"reason": "AGG"}


def test_jev_confirms(model, judge):
    (_, outputs), (judged, answers) = model, judge
    outputs.append(output(MONGO))
    answers.append({"choice": "S0075 MongoDB", "probabilities": {"S0075 MongoDB": 0.93}})
    got = pipeline.ask("SKT 프로젝트에서 몽고 쓴 사람")
    assert judged[0][0]["질문"] == "[고객사1] 프로젝트에서 몽고 쓴 사람"
    assert got["result"]["blocks"][0]["tech"]["values"] == [
        {"text": "몽고", "codes": ["S0075"], "status": "confirmed", "method": "jev"}]


UNSURE = {"choice": "S0075 MongoDB", "probabilities": {"S0075 MongoDB": 0.7, "S0074 Redis": 0.2}}


def test_jev_unsure_asks(model, judge):
    (calls, outputs), (judged, answers) = model, judge
    outputs.append(output(MONGO))
    answers.append(UNSURE)
    got = pipeline.ask("SKT 프로젝트에서 몽고 쓴 사람")
    assert got["questions"] == [{"id": "q1", "text": "'몽고'에 맞는 기술을 골라 주세요.", "multi": True, "options": [
        {"label": "MongoDB", "codes": ["S0075"]}, {"label": "Redis", "codes": ["S0074"]},
        {"label": "목록에 없어요", "codes": []}]}]

    with pytest.raises(ValueError):
        pipeline.reply(got["session"], {"q1": [3]})
    ready = pipeline.reply(got["session"], {"q1": [0, 1]})
    assert ready["status"] == "ready" and ready["session"] == got["session"] and ready["notes"] == []
    assert ready["result"]["blocks"][0]["tech"]["values"] == [
        {"text": "몽고", "codes": ["S0074", "S0075"], "status": "confirmed", "method": "user"}]
    assert len(calls) == 1 and len(judged) == 1

    outputs.append(output(MONGO, mode="continue"))
    again = pipeline.ask("그중에 몽고 오래 쓴 사람", previous_id=got["session"])
    assert again["result"]["blocks"][0]["tech"]["values"][0]["codes"] == ["S0074", "S0075"] and len(judged) == 1


def test_jev_unsure_none_answer_ends(model, judge):
    (_, outputs), (_, answers) = model, judge
    outputs.append(output(MONGO))
    answers.append(UNSURE)
    got = pipeline.ask("SKT 프로젝트에서 몽고 쓴 사람")
    assert pipeline.reply(got["session"], {"q1": [2]}) == {"status": "end", "message": (
        "'몽고'에 맞는 항목이 목록에 없어서 검색할 수 없어요. 다른 표현으로 다시 질문해 주세요.")}
    assert got["session"] not in pipeline.SESSIONS


def test_jev_without_candidates_ends(model, judge):
    (_, outputs), (_, answers) = model, judge
    outputs.append(output(MONGO))
    answers.append({"choice": jev.NONE_LABEL, "probabilities": {jev.NONE_LABEL: 0.97, "S0075 MongoDB": 0.03}})
    assert pipeline.ask("SKT 프로젝트에서 몽고 쓴 사람")["message"].startswith("'몽고'에 맞는 항목이")


def test_name_then_term_asks(model, judge):
    (_, outputs), (_, answers) = model, judge
    first = pipeline.ask("김민수님이랑 몽고 쓴 사람")
    outputs.append(output({"type": "worked_with", "person": "[사람1]"},
                          {"type": "has_skill", "tech": {"match": "all", "texts": ["몽고"]}}))
    answers.append(UNSURE)
    second = pipeline.reply(first["session"], {"q1": [1]})
    assert second["status"] == "ask" and second["session"] == first["session"]
    with pytest.raises(ValueError, match="아직 결과가"):
        pipeline.ask("그중에 PL만", previous_id=first["session"])
    ready = pipeline.reply(first["session"], {"q1": [0]})
    assert ready["result"]["placeholders"] == {"[사람1]": {"type": "Person", "codes": ["V0074"]}}
    assert ready["result"]["blocks"][1]["tech"]["values"][0]["codes"] == ["S0075"]


def test_jev_guard(model):
    _, outputs = model
    outputs.append(output({**MONGO, "tech": {"match": "all", "texts": ["SKT 클라우드"]}}))
    assert pipeline.ask("SKT 프로젝트에서 클라우드 쓴 사람")["message"] == pipeline.GUARD_MESSAGE


def test_jev_gets_masked_text(model, judge):
    (_, outputs), (judged, answers) = model, judge
    outputs.append(output({"type": "participation", "role": {"match": "any", "texts": ["[고객사1]2차 개발자"]}}))
    answers.append({"choice": jev.NONE_LABEL, "probabilities": {jev.NONE_LABEL: 0.97}})
    pipeline.ask("SKT 2차 개발자 해 본 사람")
    assert "[고객사1]2차 개발자" in judged[0][1]["q0"]["instructions"]
    assert "SKT" not in json.dumps(judged, ensure_ascii=False)


def test_failed_ask_leaves_no_session(model, monkeypatch):
    _, outputs = model
    outputs.append(output(MONGO))

    def fail(*_):
        raise RuntimeError("Jev 요청 실패")

    monkeypatch.setattr(jev, "ask", fail)
    before = set(pipeline.SESSIONS)
    with pytest.raises(RuntimeError):
        pipeline.ask("SKT 프로젝트에서 몽고 쓴 사람")
    assert set(pipeline.SESSIONS) == before


def test_reply_retry_after_failure(model):
    _, outputs = model
    first = pipeline.ask("김민수님이랑 일한 사람")
    with pytest.raises(IndexError):
        pipeline.reply(first["session"], {"q1": [1]})
    outputs.append(output({"type": "worked_with", "person": "[사람1]"}))
    ready = pipeline.reply(first["session"], {"q1": [1]})
    assert ready["result"]["placeholders"] == {"[사람1]": {"type": "Person", "codes": ["V0074"]}}
    with pytest.raises(ValueError):
        pipeline.reply(first["session"], {"q1": [1]})


def test_jev_missing_answer_ends(model, monkeypatch):
    _, outputs = model
    outputs.append(output(MONGO))
    monkeypatch.setattr(jev, "ask", lambda *_: {})
    assert pipeline.ask("SKT 프로젝트에서 몽고 쓴 사람")["message"].startswith("'몽고'에 맞는 항목이")


def test_quiet_includes_all_names(model, quiet):
    calls, outputs = model
    outputs.append(output({"type": "worked_with", "person": "[사람1]"}))
    got = pipeline.ask("김민수님이랑 일한 사람")
    assert got["status"] == "ready" and got["notes"] == ["'김민수'님이 두 명이라 모두 조건에 넣었어요."]
    assert got["result"]["placeholders"] == {"[사람1]": {"type": "Person", "codes": ["V0067", "V0074"]}}
    assert got["result"]["blocks"][0]["person"]["method"] == "all_candidates"


GLUED = {"type": "worked_with", "role": {"match": "any", "texts": ["[사람1] PM"]}}


@pytest.mark.parametrize("glued", ["[사람1] PM", '담당자 "[사람1]'])
@pytest.mark.parametrize("fallback", [None, {"reason": "PATH"}])
def test_glued_person_decomposes_again(model, quiet, fallback, glued):
    calls, outputs = model
    outputs += [output({**GLUED, "role": {"match": "any", "texts": [glued]}}, fallback=fallback),
                output({"type": "worked_with", "person": "[사람1]"}, fallback=fallback)]
    got = pipeline.ask("이서연 PM이랑 일한 사람")
    assert len(calls) == 2 and got["result"]["blocks"][0]["person"]["codes"] == ["V0159"]
    assert leaked_names(json.dumps(got["result"], ensure_ascii=False)) == []


def test_glued_person_twice_ends(model, quiet):
    calls, outputs = model
    outputs += [output(GLUED), output(GLUED)]
    assert pipeline.ask("이서연 PM이랑 일한 사람") == {"status": "end", "message": pipeline.GUARD_MESSAGE}
    assert len(calls) == 2


def test_honorific_only_is_person(model, quiet):
    calls, outputs = model
    outputs.append(output({"type": "worked_with", "person": "[사람1]님"}))
    person = pipeline.ask("이서연님이랑 일한 사람")["result"]["blocks"][0]["person"]
    assert len(calls) == 1 and (person["text"], person["codes"]) == ("[사람1]", ["V0159"])


@pytest.mark.parametrize("question, text", [
    ("SKT PM 해 본 사람", "[고객사1] PM"),
    ("SKT 2차 PM 해 본 사람", "[고객사1]2차 PM"),
])
def test_glued_client_text_masked_again(model, quiet, question, text):
    _, outputs = model
    outputs.append(output({"type": "participation", "role": {"match": "any", "texts": [text]}}))
    got = pipeline.ask(question)
    role = got["result"]["blocks"][0]["role"]["values"][0]
    assert (role["text"], role["codes"]) == (text, ["R0001"])
    assert "SKT" not in json.dumps(got["result"], ensure_ascii=False)


def test_unmasked_text_kept(model, quiet):
    _, outputs = model
    outputs.append(output({**SKT, "tech": {"match": "any", "texts": ["DNS"]}}))
    tech = pipeline.ask("NS에서 DNS 써 본 사람")["result"]["blocks"][0]["tech"]["values"][0]
    assert tech["text"] == "DNS" and tech["status"] == "confirmed"


def test_ready_result_has_no_names(model, quiet):
    _, outputs = model
    outputs.append(output(SKT, {"type": "worked_with", "person": "[사람1]"}))
    got = pipeline.ask("SKT에서 이서연이랑 일한 사람")
    client, person = got["result"]["blocks"][0]["client"]["values"][0], got["result"]["blocks"][1]["person"]
    assert (client["text"], client["codes"]) == ("[고객사1]", ["C0001"])
    assert (person["text"], person["codes"]) == ("[사람1]", ["V0159"])
    assert leaked_names(json.dumps(got["result"], ensure_ascii=False)) == []


@pytest.mark.parametrize("question, codes, note", [
    ("광호님이랑 일한 사람", ["V0002", "V0020"], "'광호'님이 두 명이라 모두 조건에 넣었어요."),
    ("서연님이랑 일한 사람", ["V0159"], "'서연'님을 이서연님으로 찾았어요."),
])
def test_quiet_given_name(model, quiet, question, codes, note):
    calls, outputs = model
    outputs.append(output({"type": "worked_with", "person": "[사람1]"}))
    got = pipeline.ask(question)
    assert calls == [("[사람1]님이랑 일한 사람", None)] and got["notes"] == [note]
    assert got["result"]["placeholders"] == {"[사람1]": {"type": "Person", "codes": codes}}


@pytest.mark.parametrize("name", ["이서현", "봉광호"])
def test_unknown_name_ends_before_decompose(model, quiet, name):
    calls, _ = model
    before = set(pipeline.SESSIONS)
    got = pipeline.ask(f"{name}님이랑 일한 사람")
    assert got == {"status": "end", "message": f"'{name}'님을 찾을 수 없어서 검색할 수 없어요. 이름을 확인해 주세요."}
    assert calls == [] and set(pipeline.SESSIONS) == before


def test_given_name_asks(model):
    got = pipeline.ask("광호님이랑 일한 사람")
    (question,) = got["questions"]
    assert question["text"] == "'광호'님이 두 명 있어요. 누구인가요?" and len(question["options"]) == 3


@pytest.mark.parametrize("redis, codes, note", [
    (0.2, ["S0074", "S0075"], "'몽고'에 맞는 항목을 하나로 정하지 못해 후보를 모두 조건에 넣었어요: MongoDB, Redis"),
    (0.03, ["S0075"], "'몽고'에 맞는 항목이 확실하지 않아 가장 가까운 항목으로 찾았어요: MongoDB"),
])
def test_quiet_jev_candidates(model, judge, quiet, redis, codes, note):
    (_, outputs), (_, answers) = model, judge
    outputs.append(output(MONGO))
    answers.append({"choice": "S0075 MongoDB", "probabilities": {
        "S0075 MongoDB": 0.7, "S0074 Redis": redis, "S0067 Oracle": 0.04, jev.NONE_LABEL: 0.06}})
    got = pipeline.ask("SKT 프로젝트에서 몽고 쓴 사람")
    assert got["result"]["blocks"][0]["tech"]["values"] == [
        {"text": "몽고", "codes": codes, "status": "confirmed", "method": "jev_candidates"}]
    assert got["notes"] == [note]


def test_quiet_jev_without_candidates_ends(model, judge, quiet):
    (_, outputs), (_, answers) = model, judge
    outputs.append(output(MONGO))
    answers.append({"choice": jev.NONE_LABEL, "probabilities": {jev.NONE_LABEL: 0.97, "S0075 MongoDB": 0.03}})
    assert pipeline.ask("SKT 프로젝트에서 몽고 쓴 사람")["message"].startswith("'몽고'에 맞는 항목이")


def test_invalid_shape_retries_once(model):
    calls, outputs = model
    outputs += [output(INVALID), output(SKT)]
    got = pipeline.ask("SKT 프로젝트 한 사람")
    assert got["status"] == "ready" and got["notes"] == [] and len(calls) == 2


def test_invalid_shape_twice_ends(model):
    calls, outputs = model
    outputs += [output(INVALID), output(INVALID)]
    before = set(pipeline.SESSIONS)
    assert pipeline.ask("SKT 프로젝트 한 사람") == {"status": "end", "message": pipeline.GUARD_MESSAGE}
    assert len(calls) == 2 and set(pipeline.SESSIONS) == before


def test_guard_stops_before_sending(model, monkeypatch):
    calls, _ = model
    monkeypatch.setattr(pipeline, "mask", lambda question, names=None: (question, {}))
    assert pipeline.ask("이서연이랑 일한 사람") == {"status": "end", "message": pipeline.GUARD_MESSAGE}
    assert calls == []
