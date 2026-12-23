"""fallback 질문을 Text2Cypher로 조회한다 (#28).

ready 결과 → 프롬프트 입력 → LLM이 Cypher 작성 → 안전장치 검사, 실행 → 결과 모양 맞추기.
질문 탓 실패(쿼리 오류, 안전장치 차단, 시간 초과, 0건 등)는 status와 User1 안내 문구로 돌려준다.
DB 접속/인증 실패, OpenAI 접속/키 오류 같은 장애는 잡지 않고 예외로 넘긴다.
질문 분해, 블록 변환과 같게 해서 검색 에이전트가 한 곳에서 처리하게 한다.

    {"status": "ok", "shape", "columns", "rows", "total", "cypher", "period_unavailable"}

    {"status": "empty" | "failed", "reason", "message", "cypher", "detail"}

period_unavailable은 기간 필터를 못 쓰는 이유 (#185). 대상이 아니면 no_history, asked_period,
대상인데 만든 Cypher에 $period_from이 없으면 not_parameterized (LLM을 다시 부르지 않는다), 쓸 수 있으면 None.

rows는 화면용으로 100줄까지, total은 전체 줄 수다. 실행은 500줄에서 끊고, 끊겼으면 전체 수를 따로 센다.
세다가 실패하면 total은 None이다 (500줄보다 많다는 것만 안다).
"""
import json
from time import monotonic

import openai
from neo4j.exceptions import ClientError

from agent.period_filter import filterable
from query_normalization import recorded
from text2cypher.guard import TIMEOUT_SECONDS, CypherRejected, run_checked
from text2cypher.llm import generate_cypher
from text2cypher.prompt import build_input
from text2cypher.result import BadShape, in_order, no_answer, shaped

SPLIT = "조건을 나눠서 다시 물어봐 주세요."
MESSAGES = {
    "llm_timeout": f"질문을 해석하는 데 시간이 너무 오래 걸렸어요. {SPLIT}",
    "llm_error": f"질문을 조회 문장으로 바꾸지 못했어요. {SPLIT}",
    "rejected": f"질문을 조회 문장으로 바꾸지 못했어요. {SPLIT}",
    "query_error": f"질문을 조회 문장으로 바꾸지 못했어요. {SPLIT}",
    "bad_shape": f"질문을 조회 문장으로 바꾸지 못했어요. {SPLIT}",
    "timeout": "조회가 너무 오래 걸려 멈췄어요. 조건을 좁혀서 다시 물어봐 주세요.",
    "needs_key": recorded.NO_LLM,
    "empty": "조건에 맞는 결과를 찾지 못했어요. 조건을 바꾸거나 나눠서 물어봐 주세요.",
}
# 질문 탓으로 보는 Neo4j 오류. 이 밖의 오류(인증, DB 이름, 서버 상태 등)는 장애라 넘긴다
TIMED_OUT = "Neo.ClientError.Transaction.TransactionTimedOut"
STATEMENT = "Neo.ClientError.Statement."  # 문법, 타입, 계산 오류 등 쿼리 문장 탓


def failed(reason, cypher=None, detail=None):
    return {"status": "empty" if reason == "empty" else "failed", "reason": reason,
            "message": MESSAGES[reason], "cypher": cypher, "detail": detail}


def query_failure(e):
    """쿼리 탓 오류(문법, 타입, 시간 초과)면 실패 이유, 장애면 None."""
    code = e.code or ""
    if code.startswith(TIMED_OUT):
        return "timeout"
    if code.startswith(STATEMENT):
        return "query_error"
    return None


def count_total(cypher, params, timeout):
    """MAX_ROWS에서 잘렸을 때 전체 줄 수. 같은 쿼리를 서브쿼리로 감싸 센다.

    세는 쿼리도 안전장치를 거치고, 첫 실행이 쓰고 남은 시간(timeout초)만 쓴다.
    쿼리 탓으로 실패하거나 남은 시간이 없으면 None (MAX_ROWS보다 많다는 것만 안다).
    줄바꿈으로 감싸 쿼리 끝의 // 주석이 닫는 괄호를 덮지 않게 한다.
    """
    if timeout <= 0:
        return None
    wrapped = f"CALL {{\n{cypher.strip().rstrip(';')}\n}}\nRETURN count(*) AS total"
    try:
        rows, _ = run_checked(wrapped, params, timeout=timeout)
    except CypherRejected:
        return None
    except ClientError as e:
        if query_failure(e) is None:
            raise
        return None
    return rows[0]["total"]


def answer(ready, today=None, llm=None):
    """ready 결과 하나를 조회한다. today는 'YYYY-MM-DD' (평가에서 기준일을 맞출 때), 없으면 오늘."""
    message, params = build_input(ready, today)
    try:
        cypher, _ = generate_cypher(message, llm)
    except recorded.NeedsKey:
        return failed("needs_key")
    except openai.APITimeoutError as e:
        return failed("llm_timeout", detail=str(e))
    except (json.JSONDecodeError, KeyError, TypeError) as e:  # 약속한 모양이 아닌 답
        return failed("llm_error", detail=f"{type(e).__name__}: {e}")

    # 실행 시간 제한은 첫 실행과 전체 수 세기를 합쳐 TIMEOUT_SECONDS (LLM 10초 + 3초, 최악 약 13초)
    deadline = monotonic() + TIMEOUT_SECONDS
    try:
        rows, cut = run_checked(cypher, params)
    except CypherRejected as e:
        return failed("rejected", cypher, str(e))
    except ClientError as e:
        reason = query_failure(e)
        if reason is None:
            raise
        return failed(reason, cypher, f"{type(e).__name__}: {e}")

    # 잘린 결과는 뒤에 답이 있을 수 있고, count 질문에 id 칸이 오면 모양 오류라 0건으로 보지 않는다
    counting = (ready.get("answer_shape") or {}).get("type") == "count"
    if not rows or (not cut and not counting and no_answer(rows)):
        return failed("empty", cypher)
    try:
        out = shaped(in_order(rows, cypher), ready.get("answer_shape"), total=None)
    except BadShape as e:
        return failed("bad_shape", cypher, str(e))
    out["total"] = count_total(cypher, params, deadline - monotonic()) if cut else len(rows)
    return {"status": "ok", **out, "cypher": cypher, "period_unavailable": period_unavailable(ready, cypher)}


def period_unavailable(ready, cypher):
    """기간 필터를 못 쓰는 이유. 쓸 수 있으면 None."""
    reason = filterable(ready)
    if reason is None and "$period_from" not in cypher:
        return "not_parameterized"
    return reason
