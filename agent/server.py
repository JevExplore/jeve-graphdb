"""검색 에이전트 (#54). Spring이 질문을 보내면 검색 결과까지 만들어 돌려준다.

세션은 Redis에 두고, 요청이 55초 안에 끝까지 성공했을 때만 저장한다. 실패하면 세션이 요청 전 그대로라 같은 요청으로 다시 하면 된다.
notes, rows에 실명이 들어가서 요청과 응답 본문은 로그에 남기지 않는다.
INTERNAL_API_TOKEN이 있으면 Spring이 보낸 X-Internal-Token 헤더와 같을 때만 받는다 (비어 있으면 로컬이라 안 본다).

    uvicorn agent.server:app --port 8000
"""
import hmac
import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from functools import cache

import openai
import redis
from dotenv import load_dotenv
from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse
from neo4j.exceptions import DriverError, Neo4jError
from pydantic import BaseModel

from agent.result import details
from cypher_conversion.build import build_cypher
from cypher_conversion.run import run_cypher
from query_normalization import pipeline
from query_normalization.data import ROOT
from text2cypher.answer import answer
from text2cypher.prompt import build_input
from text2cypher.result import SHOW_ROWS

DEADLINE_SECONDS = 55
REQUIRED = ("DATA_DIR", "OPENAI_API_KEY", "JEV_API_KEY", "NEO4J_URI", "NEO4J_PASSWORD", "REDIS_URL")
STATUS = {"INVALID_PREVIOUS": 400, "UNAUTHORIZED": 401, "UPSTREAM_FAILED": 502, "CONFIG_MISSING": 500}
# 외부 호출 실패와 시간 초과(TimeoutError는 OSError). Jev는 HTTP 오류를 RuntimeError로 올린다
UPSTREAM = (openai.APIError, Neo4jError, DriverError, redis.RedisError, OSError, RuntimeError)
SESSION_KEY = "ask:session:{}"

load_dotenv(ROOT / ".env")
log = logging.getLogger(__name__)
executor = ThreadPoolExecutor()
app = FastAPI()


class Question(BaseModel):
    question: str
    previous_session_id: str | None = None
    user_id: str


class Rejected(Exception):
    """잘못된 요청. 오류 키를 담는다."""


@app.get("/health")
async def health():
    """살아 있는지만 본다(liveness). Redis가 잠깐 끊겨도 파드를 재시작하지 않게 외부 연결은 안 본다.
    async라 검색 요청이 스레드 풀을 다 써도 이벤트 루프에서 바로 답해서, 바쁜 파드를 죽은 걸로 보고 재시작하지 않는다."""
    return {"status": "ok"}


@app.get("/ready")
def ready():
    """요청을 받을 수 있는지(readiness). 필수 설정이 다 있고 세션 Redis에 인증까지 되는지 본다.
    Neo4j, OpenAI, Jev는 요청마다 오류 키(UPSTREAM_FAILED)로 알려 주니 여기서는 안 본다."""
    if missing := [k for k in REQUIRED if not os.getenv(k)]:
        log.error("설정 없음: %s", ", ".join(missing))
        return JSONResponse({"status": "unavailable"}, status_code=503)
    try:
        probe().ping()
    except (redis.RedisError, OSError, ValueError) as e:  # ValueError: REDIS_URL 형식 오류
        log.warning("세션 Redis 연결 실패: %s", type(e).__name__)
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return {"status": "ok"}


@app.post("/search/questions")
def post_question(body: Question, x_internal_token: str | None = Header(None)):
    def prepare():
        sessions = {}
        if previous := body.previous_session_id:
            prior = load(previous, body.user_id)
            if not prior or "question" not in prior:  # 이름을 가리던 때의 옛 세션에는 원문 질문이 없다
                raise Rejected("INVALID_PREVIOUS")
            sessions[previous] = prior
        return lambda s: pipeline.ask(body.question, previous, s), sessions

    return handle(prepare, body.user_id, x_internal_token)


