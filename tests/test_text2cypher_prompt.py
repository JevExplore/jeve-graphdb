"""Text2Cypher 프롬프트 입력 (이슈 #28). LLM 없이 돈다."""
import json
import re
from datetime import date
from pathlib import Path

import pytest

from text2cypher.guard import CODE
from text2cypher.prompt import SYSTEM_PROMPT, build_input

CASES = json.loads((Path(__file__).parent / "text2cypher_cases.json").read_text(encoding="utf-8"))["cases"]
BY_ID = {c["id"]: c for c in CASES}


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_eval_inputs_build(case):
    message, params = build_input(case["input"], today="2026-12-01")
    assert f"질문: {case['input']['masked_question']}\n" in message
    if case["question"] != case["input"]["masked_question"]:  # 이름이 없는 질문은 원문과 같다
        assert case["question"] not in message
    assert not [w for w in re.findall(r"\w+", message) if CODE.fullmatch(w)], "코드가 메시지에 들어감"
    assert set(re.findall(r"\$(\w+)", message)) == set(params)
    assert params["today"] == "2026-12-01"


def test_placeholder_params():
    message, params = build_input(BY_ID["T01"]["input"])
    assert params["person1"] == ["V0152"]
    assert params["b1_person"] == ["V0152"]
    assert '"text": "[사람1]"' in message


def test_value_list_params_per_value():
    _, params = build_input(BY_ID["T09"]["input"])
    assert params["b1_tech_1"] == ["S0037"]
    assert params["b2_tech_1"] == ["S0036"]


def test_today_default():
    _, params = build_input(BY_ID["T13"]["input"])
    assert params["today"] == date.today().isoformat()


def test_notes_and_real_name_not_sent():
    ready = {
        "masked_question": "[사람1]이랑 일한 사람",
        "placeholders": {"[사람1]": {"type": "Person", "codes": ["V0001"]}},
        "blocks": [{"type": "worked_with", "negate": False,
                    "person": {"text": "김민수", "codes": ["V0001"], "status": "confirmed", "method": "name"}}],
        "notes": ["김민수 님은 동명이인이 있어요"],
        "answer_shape": {"type": "find"},
        "fallback": {"reason": "PATH"},
    }
    message, _ = build_input(ready)
    assert "김민수" not in message and "동명이인" not in message


def test_unconfirmed_value_stops():
    ready = {"masked_question": "Kafka 쓴 사람",
             "blocks": [{"type": "participation", "tech": {"match": "all", "values": [
                 {"text": "Kafka", "codes": [], "status": "ask_user"}]}}]}
    with pytest.raises(ValueError):
        build_input(ready)


def test_previous_question_included():
    ready = {"masked_question": "그중에 PM만", "previous_masked_question": "[고객사1] 해 본 사람",
             "placeholders": {"[고객사1]": {"type": "Client", "codes": ["C0001"]}}, "blocks": []}
    message, params = build_input(ready)
    assert "이전 질문: [고객사1] 해 본 사람" in message
    assert params["client1"] == ["C0001"]


def test_system_prompt_rules():
    for rule in ["$today", "IN", "person_id", "365일"]:
        assert rule in SYSTEM_PROMPT
