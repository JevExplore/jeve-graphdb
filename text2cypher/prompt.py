"""질의 정규화의 ready 결과를 Text2Cypher 프롬프트 입력과 파라미터로 바꾼다 (#28).

LLM에는 코드 대신 파라미터 이름을 보여 주고, 코드는 파라미터로 따로 넘긴다.
- 자리표시: "[사람1]" → $person1, "[고객사2]" → $client2
- 블록 값: 블록 번호(1부터), 칸 이름, 값 번호로 $b1_tech_1
- 오늘 날짜: $today

원문 질문, 실명, notes는 넣지 않는다. 블록 값의 text는 자리표시이거나 기술, 역할, 도메인 이름이다 (#27).
이름을 가리는 칸(person, client, program, project)에 자리표시가 아닌 text가 오면 빼고 보낸다.
"""
import json
import re
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SYSTEM_PROMPT = (ROOT / "prompts/text2cypher_system.md").read_text(encoding="utf-8")

PLACEHOLDER_TYPES = {"Person": "person", "Client": "client", "Program": "program", "Project": "project"}
PLACEHOLDER = re.compile(r"\[[^\[\]]+?(\d+)\]")
MASKED_FIELDS = {"person", "client", "program", "project"}


def placeholder_param(placeholder, kind):
    m = PLACEHOLDER.fullmatch(placeholder)
    if not m or kind not in PLACEHOLDER_TYPES:
        raise ValueError(f"모르는 자리표시: {placeholder} ({kind})")
    return f"{PLACEHOLDER_TYPES[kind]}{m[1]}"


def value_codes(value):
    if value.get("status") != "confirmed" or not value.get("codes"):
        raise ValueError(f"확정되지 않은 값: {value}")
    return list(value["codes"])


def shown_value(field, value, name):
    """LLM에 보여 줄 값 객체. 코드 자리에 파라미터 이름만 둔다."""
    out = {"param": f"${name}"}
    text = value.get("text")
    if text and (field not in MASKED_FIELDS or PLACEHOLDER.fullmatch(text)):
        out["text"] = text
    return out


def shown_block(i, block, params):
    out = {}
    for field, x in block.items():
        if isinstance(x, dict) and "values" in x:  # 값 목록
            values = []
            for j, v in enumerate(x["values"], 1):
                name = f"b{i}_{field}_{j}"
                params[name] = value_codes(v)
                values.append(shown_value(field, v, name))
            out[field] = {"match": x.get("match", "any"), "values": values}
        elif isinstance(x, dict) and "codes" in x:  # 값 객체 하나
            name = f"b{i}_{field}"
            params[name] = value_codes(x)
            out[field] = shown_value(field, x, name)
        else:
            out[field] = x
    return out


def to_json(value):
    return json.dumps(value, ensure_ascii=False)


def build_input(ready, today=None):
    """(사용자 메시지, 파라미터). today는 'YYYY-MM-DD', 없으면 오늘."""
    params = {"today": today or date.today().isoformat()}
    lines = []
    for placeholder, p in (ready.get("placeholders") or {}).items():
        name = placeholder_param(placeholder, p["type"])
        params[name] = list(p["codes"])
        lines.append(f"- ${name}: {placeholder} ({p['type']}) 코드 목록")
    blocks = [shown_block(i, b, params) for i, b in enumerate(ready.get("blocks") or [], 1)]
    lines += [f"- ${name}: 블록 {name[1:].split('_')[0]}의 {name.split('_', 1)[1]} 코드 목록"
              for name in params if name.startswith("b") and name[1:2].isdigit()]
    lines.append("- $today: 오늘 날짜 (YYYY-MM-DD)")

    message = [f"질문: {ready['masked_question']}"]
    if ready.get("previous_masked_question"):
        message.append(f"이전 질문: {ready['previous_masked_question']}")
    message += [
        f"조건 블록: {to_json(blocks)}",
        "파라미터:\n" + "\n".join(lines),
        f"답 모양: {to_json(ready.get('answer_shape'))}",
        f"fallback 이유: {(ready.get('fallback') or {}).get('reason')}",
    ]
    return "\n".join(message), params
