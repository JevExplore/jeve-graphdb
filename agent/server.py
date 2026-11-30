"""검색 에이전트 (#54). Spring이 질문과 되묻기 답을 보내면 검색 결과까지 만들어 돌려준다.

세션은 Redis에 두고, 요청이 55초 안에 끝까지 성공했을 때만 저장한다. 실패하면 세션이 요청 전 그대로라 같은 요청으로 다시 하면 된다.
notes, 되묻기 보기, rows에 실명이 들어가서 요청과 응답 본문은 로그에 남기지 않는다.
INTERNAL_API_TOKEN이 있으면 Spring이 보낸 X-Internal-Token 헤더와 같을 때만 받는다 (비어 있으면 로컬이라 안 본다).

    uvicorn agent.server:app --port 8000
"""
import hmac
import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from functools import cache

import openai
import redis
from dotenv import load_dotenv
from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse
from neo4j.exceptions import DriverError, Neo4jError
from pydantic import BaseModel

from cypher_conversion.run import run
from query_normalization import pipeline
from query_normalization.ask import apply_answers
from query_normalization.masking import ROOT
from text2cypher.answer import answer
from text2cypher.result import SHOW_ROWS

DEADLINE_SECONDS = 55
REQUIRED = ("DATA_DIR", "OPENAI_API_KEY", "JEV_API_KEY", "NEO4J_URI", "NEO4J_PASSWORD", "REDIS_URL")
STATUS = {"INVALID_PREVIOUS": 400, "INVALID_ANSWER": 400, "UNAUTHORIZED": 401, "SESSION_NOT_FOUND": 404,
          "UPSTREAM_FAILED": 502, "CONFIG_MISSING": 500}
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


class Answers(BaseModel):
    session_id: str
    answers: dict[str, list[int]]
    user_id: str


class Rejected(Exception):
    """잘못된 요청. 오류 키를 담는다."""


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/search/questions")
def post_question(body: Question, x_internal_token: str | None = Header(None)):
    def prepare():
        sessions = {}
        if previous := body.previous_session_id:
            prior = load(previous, body.user_id)
            if not prior or "decomposed" not in prior:
                raise Rejected("INVALID_PREVIOUS")
            sessions[previous] = prior
        return lambda s: pipeline.ask(body.question, previous, s), sessions

    return handle(prepare, body.user_id, x_internal_token)


@app.post("/search/answers")
def post_answers(body: Answers, x_internal_token: str | None = Header(None)):
    def prepare():
        session = load(body.session_id, body.user_id)
        if not session or not session["asked"]:
            raise Rejected("SESSION_NOT_FOUND")
        try:
            apply_answers(session["names"], session["asked"], body.answers)
        except ValueError:
            raise Rejected("INVALID_ANSWER") from None
        sessions = {body.session_id: session}
        if (previous := session["previous_id"]) and (prior := load(previous, body.user_id)):
            sessions[previous] = prior
        return lambda s: pipeline.reply(body.session_id, body.answers, s), sessions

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
    """pipeline 결과 → 화면에 보낼 모양. ready면 검색까지 하고, 검색 결과를 못 내면 그 세션은 버린다."""
    if got["status"] == "end":
        return {"status": "end", "guide": got["message"]}
    sid = got["session"]
    if got["status"] == "ask":
        return {"status": "ask", "session_id": sid, "questions": got["questions"]}
    result = got["result"]
    if result["fallback"]:
        found = answer(result)
        if found["status"] != "ok":
            sessions.pop(sid)
            return {"status": "end", "guide": found["message"]}
        searched = {k: found[k] for k in ("shape", "columns", "rows", "total")}
    else:
        rows = run(result)
        searched = {"shape": result["answer_shape"], "rows": rows[:SHOW_ROWS], "total": len(rows)}
    return {"status": "ready", "session_id": sid, "notes": got["notes"], **searched, "rows": plain(searched["rows"])}


def plain(rows):
    """Neo4j 날짜 값은 JSON에 넣을 수 있게 'YYYY-MM-DD' 글자로 바꾼다."""
    return json.loads(json.dumps(rows, ensure_ascii=False, default=lambda v: v.iso_format()))


def error(key):
    return JSONResponse({"error": key}, status_code=STATUS[key])


@cache
def store():
    return redis.Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)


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
