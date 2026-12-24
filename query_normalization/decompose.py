import json
from datetime import date
from functools import cache
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI

from query_normalization import cache as saved_answers
from query_normalization import recorded

ROOT = Path(__file__).resolve().parent.parent
MODEL = "gpt-6-luna"
SCHEMA = json.loads((ROOT / "schemas/decompose_output.schema.json").read_text(encoding="utf-8"))
PROMPT = (ROOT / "prompts/decompose_system.md").read_text(encoding="utf-8")
EXAMPLES = json.loads((ROOT / "prompts/decompose_examples.json").read_text(encoding="utf-8"))["examples"]


def to_json(value):
    return json.dumps(value, ensure_ascii=False)


def user_message(question, previous=None, missing=(), today=None):
    """missing은 앞 분해에서 빠진 이름이다. 다시 나눌 때 알려 준다 (#91). today는 "올해", "작년"의 기준일이다 (#114)."""
    lines = [f"질문: {question}"]
    if previous:
        previous_question, previous_result = previous
        lines[:0] = [f"이전 질문: {previous_question}", f"이전 결과: {to_json(previous_result)}"]
    if today:
        lines.insert(0, f"오늘: {today}")
    if missing:
        lines.append(f"앞에서 빠뜨린 이름: {', '.join(missing)}. 질문에 나온 이름이니 나누거나 빠뜨리지 않고 그대로 적는다.")
    return "\n".join(lines)


def strict_schema(node):
    if isinstance(node, list):
        return [strict_schema(n) for n in node]
    if not isinstance(node, dict):
        return node
    node = {k: strict_schema(v) for k, v in node.items() if k != "$comment"}
    if "properties" in node:
        required = set(node.get("required", []))
        node["properties"] = {k: v if k in required else {"anyOf": [v, {"type": "null"}]}
                              for k, v in node["properties"].items()}
        node["required"] = list(node["properties"])
    return node


def build_system_prompt():
    by_id = {e["id"]: e for e in EXAMPLES}
    lines = []
    for e in EXAMPLES:
        prev = by_id.get(e.get("previous"))
        message = user_message(e["question"], prev and (prev["question"], prev["expected"]))
        lines.append(f"{message}\n출력: {to_json(e['expected'])}\n")
    return PROMPT + "\n# 예시\n\n" + "\n".join(lines)


SYSTEM_PROMPT = build_system_prompt()
TEXT_FORMAT = {"format": {"type": "json_schema", "name": "decompose", "strict": True, "schema": strict_schema(SCHEMA)}}


def is_empty(value):
    return value in (None, "", {}) or (isinstance(value, dict) and "match" in value and not value.get("texts"))


def clean(node):
    """빈 칸을 지운다. 사업·프로젝트의 text는 비어도 남겨서 이름 없이 조건만 남은 경우를 다음 단계가 알게 한다."""
    if isinstance(node, list):
        return [clean(n) for n in node]
    if not isinstance(node, dict):
        return node
    cleaned = {k: clean(v) for k, v in node.items()}
    return {k: v for k, v in cleaned.items() if k == "text" or not is_empty(v)}


@cache
def default_client():
    if recorded.enabled():
        raise recorded.NeedsKey(recorded.NO_LLM)
    load_dotenv(ROOT / ".env", override=True)
    return OpenAI(timeout=10, max_retries=1)


def decompose(question, previous=None, model=MODEL, effort=None, missing=(), today=None):
    if recorded.enabled():
        return recorded.decompose(question, previous), None
    message = user_message(question, previous, missing, today or date.today())

    def call():
        response = default_client().responses.create(
            model=model,
            instructions=SYSTEM_PROMPT,
            input=message,
            text=TEXT_FORMAT,
            store=False,
            service_tier="priority",
            **({"reasoning": {"effort": effort}} if effort else {}),
        )
        return response.output_text, response.usage

    text, usage = saved_answers.answer(call, model, effort, SYSTEM_PROMPT, TEXT_FORMAT, message)
    result = json.loads(text)
    result["blocks"] = clean(result["blocks"])
    result["fallback"] = result["fallback"] and clean(result["fallback"])
    result["names"] = clean(result.get("names") or [])
    return result, usage
