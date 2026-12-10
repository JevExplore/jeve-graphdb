"""질의 정규화의 ready 결과를 Text2Cypher 프롬프트 입력과 파라미터로 바꾼다 (#28, #73).

LLM에는 코드 대신 파라미터 이름을 보여 주고, 코드는 파라미터로 따로 넘긴다.
- 질문 속 이름 (names): 칸과 순서로 $person1, $client2
- 블록 값: 블록 번호(1부터), 칸 이름, 값 번호로 $b1_tech_1
- 오늘 날짜: $today
- 화면 기간 필터: $period_from, $period_to (기간 필터 대상 질문만, #185)

질문은 원문 그대로 넣는다 (#69). notes는 넣지 않는다.
"""
import json
from datetime import date
from pathlib import Path

from agent.period_filter import filterable

ROOT = Path(__file__).resolve().parent.parent
SYSTEM_PROMPT = (ROOT / "prompts/text2cypher_system.md").read_text(encoding="utf-8")

NAME_FIELDS = {"person": "사람", "client": "고객사", "program": "사업", "project": "프로젝트"}


def value_codes(value):
    if value.get("status") != "confirmed" or not value.get("codes"):
        raise ValueError(f"확정되지 않은 값: {value}")
    return list(value["codes"])


def shown_value(value, name):
    """LLM에 보여 줄 값 객체. 코드 자리에 파라미터 이름만 둔다."""
    out = {"param": f"${name}"}
    if value.get("text"):
        out["text"] = value["text"]
    return out


def shown_block(i, block, params):
    """블록 i의 값 코드를 파라미터로 뺀다. 비교 블록(#129)의 left, right는 블록처럼 안쪽 값을 뺀다 ($b1_left_tech_1)."""
    out = {}
    for field, x in block.items():
        if block.get("type") == "compare" and field in ("left", "right") and isinstance(x, dict):
            out[field] = shown_block(f"{i}_{field}", x, params)
        elif isinstance(x, dict) and "values" in x:  # 값 목록
            values = []
            for j, v in enumerate(x["values"], 1):
                name = f"b{i}_{field}_{j}"
                params[name] = value_codes(v)
                values.append(shown_value(v, name))
            out[field] = {"match": x.get("match", "any"), "values": values}
        elif isinstance(x, dict) and "codes" in x:  # 값 객체 하나
            name = f"b{i}_{field}"
            params[name] = value_codes(x)
            out[field] = shown_value(x, name)
        else:
            out[field] = x
    return out


def name_params(names, params):
    """질문 속 이름 [{field, text, codes}] → 파라미터 설명 줄. 블록 밖 이름(기준이 되는 사람, 출발 프로젝트)도 코드로 넘긴다.

    names에는 코드를 찾은 이름만 온다. 못 찾은 이름은 질의 정규화가 not_found로 끝내서 ready까지 안 온다 (#91).
    그래서 코드가 빈 이름은 앞 단계 버그로 보고 블록 값처럼 ValueError로 멈춘다.
    """
    lines, counts = [], {}
    for n in names or []:
        if n.get("field") not in NAME_FIELDS:
            raise ValueError(f"모르는 이름 칸: {n}")
        counts[n["field"]] = counts.get(n["field"], 0) + 1
        name = f"{n['field']}{counts[n['field']]}"
        params[name] = value_codes({**n, "status": n.get("status", "confirmed")})
        lines.append(f"- ${name}: '{n['text']}' ({NAME_FIELDS[n['field']]}) 코드 목록")
    return lines


def to_json(value):
    return json.dumps(value, ensure_ascii=False)


def build_input(ready, today=None):
    """(사용자 메시지, 파라미터). today는 'YYYY-MM-DD', 없으면 오늘."""
    params = {"today": today or date.today().isoformat()}
    lines = name_params(ready.get("names"), params)
    blocks = [shown_block(i, b, params) for i, b in enumerate(ready.get("blocks") or [], 1)]
    lines += [f"- ${name}: 블록 {name[1:].split('_')[0]}의 {name.split('_', 1)[1]} 코드 목록"
              for name in params if name.startswith("b") and name[1:2].isdigit()]
    lines.append("- $today: 오늘 날짜 (YYYY-MM-DD)")
    if filterable(ready) is None:  # 기간 필터 대상만 (#185). 처음엔 null(전체)로 실행하고 값만 바꿔 다시 실행한다
        params["period_from"] = params["period_to"] = None
        lines.append("- $period_from, $period_to: 화면 기간 필터 시작일, 끝일 (YYYY-MM-DD, 둘 다 null이면 전체 기간)")

    message = [f"질문: {ready['question']}"]
    if ready.get("previous_question"):
        message.append(f"이전 질문: {ready['previous_question']}")
    message += [
        f"조건 블록: {to_json(blocks)}",
        "파라미터:\n" + "\n".join(lines),
        f"답 모양: {to_json(ready.get('answer_shape'))}",
        f"fallback 이유: {(ready.get('fallback') or {}).get('reason')}",
    ]
    return "\n".join(message), params
