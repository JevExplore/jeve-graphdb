"""질의 정규화의 ready 결과를 조회한다 (#41).

fallback이 없으면 블록 변환(build_cypher), 있으면 Text2Cypher로 보낸다. 실행해 보고 넘기는 게 아니라 fallback 칸으로 미리 갈린다.
블록 변환 결과가 0명이어도 Text2Cypher로 넘기지 않는다. 검증된 쿼리라 0명은 정상 답이고 빈 표(rows: [], total: 0)로 돌려준다.
Text2Cypher 0건은 쿼리를 잘못 짰을 수도 있어서 안내 문구(empty)로 돌려준다.

결과는 둘 다 같은 칸을 쓴다.

    {"status": "ok", "shape", "columns", "rows", "total", "cypher"}

shape는 경로마다 다르다 (프론트 안내 기준).
- 블록 변환: ready의 answer_shape 그대로 ({"type": "top_n", "by": "days", "n": 3} 등). top_n의 by, aggregate의 func를 프론트가 쓴다
- Text2Cypher: {"type": "table", "kind": ...} 또는 {"type": "value"}

    {"status": "empty" | "failed", "reason", "message", "cypher", "detail"}

ready의 notes(후보를 모두 넣었다는 안내 등)는 pipeline 응답 바깥에 있어 여기서 다루지 않는다. 부르는 쪽이 같이 보여 준다.
"""
from neo4j.exceptions import ClientError

from cypher_conversion.build import build_cypher
from cypher_conversion.run import run_cypher
from text2cypher import answer as text2cypher
from text2cypher.result import SHOW_ROWS

# 줄이 하나도 없을 때 넘길 칸 이름. count, aggregate는 늘 한 줄이 나온다
EMPTY_COLUMNS = {
    "find": ["person_id", "person_name"],
    "top_n": ["person_id", "person_name", "value"],
    "group_count": ["group_id", "group_name", "count"],
}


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

    # count 0, 맞는 사람이 없는 aggregate([{"value": null, "people": 0}])도 한 줄짜리 정상 답이다
    columns = list(rows[0]) if rows else EMPTY_COLUMNS[ready["answer_shape"]["type"]]
    return {"status": "ok", "shape": ready["answer_shape"], "columns": columns, "rows": rows[:SHOW_ROWS],
            "total": len(rows), "cypher": cypher}


def search(ready, today=None, llm=None):
    """pipeline이 돌려준 {"status": "ready", "result": ...}의 result를 받아 조회한다.

    today, llm은 Text2Cypher 쪽에만 넘긴다. 블록 변환은 아직 date()로 오늘을 쓴다 (기준일 파라미터는 #32).
    """
    if ready.get("fallback"):
        return text2cypher.answer(ready, today, llm)
    return block_answer(ready)
