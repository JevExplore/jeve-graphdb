"""fallback 질문을 Text2Cypher로 조회한다 (#28).

ready 결과 → 프롬프트 입력 → LLM이 Cypher 작성 → 안전장치 검사, 실행 → 결과 모양 맞추기.
어느 단계에서 실패해도 예외를 넘기지 않고 status와 User1 안내 문구를 돌려준다.

    {"status": "ok", "shape", "columns", "rows", "total", "cypher"}

rows는 화면용으로 100줄까지, total은 전체 줄 수다. 실행은 500줄에서 끊고, 끊겼으면 전체 수를 따로 센다.
세다가 실패하면 total은 None이다 (500줄보다 많다는 것만 안다).
    {"status": "empty" | "failed", "reason", "message", "cypher"}
"""
import json

import openai
from neo4j.exceptions import ClientError, Neo4jError, ServiceUnavailable

from text2cypher.guard import CypherRejected, run_checked
from text2cypher.llm import generate_cypher
from text2cypher.prompt import build_input
from text2cypher.result import BadShape, shaped

SPLIT = "조건을 나눠서 다시 물어봐 주세요."
MESSAGES = {
    "llm_timeout": f"질문을 해석하는 데 시간이 너무 오래 걸렸어요. {SPLIT}",
    "llm_error": f"질문을 조회 문장으로 바꾸지 못했어요. {SPLIT}",
    "rejected": f"질문을 조회 문장으로 바꾸지 못했어요. {SPLIT}",
    "query_error": f"질문을 조회 문장으로 바꾸지 못했어요. {SPLIT}",
    "bad_shape": f"질문을 조회 문장으로 바꾸지 못했어요. {SPLIT}",
    "timeout": "조회가 너무 오래 걸려 멈췄어요. 조건을 좁혀서 다시 물어봐 주세요.",
    "db_error": "지금은 그래프를 조회할 수 없어요. 잠시 뒤 다시 시도해 주세요.",
    "empty": "조건에 맞는 결과를 찾지 못했어요. 조건을 바꾸거나 나눠서 물어봐 주세요.",
}
TIMED_OUT = "Neo.ClientError.Transaction.TransactionTimedOut"


def failed(reason, cypher=None, detail=None):
    return {"status": "empty" if reason == "empty" else "failed", "reason": reason,
            "message": MESSAGES[reason], "cypher": cypher, "detail": detail}


def neo4j_reason(e):
    if isinstance(e, ClientError) and (e.code or "").startswith(TIMED_OUT):
        return "timeout"
    if isinstance(e, ClientError):
        return "query_error"
    return "db_error"


def count_total(cypher, params):
    """MAX_ROWS에서 잘렸을 때 전체 줄 수. 같은 쿼리를 서브쿼리로 감싸 센다.

    세는 쿼리도 안전장치와 시간 제한을 거친다. 실패하면 None (MAX_ROWS보다 많다는 것만 안다).
    줄바꿈으로 감싸 쿼리 끝의 // 주석이 닫는 괄호를 덮지 않게 한다.
    """
    wrapped = f"CALL {{\n{cypher.strip().rstrip(';')}\n}}\nRETURN count(*) AS total"
    try:
        rows, _ = run_checked(wrapped, params)
    except (CypherRejected, Neo4jError, ServiceUnavailable):
        return None
    return rows[0]["total"]


def answer(ready, today=None, llm=None):
    """ready 결과 하나를 조회한다. today는 'YYYY-MM-DD' (평가에서 기준일을 맞출 때), 없으면 오늘."""
    message, params = build_input(ready, today)
    try:
        cypher, _ = generate_cypher(message, llm)
    except openai.APITimeoutError as e:
        return failed("llm_timeout", detail=str(e))
    except (openai.OpenAIError, json.JSONDecodeError, KeyError) as e:
        return failed("llm_error", detail=f"{type(e).__name__}: {e}")

    try:
        rows, cut = run_checked(cypher, params)
    except CypherRejected as e:
        return failed("rejected", cypher, str(e))
    except (Neo4jError, ServiceUnavailable) as e:
        return failed(neo4j_reason(e), cypher, f"{type(e).__name__}: {e}")

    if not rows:
        return failed("empty", cypher)
    try:
        out = shaped(rows, ready.get("answer_shape"), total=None)
    except BadShape as e:
        return failed("bad_shape", cypher, str(e))
    out["total"] = count_total(cypher, params) if cut else len(rows)
    return {"status": "ok", **out, "cypher": cypher}