def handle(prepare, user_id, token):
    """prepare는 (pipeline 호출, Redis에서 꺼낸 세션). 55초 안에 끝까지 성공했을 때만 세션을 저장한다."""
    if not authorized(token):
        return error("UNAUTHORIZED")
    if missing := [k for k in REQUIRED if not os.getenv(k)]:
        log.error("설정 없음: %s", ", ".join(missing))
        return error("CONFIG_MISSING")

    def work():
        call, sessions = prepare()
        loaded = set(sessions)
        return shown(call(sessions), sessions), sessions, loaded

    try:
        body, sessions, loaded = executor.submit(work).result(timeout=DEADLINE_SECONDS)
        save(sessions, loaded - sessions.keys(), user_id)
    except Rejected as e:
        return error(str(e))
    except UPSTREAM as e:
        log.warning("외부 호출 실패: %s", type(e).__name__)
        return error("UPSTREAM_FAILED")
    return body


def authorized(token):
    expected = os.getenv("INTERNAL_API_TOKEN")
    return not expected or hmac.compare_digest((token or "").encode(), expected.encode())


def shown(got, sessions):
    """pipeline 결과 → 화면에 보낼 모양. ready면 검색까지 하고, 검색 결과를 못 내면 그 세션은 버린다.
    기간은 그래프의 데이터 기준일로 계산한다."""
    if got["status"] == "end":
        return {"status": "end", "guide": got["message"], "not_found": got.get("not_found", [])}
    sid = got["session"]
    result = got["result"]
    today = base_date() or date.today().isoformat()
    if result["fallback"]:
        found = answer(result, today)
        if found["status"] != "ok":
            sessions.pop(sid)
            return {"status": "end", "guide": found["message"], "not_found": []}
        searched = {k: found[k] for k in ("shape", "columns", "rows", "total")}
        cypher, params, ids = found["cypher"], build_input(result, today)[1], []
    else:
        cypher, params = build_cypher(result, today)
        rows = run_cypher(cypher, params)
        searched = {"shape": result["answer_shape"], "rows": rows[:SHOW_ROWS], "total": len(rows)}
        ids = [r["person_id"] for r in searched["rows"] if "person_id" in r]
    added, notes = details(result, ids, today)
    return {"status": "ready", "session_id": sid, "notes": got["notes"] + notes, **searched, "rows": plain(searched["rows"]),
            **added, "cypher": cypher, "cypher_params": {**params, "result": result, "session": sessions[sid]}}


def base_date():
    """그래프 Meta의 데이터 기준일('YYYY-MM-DD'). 없으면 None이라 실제 오늘로 계산한다."""
    rows = run_cypher("MATCH (m:Meta) RETURN m.base_date AS day LIMIT 1", {})
    return str(rows[0]["day"]) if rows and rows[0]["day"] else None


def plain(rows):
    """Neo4j 날짜 값은 JSON에 넣을 수 있게 'YYYY-MM-DD' 글자로 바꾼다."""
    return json.loads(json.dumps(rows, ensure_ascii=False, default=lambda v: v.iso_format()))


def error(key):
    return JSONResponse({"error": key}, status_code=STATUS[key])


@cache
def store():
    return redis.Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)


@cache
def probe():
    """/ready 전용. 프로브 제한 시간(3초) 안에 끝나게 짧게 끊는다."""
    return redis.Redis.from_url(os.environ["REDIS_URL"], socket_connect_timeout=1, socket_timeout=1)


def load(sid, user_id):
    """그 사용자의 세션. 없거나 만료됐거나 다른 사람 것이면 None."""
    raw = store().get(SESSION_KEY.format(sid))
    session = json.loads(raw) if raw else None
    return session if session and session.pop("user_id") == user_id else None


def save(sessions, gone, user_id):
    """쓴 세션은 TTL을 새로 잡아 저장하고(이어지는 질문의 이전 세션 포함), 끝난 세션은 지운다."""
    ttl = int(os.getenv("ASK_SESSION_TTL_SECONDS", "1800"))
    with store().pipeline() as tx:
        for sid, session in sessions.items():
            tx.set(SESSION_KEY.format(sid), json.dumps({**session, "user_id": user_id}, ensure_ascii=False), ex=ttl)
        for sid in gone:
            tx.delete(SESSION_KEY.format(sid))
        tx.execute()
