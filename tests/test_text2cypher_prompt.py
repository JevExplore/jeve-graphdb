"""Text2Cypher 프롬프트 입력 (이슈 #28, #73). LLM 없이 돈다."""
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
    assert f"질문: {case['question']}\n" in message
    assert not [w for w in re.findall(r"\w+", message) if CODE.fullmatch(w)], "코드가 메시지에 들어감"
    assert set(re.findall(r"\$(\w+)", message)) == set(params)
    assert params["today"] == "2026-12-01"


def test_name_params():
    message, params = build_input(BY_ID["T01"]["input"])
    assert params["person1"] == ["V0152"]
    assert params["b1_person"] == ["V0152"]
    assert "$person1: '차혜인' (사람)" in message
    assert '"text": "차혜인"' in message


def test_name_outside_blocks_gets_param():
    """기준이 되는 사람(강수정보다)은 블록에 없어도 코드로 넘긴다."""
    message, params = build_input(BY_ID["T22"]["input"])
    assert params["person1"] == ["V0038"]
    assert "person" not in json.dumps([k for k in params if k.startswith("b")])


def test_names_numbered_per_field():
    _, params = build_input(BY_ID["T05"]["input"])
    assert params["program1"] == ["B0011"] and params["program2"] == ["B0012"]


def test_value_list_params_per_value():
    _, params = build_input(BY_ID["T09"]["input"])
    assert params["b1_tech_1"] == ["S0037"]
    assert params["b2_tech_1"] == ["S0036"]


def test_compare_sides_get_params():
    """비교 블록(#129)의 left, right 안 코드도 파라미터로 빼고 프롬프트에는 이름만 보인다 (Text2Cypher로 넘어가는 ORDER 질문 등)."""
    value = lambda code: {"text": "표현", "codes": [code], "status": "confirmed"}
    ready = {"question": "자바보다 파이썬을 더 오래 했고 KEPLA 끝나고 바로 SOFA 한 사람", "names": [],
             "blocks": [{"type": "compare", "negate": False, "metric": "days",
                         "left": {"tech": {"match": "all", "values": [value("S0037")]}},
                         "right": {"tech": {"match": "all", "values": [value("S0036")]}}}],
             "answer_shape": {"type": "find"}, "fallback": {"reason": "ORDER"}}
    message, params = build_input(ready)
    assert params["b1_left_tech_1"] == ["S0037"] and params["b1_right_tech_1"] == ["S0036"]
    assert "S0037" not in message and "S0036" not in message and "$b1_left_tech_1" in message


def test_today_default():
    _, params = build_input(BY_ID["T13"]["input"])
    assert params["today"] == date.today().isoformat()


def test_notes_not_sent():
    ready = {
        "question": "김민수랑 일한 사람",
        "names": [{"field": "person", "text": "김민수", "codes": ["V0001", "V0002"]}],
        "blocks": [],
        "notes": ["'김민수'님이 두 명이라 모두 조건에 넣었어요."],
        "answer_shape": {"type": "find"},
        "fallback": {"reason": "PATH"},
    }
    message, params = build_input(ready)
    assert "두 명" not in message
    assert params["person1"] == ["V0001", "V0002"]


def test_unknown_name_field_stops():
    with pytest.raises(ValueError):
        build_input({"question": "q", "names": [{"field": "tech", "text": "Java", "codes": ["S0036"]}]})


def test_unconfirmed_value_stops():
    ready = {"question": "Kafka 쓴 사람",
             "blocks": [{"type": "participation", "tech": {"match": "all", "values": [
                 {"text": "Kafka", "codes": [], "status": "ask_user"}]}}]}
    with pytest.raises(ValueError):
        build_input(ready)


def test_previous_question_included():
    ready = {"question": "그중에 PM만", "previous_question": "SKT 해 본 사람",
             "names": [{"field": "client", "text": "SKT", "codes": ["C0001"]}], "blocks": []}
    message, params = build_input(ready)
    assert "이전 질문: SKT 해 본 사람" in message
    assert params["client1"] == ["C0001"]


def test_system_prompt_rules():
    for rule in ["$today", "IN", "person_id", "365일", "or_group"]:
        assert rule in SYSTEM_PROMPT


def test_or_group_sent_with_block():
    """"또는" 묶음 순위 질문은 Text2Cypher로 온다 (#142). 번호가 빠지면 LLM이 블록을 AND로 묶는다."""
    def part(code, kind, group):
        return {"type": "participation", "negate": False, "or_group": group,
                kind: {"match": "any", "values": [{"text": "표현", "codes": [code], "status": "confirmed"}]}}
    ready = {"question": "PM이나 자바를 제일 오래 한 3명", "names": [],
             "blocks": [part("R0001", "role", 1), part("S0036", "tech", 1)],
             "answer_shape": {"type": "top_n", "n": 3, "by": "days"}, "fallback": {"reason": "AGG"}}
    message, _ = build_input(ready)
    blocks = json.loads(message.split("조건 블록: ", 1)[1].split("\n", 1)[0])
    assert [b["or_group"] for b in blocks] == [1, 1]


# ---------------------------------------------------------------- 그래프 설명이 적재 규칙과 같은지 (#157)

class FullRow(dict):
    """적재 함수가 읽는 칸마다 값이 있는 행. 날짜, 숫자 칸으로도 읽히게 'YYYYMMDD'를 준다."""
    def __missing__(self, key):
        return "20260101"

    def get(self, key, default=None):
        return self[key]


def described(head):
    """프롬프트 그래프 절에서 head로 시작하는 항목(아래 들여쓴 줄 포함)의 속성 이름.
    항목 이름(첫 `…`) 뒤, 콜론이 있으면 콜론 뒤의 `이름`만 센다."""
    lines = SYSTEM_PROMPT.split("\n# 입력")[0].splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(f"- {head}"))
    block = [lines[start].split("`", 2)[2].split(":", 1)[-1]]
    for line in lines[start + 1:]:
        if not line.startswith("  "):
            break
        block.append(line)
    return set(re.findall(r"`(\w+)`", " ".join(block)))


@pytest.mark.parametrize("label", ["Person", "Project", "Client", "Program", "Domain", "Skill", "Role"])
def test_node_properties_match_graph_load(label):
    """노드 속성은 적재 규칙(graph_load/rules.py)이 만드는 것과 같아야 한다. 12/02에 지운 participant_count 같은 게 남지 않게."""
    from graph_load import rules
    props = getattr(rules, label.lower())(FullRow())["props"]
    assert described(f"`{label}`") == set(props)


def test_edge_properties_match_graph_load():
    """선 속성 중 프롬프트가 적은 것은 적재 규칙이 만드는 것이어야 한다. 기술 보유, 함께 일함은 빠짐없이 적는다."""
    from graph_load import rules
    dated = rules.participation(FullRow(), [FullRow()], {}, {})["props"]
    undated = rules.participation(FullRow(period_start="", period_end=""), [FullRow()], {}, {})["props"]
    assert described("`(Person)-[:PARTICIPATED_IN]") - {"recorded", "planned"} <= set(dated) | set(undated)
    assert described("`(Person)-[:PRE_HIRE_SERVED]") == {"domain_id"}  # 나머지는 사내 참여 선과 같다
    assert described("`(Person)-[:HAS_SKILL]") == set(rules.has_skill(FullRow(proficiency="상"))["props"])
    pair = [rules.participation(FullRow(person_id=p), [], {}, {}) for p in ("V0001", "V0002")]
    assert described("`(Person)-[:WORKED_WITH]") == set(rules.worked_with(pair)[0]["props"])
