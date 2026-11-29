"""질의 정규화의 ready 결과를 조회한다 (#41).

fallback이 없으면 블록 변환(build_cypher), 있으면 Text2Cypher로 보낸다. 실행해 보고 넘기는 게 아니라 fallback 칸으로 미리 갈린다.
블록 변환 결과가 0명이어도 Text2Cypher로 넘기지 않는다.

결과 모양은 둘 다 Text2Cypher(text2cypher/answer.py)와 같다.

    {"status": "ok", "shape", "columns", "rows", "total", "cypher"}

    {"status": "empty" | "failed", "reason", "message", "cypher", "detail"}

ready의 notes(후보를 모두 넣었다는 안내 등)는 pipeline 응답 바깥에 있어 여기서 다루지 않는다. 부르는 쪽이 같이 보여 준다.
"""
from neo4j.exceptions import ClientError

from cypher_conversion.build import build_cypher
from cypher_conversion.run import run_cypher
from text2cypher import answer as text2cypher
from text2cypher.result import SHOW_ROWS

# 답 노드 없이 값 한 줄로 끝나는 모양
VALUE_SHAPES = {"count", "aggregate"}


def block_answer(ready):
    """fallback 없는 ready를 블록 변환으로 조회한다.

    블록 모양은 pipeline이 check_query로 이미 확인했으므로 build_cypher의 ValueError는 잡지 않는다 (버그라 그대로 낸다).
    시간 초과만 실패로 돌려주고, 나머지 Neo4j 오류는 장애나 변환기 버그라 그대로 낸다.
    """
    cypher, params = build_cypher(ready)
    try:
        rows = run_cypher(cypher, params)
    except ClientError as e:
        if text2cypher.query_failure(e) != "timeout":
            raise
        return text2cypher.failed("timeout", cypher, f"{type(e).__name__}: {e}")

    shape_type = ready["answer_shape"]["type"]
    # count 0은 정상 답이다. aggregate는 맞는 사람이 없으면 value가 null인 한 줄이 나온다
    if not rows or (shape_type == "aggregate" and rows[0]["people"] == 0):
        return text2cypher.failed("empty", cypher)
    columns = list(rows[0])
    if shape_type in VALUE_SHAPES:
        shape = {"type": "value"}
    else:
        shape = {"type": "table", "kind": columns[0].removesuffix("_id")}
    return {"status": "ok", "shape": shape, "columns": columns, "rows": rows[:SHOW_ROWS],
            "total": len(rows), "cypher": cypher}


def search(ready, today=None, llm=None):
    """pipeline이 돌려준 {"status": "ready", "result": ...}의 result를 받아 조회한다.

    today, llm은 Text2Cypher 쪽에만 넘긴다. 블록 변환은 아직 date()로 오늘을 쓴다 (기준일 파라미터는 #32).
    """
    if ready.get("fallback"):
        return text2cypher.answer(ready, today, llm)
    return block_answer(ready)
