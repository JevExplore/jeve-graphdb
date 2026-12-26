"""검색 에이전트 (#54). Spring이 질문을 보내면 검색 결과까지 만들어 돌려준다.

세션은 Redis에 두고, 요청이 55초 안에 끝까지 성공했을 때만 저장한다. 실패하면 세션이 요청 전 그대로라 같은 요청으로 다시 하면 된다.
notes, rows에 실명이 들어가서 요청과 응답 본문은 로그에 남기지 않는다.
INTERNAL_API_TOKEN이 있으면 Spring이 보낸 X-Internal-Token 헤더와 같을 때만 받는다 (비어 있으면 로컬이라 안 본다).

    uvicorn agent.server:app --port 8000
"""
import contextvars
import hmac
import json
import logging
import math
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from functools import cache
from itertools import chain, islice, zip_longest
from time import monotonic, perf_counter
from typing import Annotated

import openai
import redis
from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, Header, Query
from fastapi.responses import JSONResponse
from neo4j.exceptions import ClientError, DriverError, Neo4jError
from pydantic import BaseModel, Field, model_validator

from agent import compare, examples, facets, graph, history, ranking, similar
from agent.order import arrange, of_cypher
from agent.period_filter import filterable, presets, with_period
from agent.response import End, Ready
from agent.result import details, related
from cypher_conversion.build import build_cypher, check_block, check_query
from cypher_conversion.graph_format import as_date
from cypher_conversion.run import run, run_cypher
from query_normalization import cache as llm_answers
from query_normalization import data, pipeline, recorded, timing
from query_normalization.data import ROOT
from query_normalization.matching import FIELDS
from text2cypher.answer import answer, count_total, period_unavailable, query_failure
from text2cypher.guard import TIMEOUT_SECONDS, CypherRejected, check_cypher, run_checked
from text2cypher.prompt import build_input
from text2cypher.result import SHOW_ROWS, BadShape, in_order, no_answer, shape_of, shaped

DEADLINE_SECONDS = 55
# 기간별 결과(#186)는 요청 시작부터 이 시간 안에 시작한 것만 돌린다. 근거 그래프를 만들 시간을 남기려고
PERIOD_SECONDS = 35
REQUIRED = ("DATA_DIR", "OPENAI_API_KEY", "JEV_API_KEY", "NEO4J_URI", "NEO4J_PASSWORD", "REDIS_URL")
GRAPH_REQUIRED = ("NEO4J_URI", "NEO4J_PASSWORD")
REPLAY_REQUIRED = ("NEO4J_URI", "NEO4J_PASSWORD", "REDIS_URL")
REFINE_REQUIRED = ("DATA_DIR", *REPLAY_REQUIRED)  # 조건 빼기, 더하기, 정렬 바꾸기는 LLM, Jev를 안 부른다
NEAR, NEAR_EACH = 6, 3  # 조건이 하나만 안 맞는 사람을 모두 몇 명, 조건마다 몇 명까지 보여 줄지
STATUS = {
    "INVALID_PREVIOUS": 400,
    "INVALID_CONDITION": 400,  # 조건 빼기, 더하기, 정렬 바꾸기: 그 세션에서 쓸 수 없는 key (#212, #222)
    "UNAUTHORIZED": 401,
    "SESSION_NOT_FOUND": 404,
    "NOT_FOUND": 404,
    # 다시 열기: 저장 기록을 지금 그래프로 다시 만들 수 없음. 다시 시도해도 같아서 502와 구분 (Spring SEARCH4091, jeve-server#143)
    "NOT_REPLAYABLE": 409,
    # 기간 다시 조회: 기간 필터 대상이 아니거나 이 작업(#186) 전에 저장된 Text2Cypher 기록이라 기간을 넣을 수 없음
    "PERIOD_UNAVAILABLE": 409,
    "UPSTREAM_FAILED": 502,
    "CONFIG_MISSING": 500,
}
# 외부 호출 실패와 시간 초과(TimeoutError는 OSError). Jev는 HTTP 오류를 RuntimeError로 올린다
UPSTREAM = (openai.APIError, Neo4jError, DriverError, redis.RedisError, OSError, RuntimeError)
# Text2Cypher가 답을 못 낸 이유 → 화면 안내 사유. 나머지(조회문을 못 만듦, 모양이 다름)는 too_complex, 키 없이 도는 모드는 사유 없음
END_REASONS = {"empty": "empty", "timeout": "timeout", "llm_timeout": "timeout", "needs_key": None}
SESSION_KEY = "ask:session:{}"
KST = timezone(timedelta(hours=9))  # 실행 환경 TZ와 상관없이 한국 날짜로 검색한다
PersonCode = Annotated[str, Field(pattern=r"^V[0-9]{1,10}$")]

load_dotenv(ROOT / ".env")
ranking.settings()  # RANK_* 값이 잘못됐으면 여기서 멈춘다. 놔두면 조용히 이름순이 된다
llm_answers.ttl()  # 잘못 적은 값이면 여기서 멈춘다. 놔두면 검색할 때마다 실패한다
log = logging.getLogger(__name__)
if recorded.enabled():
    log.warning("LLM_MODE=recorded: OpenAI, Jev를 부르지 않고 미리 적어 둔 정답으로만 답함")
    recorded.answers()  # 정답 파일(tests/)이 없는 배포 이미지면 여기서 멈춘다. 놔두면 질문마다 외부 장애(UPSTREAM_FAILED)처럼 보인다
executor = ThreadPoolExecutor()
app = FastAPI()


class Question(BaseModel):
    question: str
    previous_session_id: str | None = None
    user_id: str


class PeriodRange(BaseModel):
    """화면에서 직접 고른 기간 (#186). from <= to."""
    since: str = Field(alias="from", pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    until: str = Field(alias="to", pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")

    @model_validator(mode="after")
    def ordered(self):
        for day in (self.since, self.until):
            as_date(day)  # 2024-02-30 같은 없는 날짜는 ValueError → 422
        if self.since > self.until:
            raise ValueError("from이 to보다 늦다")
        return self


class Replay(BaseModel):
    questions: list[str] = Field(default_factory=list, max_length=100)
    cypher: str = Field(max_length=10_000)
    cypher_params: dict = Field(default_factory=dict)
    user_id: str = Field(max_length=128)
    period: PeriodRange | None = None


class GraphQuery(BaseModel):
    session_id: str = Field(max_length=128)
    question: str = Field(max_length=500)
    result_people: list[PersonCode] = Field(default_factory=list, max_length=500)
    excluded: list[PersonCode] = Field(default_factory=list, max_length=500)
    user_id: str = Field(max_length=128)


class SimilarTo(BaseModel):
    result_people: list[PersonCode] = Field(default_factory=list, max_length=500, description="지금 검색 결과의 사람. 이 중 비슷한 사람을 먼저 보여 준다")
    user_id: str = Field(max_length=128)


class Comparison(BaseModel):
    people: list[PersonCode] = Field(min_length=2, max_length=5, description="비교할 사람. 표의 칸이 이 순서로 온다")
    user_id: str = Field(max_length=128)

    @model_validator(mode="after")
    def different(self):
        if len(set(self.people)) < len(self.people):
            raise ValueError("같은 사람이 두 번 들어 있다")
        return self


class Refine(BaseModel):
    """remove, add, order 중 하나만."""
    session_id: str = Field(max_length=128)
    remove: str | None = Field(None, max_length=32, description="빼거나 넓힐 조건. 앞 응답 conditions의 key")
    add: str | None = Field(None, max_length=32, description="더할 조건. 앞 응답 suggestions의 key")
    order: str | None = Field(None, max_length=32, description="바꿀 정렬 기준. 앞 응답 orders의 key")
    user_id: str = Field(max_length=128)

    @model_validator(mode="after")
    def one(self):
        if sum(v is not None for v in (self.remove, self.add, self.order)) != 1:
            raise ValueError("remove, add, order 중 하나만 보낸다")
        return self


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
    if missing := missing_settings(REQUIRED):
        log.error("설정 없음: %s", ", ".join(missing))
        return JSONResponse({"status": "unavailable"}, status_code=503)
    try:
        probe().ping()
    except (redis.RedisError, OSError, ValueError) as e:  # ValueError: REDIS_URL 형식 오류
        log.warning("세션 Redis 연결 실패: %s", type(e).__name__)
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return {"status": "ok"}


@app.post("/search/questions", responses={200: {"model": Ready | End}})
def post_question(body: Question, x_internal_token: str | None = Header(None), x_eval_timings: str | None = Header(None)):
    def prepare():
        sessions = {}
        if previous := body.previous_session_id:
            prior = load(previous, body.user_id)
            if not prior or "question" not in prior:  # 이름을 가리던 때의 옛 세션에는 원문 질문이 없다
                raise Rejected("INVALID_PREVIOUS")
            sessions[previous] = prior
        return lambda s, today: noted(pipeline.ask(body.question, previous, s, today), body.user_id), sessions

    return handle(prepare, body.user_id, x_internal_token, timed=x_eval_timings == "1")


@app.post("/search/refine", responses={200: {"model": Ready}})
def post_refine(body: Refine, x_internal_token: str | None = Header(None)):
    """앞 검색에서 조건 하나를 빼거나 더하거나, 정렬 기준만 바꿔 다시 검색한다 (#212, #222). LLM과 Jev를 부르지 않는다.
    question은 바꾼 내용("Kafka 조건 빼기", "이름순으로 보기")이고, 질문 기록에 이 질문으로 남긴다."""
    def prepare():
        prior = load(body.session_id, body.user_id)
        if not prior or "question" not in prior:
            raise Rejected("SESSION_NOT_FOUND")

        def refine(sessions, today):
            if not (got := pipeline.refine(body.session_id, body.remove, sessions) if body.remove else picked(body, sessions)):
                raise Rejected("INVALID_CONDITION")
            return got
        return refine, {body.session_id: prior}

    got = handle(prepare, body.user_id, x_internal_token, required=REFINE_REQUIRED)
    return got if isinstance(got, JSONResponse) else {**got, "question": got["cypher_params"]["result"]["question"]}


@app.get("/search/examples")
def get_examples(x_internal_token: str | None = Header(None)):
    """검색 홈과 안내에 보여 줄 예시 질문 (#222). 이력을 아직 못 읽었으면 빈 목록이다."""
    return dispatch(lambda: {"questions": examples.questions(base_date(dictionary=True))}, x_internal_token, required=("DATA_DIR", *GRAPH_REQUIRED))


@app.post("/search/replay")
def post_replay(body: Replay, x_internal_token: str | None = Header(None)):
    """저장된 cypher와 cypher_params로 결과를 다시 만들고 새 세션을 발급한다 (명세 8절)."""
    res = dispatch(lambda: replayed(body), x_internal_token, required=REPLAY_REQUIRED)
    if isinstance(res, JSONResponse):
        return res
    out, sid, session = res
    try:
        save({sid: session}, (), body.user_id)
    except UPSTREAM as e:
        log.warning("외부 호출 실패: %s", type(e).__name__)
        return error("UPSTREAM_FAILED")
    return out


@app.get("/graph/nodes/{node_id}/neighbors")
def get_neighbors(
    node_id: str,
    user_id: str,
    limit: int = Query(graph.DEFAULT_LIMIT, ge=1, le=graph.MAX_LIMIT),
    x_internal_token: str | None = Header(None),
):
    def work():
        if node_id[:1] not in graph.KIND_OF:
            raise graph.NotFound(node_id)
        return graph.neighbors(node_id, limit=limit, today=base_date())

    return dispatch(work, x_internal_token, required=GRAPH_REQUIRED)


@app.post("/graph/query")
def post_graph_query(
    body: GraphQuery,
    background_tasks: BackgroundTasks,
    x_internal_token: str | None = Header(None),
):
    def work():
        prior = load(body.session_id, body.user_id)
        if not prior or "question" not in prior:
            raise Rejected("SESSION_NOT_FOUND")
        today = base_date(dictionary=True)
        with llm_answers.using(store()):
            found = graph.query_graph(
                body.session_id,
                body.question,
                prior,
                body.result_people,
                body.excluded,
                today=today,
                ask=lambda *args: noted(pipeline.ask(*args, today), body.user_id),
                run_query=run,
                fallback_answer=answered,
                build_evidence=related,
            )
            if found["items"]:  # 비어 있어도 사람을 숨겼거나 인원만 묻는 질문일 수 있어, 저장해 둔 답은 지우지 않는다
                llm_answers.settle(True)
            return found

    got = dispatch(work, x_internal_token, required=REQUIRED)
    if not isinstance(got, JSONResponse):
        background_tasks.add_task(touch, body.session_id)
    return got


@app.get("/graph/people/{person_id}/projects")
def get_person_projects(
    person_id: str,
    user_id: str,
    session_id: str | None = None,
    program_code: str | None = None,
    x_internal_token: str | None = Header(None),
):
    required = (*GRAPH_REQUIRED, "REDIS_URL") if session_id is not None else GRAPH_REQUIRED

    def work():
        if session_id is not None and not load(session_id, user_id):
            raise Rejected("SESSION_NOT_FOUND")
        got = graph.person_projects(person_id, program_code=program_code)
        try:
            now = history.work(person_id, base_date())
        except UPSTREAM as e:  # 곁들이는 정보라 상세를 막지 않는다
            log.warning("투입 상태를 못 읽음: %s", type(e).__name__)
            now = None
        if now is None:
            return got
        names = [h["name"] for h in got["history"] if h["code"] in now["projects"] and h["name"]]
        return {**got, "busy": now["busy"], "current_projects": names, "next_start": now["next_start"]}

    return dispatch(work, x_internal_token, required=required)


@app.post("/graph/people/{person_id}/similar")
def post_similar(person_id: str, body: SimilarTo, x_internal_token: str | None = Header(None)):
    """경력이 비슷한 사람 5명 (#224). 메모리에 읽어 둔 이력으로 계산해서 그래프를 조회하지 않는다. 이력을 아직 못 읽었으면 502다."""
    def work():
        if (found := similar.similar(person_id, body.result_people, base_date())) is None:
            raise graph.NotFound(person_id)
        return {"people": found}
    return dispatch(work, x_internal_token, required=GRAPH_REQUIRED)


@app.post("/graph/people/compare")
def post_compare(body: Comparison, x_internal_token: str | None = Header(None)):
    """고른 사람 2~5명 비교 (#226). 이력을 아직 못 읽었으면 502다."""
    return dispatch(lambda: compare.compare(body.people, base_date()), x_internal_token, required=GRAPH_REQUIRED)


def picked(body, sessions):
    """조건 더하기나 정렬 바꾸기. 사람을 찾은 조건 블록 질문에서만 된다. 쓸 수 없는 key면 None."""
    result = sessions[body.session_id].get("result") or {}
    if result.get("fallback") or (result.get("answer_shape") or {}).get("type") != "find":
        return None
    if not (known := history.current()):  # 서버가 막 떠서 이력을 읽는 중. 잠시 뒤 다시 하면 된다
        raise RuntimeError("이력을 아직 못 읽음")
    if body.add:
        found = facets.condition(body.add, known.names)
        return found and pipeline.add(body.session_id, *found, sessions)
    question = facets.order_question(body.order or "", result["blocks"], known.names)
    return question and pipeline.sort(body.session_id, None if body.order == facets.DEFAULT else body.order, question, sessions)


def missing_settings(required):
    optional = recorded.KEYS if recorded.enabled() else ()
    return [k for k in required if k not in optional and not os.getenv(k)]


def dispatch(work, token, required=REQUIRED):
    """내부 토큰·설정 확인 후 제한 시간 안에 work를 실행한다."""
    if not authorized(token):
        return error("UNAUTHORIZED")
    if missing := missing_settings(required):
        log.error("설정 없음: %s", ", ".join(missing))
        return error("CONFIG_MISSING")
    future = executor.submit(work)
    try:
        return future.result(timeout=DEADLINE_SECONDS)
    except TimeoutError:
        future.cancel()
        log.warning("외부 호출 실패: TimeoutError")
        return error("UPSTREAM_FAILED")
    except Rejected as e:
        return error(str(e))
    except graph.NotFound:
        return error("NOT_FOUND")
    except UPSTREAM as e:
        log.warning("외부 호출 실패: %s", type(e).__name__)
        return error("UPSTREAM_FAILED")


def handle(prepare, user_id, token, timed=False, required=REQUIRED):
    """prepare는 (pipeline 호출, Redis에서 꺼낸 세션). 55초 안에 끝까지 성공했을 때만 세션을 저장한다.
    timed(평가 요청)면 단계별 소요 시간을 응답 timings에 붙인다. 검색 동작은 같고, 모델을 재는 것이라 저장한 LLM 답을 쓰지 않는다 (#217)."""
    def work():
        started = monotonic()
        with llm_answers.using(None if timed else store()), timing.collect(timed) as timings:
            with timing.measure("prepare"):
                call, sessions = prepare()
                loaded = set(sessions)
                today = base_date(dictionary=True)
            with timing.measure("interpret"):
                got = call(sessions, today)
            body = shown(got, sessions, today, deadline=started + PERIOD_SECONDS)
        if timings is not None:
            body = {**body, "timings": timing.summary(timings)}
        return body, sessions, loaded

    started = perf_counter() if timed else None  # 평소 요청은 시계를 읽지 않는다
    result = dispatch(work, token, required=required)
    if isinstance(result, JSONResponse):
        return result
    body, sessions, loaded = result
    if started is not None:  # 스레드 풀 대기까지 넣어 세션 저장 전까지의 서버 시간
        body["timings"]["total"] = round(perf_counter() - started, 3)
    try:
        save(sessions, loaded - sessions.keys(), user_id)
    except UPSTREAM as e:
        log.warning("외부 호출 실패: %s", type(e).__name__)
        return error("UPSTREAM_FAILED")
    return body


def authorized(token):
    expected = os.getenv("INTERNAL_API_TOKEN")
    return not expected or hmac.compare_digest((token or "").encode(), expected.encode())


def noted(got, user_id):
    """질문을 해석한 결과에서 남길 것. 검색할 수 없게 끝났으면 쓴 LLM 답을 버린다 (#217). 저장은 검색해서 결과가 나온 뒤에 한다.
    지시를 바꾸려는 질문이면 누가 보냈는지만 남긴다. 질문 원문은 로그에 남기지 않는다 (#211)."""
    if got["status"] != "ready":
        llm_answers.settle(False)
    if got.get("reason") == "blocked":
        log.warning("처리하지 않은 질문: reason=blocked user_id=%s", user_id)
    return got


def answered(result, today):
    """Text2Cypher 검색. 답이 나왔을 때만 질문 해석과 조회문을 저장한다 (#217)."""
    found = answer(result, today)
    llm_answers.settle(found["status"] == "ok" and somebody(found["rows"]))
    return found


def somebody(rows):
    """맞는 사람이 있는 답인지. 사람 목록이나 항목별 세기는 줄이 있으면, 인원과 평균은 센 사람이 0이 아니면 있다."""
    return bool(rows) and not (len(rows) == 1 and 0 in (rows[0].get("count"), rows[0].get("people")))


def shown(got, sessions, today, deadline=None):
    """pipeline 결과 → 화면에 보낼 모양. ready면 검색까지 하고, 검색 결과를 못 내면 그 세션은 버린다.
    기간은 실제 오늘 기준으로 계산한다.
    기간 필터 대상이면 전체, 최근 1·3·5년 결과(periods)도 같이 만든다 (#186). deadline(monotonic) 뒤에 시작할 기간은 null."""
    if got["status"] == "end":
        return {"status": "end", "reason": got["reason"], "guide": got["message"], "not_found": got.get("not_found", [])}
    sid = got["session"]
    result, buttons = got["result"], facets.NONE  # Text2Cypher 답은 화면에 사람 목록이 없어서 버튼도 없다
    deadline = monotonic() + PERIOD_SECONDS if deadline is None else deadline
    if result["fallback"]:
        with timing.measure("query"):
            found = answered(result, today)
        if found["status"] != "ok":
            sessions.pop(sid)
            return {"status": "end", "reason": END_REASONS.get(found["reason"], "too_complex"), "guide": found["message"], "not_found": []}
        searched = {k: found[k] for k in ("shape", "columns", "rows", "total")}
        cypher, params, ids, crowded = found["cypher"], build_input(result, today)[1], [], []
        order = of_cypher(found["rows"], cypher)
        unavailable = period_unavailable(result, cypher)
        # answer()가 준 줄이 전부일 때만 전체 사람 id를 안다
        all_ids = person_ids(found["rows"]) if found["total"] is not None and found["total"] <= len(found["rows"]) else None
        periods = None
        if not unavailable:
            with timing.measure("periods"):
                periods = period_results(searched, all_ids, today, deadline,
                                         fallback_period(cypher, params, result.get("answer_shape")))
    else:
        with timing.measure("query"):
            cypher, params = build_cypher(result, today)
            rows = run_cypher(cypher, params)
        llm_answers.settle(somebody(rows))
        with timing.measure("rank"):
            rows, order = arrange(rows, result, today)
            buttons = facets.choices(rows, result, today)
        searched = {"shape": result["answer_shape"], "rows": rows[:SHOW_ROWS], "total": len(rows)}
        unavailable = filterable(result)
        periods = None
        if not unavailable:
            with timing.measure("periods"):
                periods = period_results(searched, person_ids(rows), today, deadline, rule_period(result, today))
        ids, crowded = graph_people(searched, periods)
    with timing.measure("evidence"):
        added, notes = details(result, ids, today)
    session = {k: v for k, v in sessions[sid].items() if k != "result"}  # result는 바로 옆에 있다
    return {"status": "ready", "session_id": sid, "notes": got["notes"] + notes + crowded, **searched, "rows": plain(searched["rows"]), "order": order,
            "periods": plain(periods), "period_unavailable": unavailable, **buttons, **relaxed(searched, session, today, deadline),
            **added, "cypher": cypher, "cypher_params": {**params, "result": result, "session": session, "notes": got["notes"]}}


def relaxed(searched, session, today, deadline):
    """답이 적으면 조건을 하나씩 빼거나 넓혔을 때의 인원과, 그때 새로 나오는 사람 {"conditions", "near"} (#212, #222).
    사람 찾기는 FEW명 미만이면, 세기와 순위는 0명이면 만든다. 답이 충분하거나 뺄 조건이 없으면 둘 다 빈 목록.
    곁들이는 안내라 답은 이미 나온 것을 그대로 준다. 시간이 다 됐거나 센 것까지만 주고, 오래 걸린 조건은 그것만 뺀다."""
    found, finding = headcount(searched["shape"], searched["rows"]), searched["shape"]["type"] == "find"
    if found is None or found >= (facets.FEW if finding else 1):
        return {"conditions": [], "near": []}

    kept = set(person_ids(searched["rows"]))

    def one(change):
        if monotonic() > deadline:
            return None
        query = change["result"] if finding else counted(change["result"])
        try:
            return query, run_cypher(*build_cypher(query, today))
        except ClientError as e:
            if query_failure(e) is None:
                raise
            return None

    got = []
    try:
        changes = pipeline.removable(session)
        with ThreadPoolExecutor(max_workers=max(len(changes), 1)) as pool:  # 한 번에 돌려서 늘어나는 시간이 쿼리 한 번 정도다
            for change, running in zip(changes, [pool.submit(one, c) for c in changes]):
                if (searched_again := running.result()) is None:
                    continue
                query, rows = searched_again
                # 프로젝트의 도메인이 고객사의 도메인과 다르면 넓혀도 지금 결과가 빠진다. "전체로 보기"가 아니라서 안 보여 준다
                if change["broader"] and not kept <= set(person_ids(rows)):
                    continue
                # 풀어도 그대로면 고를 까닭이 없다. 0명일 때 빼기만은 남긴다. 하나를 빼고 나서 더 뺄 수 있다
                if headcount(query["answer_shape"], rows) > found or not (found or change["broader"]):
                    got.append((change, query, rows))
    except UPSTREAM as e:
        log.warning("조건별 인원을 세지 못함: %s", type(e).__name__)
    return {"conditions": [{"key": c["key"], "label": c["label"], "broader": c["broader"], "total": headcount(query["answer_shape"], rows)}
                           for c, query, rows in got],
            "near": nearby(got, kept, today) if finding else []}


def nearby(got, found, today):
    """조건이 하나만 안 맞는 사람 [{"person_id", "person_name", "missing", "reasons"?, "weak"?, "busy"}]. missing은 conditions의 key.
    기간, 횟수, 고객사 넓히기, 나머지 조건 차례로 풀어 보고, 조건마다 추천순 앞사람부터 담는다."""
    out, seen = [], set(found)
    for change, query, rows in sorted(got, key=lambda g: g[0]["step"]):
        rows, _ = arrange([r for r in rows if r["person_id"] not in seen], query, today)
        for row in rows[:NEAR_EACH]:
            seen.add(row["person_id"])
            out.append({**row, "missing": change["key"], "busy": history.busy(row["person_id"], today)})
    return out[:NEAR]


def counted(result):
    """몇 명인지만 세는 검색. 순위는 빼고 보면 나올 줄 수(n명까지)를 센다."""
    return result if result["answer_shape"]["type"] == "top_n" else {**result, "answer_shape": {"type": "count"}}


def headcount(shape, rows):
    """사람을 찾거나 세는 답의 인원. 항목별 세기, 평균처럼 인원이 답이 아니면 None."""
    if shape["type"] in ("find", "top_n"):
        return len(rows)
    return rows[0]["count"] if shape["type"] == "count" and rows else None


def period_results(searched, all_ids, today, deadline, run_period):
    """{"all", "y1", "y3", "y5"}마다 {from, to, total, rows, person_ids}. 전체는 이미 돌린 결과(searched, all_ids) 그대로.
    run_period(from, to, 남은 초)는 {total, rows, person_ids} 또는 못 돌렸으면 None. 시간이 다 됐거나 못 돌린 기간은 그 칸만 null.
    최근 1·3·5년은 동시에 돌린다 (늘어나는 시간이 쿼리 한 번 정도)."""
    out = {"all": {"from": None, "to": None, "total": searched["total"], "rows": searched["rows"], "person_ids": all_ids}}
    recent = {key: span for key, span in presets(today).items() if span[0] is not None}

    def one(since, until):
        remaining = deadline - monotonic()
        return run_period(since, until, remaining) if remaining > 0 else None

    with ThreadPoolExecutor(max_workers=len(recent)) as pool:
        # 단계별 시간 기록(timing)이 스레드 안에서도 이어지게 context를 복사해서 넘긴다
        running = {key: pool.submit(contextvars.copy_context().run, one, *span) for key, span in recent.items()}
    for key, (since, until) in recent.items():
        got = running[key].result()  # 장애(Neo4j 연결 실패 등)는 여기서 그대로 올라간다
        out[key] = {"from": since, "to": until, **got} if got is not None else None
    return out


def person_ids(rows):
    """결과 줄의 사람 id (처음 나온 순서). 화면은 기간 결과에 없는 결과 인물을 숨기는 데 쓴다 (100줄로 자르기 전 전체)."""
    return list(dict.fromkeys(r["person_id"] for r in rows if isinstance(r, dict) and r.get("person_id")))


def rule_period(result, today):
    """조건 블록 질문의 기간 하나. 블록에 기간을 넣고 Cypher를 다시 만든다 (LLM은 안 부른다)."""
    def run(since, until, remaining):
        dated = with_period(result, since, until)
        cypher, params = build_cypher(dated, today)
        try:
            rows, _ = arrange(run_cypher(cypher, params), dated, today)
        except ClientError as e:
            if query_failure(e) is None:  # 장애는 넘긴다. 쿼리 탓(시간 초과 등)이면 그 기간만 비운다
                raise
            return None
        return {"total": len(rows), "rows": rows[:SHOW_ROWS], "person_ids": person_ids(rows)}
    return run


def fallback_period(cypher, params, answer_shape, saved=False):
    """Text2Cypher 질문의 기간 하나. 같은 Cypher에 $period_from, $period_to 값만 바꿔 실행한다 (#185)."""
    def run(since, until, remaining):
        given = {**params, "period_from": since, "period_to": until}
        try:
            got = fallback_rows(cypher, given, answer_shape, monotonic() + min(TIMEOUT_SECONDS, remaining), saved)
            return {"total": got["total"], "rows": got["rows"], "person_ids": got["person_ids"]}
        except (CypherRejected, BadShape):
            return None
        except ClientError as e:
            if query_failure(e) is None:
                raise
            return None
    return run


def fallback_rows(cypher, params, answer_shape, deadline=None, saved=False):
    """Text2Cypher 결과 {shape, columns, rows, total}. 0건이면 표만 (answer(), 다시 열기와 같은 검사).
    deadline(monotonic)이 없으면 실행, 전체 수 세기를 합쳐 TIMEOUT_SECONDS.
    person_ids는 행 상한에 안 걸렸을 때만 전체 사람 id, 걸렸으면 None (화면이 참여 선 기준으로 거름)."""
    if deadline is None:
        deadline = monotonic() + TIMEOUT_SECONDS
        rows, cut, columns = run_checked(cypher, params, include_columns=True)
    else:
        rows, cut, columns = run_checked(cypher, params, timeout=max(deadline - monotonic(), 0.1), include_columns=True)
    counting = (answer_shape or {}).get("type") == "count"
    if not counting and (not rows or (not cut and no_answer(rows))):
        return {"shape": shape_of(columns, [], answer_shape, saved=saved), "columns": columns, "rows": [], "total": 0,
                "person_ids": []}
    rows = in_order(rows, cypher)
    out = shaped(rows, answer_shape, total=None, saved=saved)
    out["total"] = count_total(cypher, params, deadline - monotonic()) if cut else len(rows)
    return {**{k: out[k] for k in ("shape", "columns", "rows", "total")}, "person_ids": None if cut else person_ids(rows)}


def graph_people(searched, periods):
    """근거 그래프와 카드에 담을 사람과 안내. 근거 그래프는 이 사람들로 한 번만 만들고, 기간을 바꿔도 다시 만들지 않는다.
    전체 결과와 기간별 결과의 앞사람을 번갈아 100명(SHOW_ROWS)까지 담아서, 사람이 많아도 어느 기간이든 목록 앞쪽 사람은 그래프에 있다 (#204).
    순서는 전체 결과 순서이고, 기간별 결과에만 있는 사람은 그 뒤다."""
    tabs = [got for got in (periods or {}).values() if got]
    lists = [[r["person_id"] for r in rows if "person_id" in r] for rows in (searched["rows"], *(got["rows"] for got in tabs))]
    turns = dict.fromkeys(i for turn in zip_longest(*lists) for i in turn if i)
    chosen = set(islice(turns, SHOW_ROWS))
    ids = [i for i in dict.fromkeys(chain(*lists)) if i in chosen]
    everyone = max(searched["total"], len({i for got in tabs for i in got["person_ids"]})) if ids else 0
    if everyone <= SHOW_ROWS:
        return ids, []
    note = f"사람이 많아 관계 그래프에는 {everyone}명 중 {SHOW_ROWS}명만 보여 드려요."
    return ids, [f"{note} 기간마다 목록 앞쪽 사람부터 담았어요." if tabs else note]


def _valid_leaf_value(value):
    return (
        isinstance(value, dict)
        and isinstance(value.get("codes"), list)
        and all(isinstance(c, str) for c in value["codes"])
    )


def _valid_value_object(value):
    if not isinstance(value, dict):
        return False
    # value_objects()는 "values" 칸이 있으면 그 값을 그대로 순회한다. null이어도 칸이 있으면 목록이어야 한다
    if "values" in value:
        items = value["values"]
        return isinstance(items, list) and all(_valid_leaf_value(v) for v in items)
    return _valid_leaf_value(value)


def _valid_period(period):
    if not isinstance(period, dict) or not isinstance(period.get("kind"), str):
        return False
    if any(isinstance(v, (list, dict, set)) for v in period.values()):
        return False
    for key in ("from", "to"):
        val = period.get(key)
        if val is not None:
            if not isinstance(val, str):
                return False
            try:
                as_date(val)
            except (ValueError, TypeError):
                return False
    if period["kind"] == "recent_years":
        val = period.get("value")
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or not (0 < val <= 200):
            return False
    return True


def _valid_decided_item(item):
    if not isinstance(item, dict) or item.get("field") not in FIELDS:
        return False
    # pipeline.remember()가 남기는 모양: 사업·프로젝트는 판정 뒤 서로 바뀔 수 있고(projects.target), 나머지는 같은 칸.
    # 이어지는 질문이 block[hit["to"]]로 다시 쓰므로 없거나 엉뚱하면 KeyError가 난다
    field = item["field"]
    allowed = ("program", "project") if field in ("program", "project") else (field,)
    if item.get("to") not in allowed:
        return False
    val = item.get("value")
    if (
        not isinstance(val, dict)
        or not isinstance(val.get("text"), str)
        or not isinstance(val.get("codes"), list)
        or not all(isinstance(c, str) for c in val["codes"])
    ):
        return False
    if isinstance(val.get("conditions"), (list, dict, set)):
        return False
    clients = item.get("clients", ())
    return isinstance(clients, (list, tuple)) and all(isinstance(c, str) for c in clients)


def _valid_or_group(block):
    """"또는" 묶음 번호 (#142). Text2Cypher 기록은 check_block을 거치지 않아 여기서 본다 (리스트면 묶음을 만들다 TypeError)."""
    group = block.get("or_group")
    return group is None or (type(group) is int and group >= 1)


def _valid_conditions(block):
    """블록이나 비교 블록 한쪽의 값, 기간이 화면 표시(context, 이어 묻기)가 읽는 모양인지."""
    if any((val := block.get(kind)) is not None and not _valid_value_object(val) for kind in FIELDS):
        return False
    return (per := block.get("period")) is None or _valid_period(per)


def _valid_compare(block):
    """비교 블록 (#129). Text2Cypher 기록은 check_block을 거치지 않아 left, right가 깨져 있으면 조회 뒤 context()에서 500이 난다.
    check_block은 Cypher에 쓰는 칸만 보므로 left, right도 일반 블록과 같은 모양 검사를 한다."""
    try:
        check_block(block)
    except ValueError:
        return False
    return all(_valid_conditions(block[side]) for side in ("left", "right"))


def _valid_earlier(block):
    """이어 묻기 때 다시 정규화할 분해 결과 블록. 비교 블록은 left, right가 블록처럼 dict여야 matching이 읽는다."""
    if not isinstance(block, dict) or not _valid_or_group(block):
        return False
    return block.get("type") != "compare" or all(isinstance(block.get(side), dict) for side in ("left", "right"))


def _validate_replay_metadata(result, session):
    """저장된 result·session의 중첩 필드를 DB 실행 전에 검증해 손상된 기록이 500으로 새지 않게 한다."""
    if not isinstance(result, dict) or not isinstance(session, dict):
        return False
    fallback = result.get("fallback")
    if fallback is not None and not isinstance(fallback, (bool, dict)):
        return False
    answer_shape = result.get("answer_shape")
    if answer_shape is not None and (
        not isinstance(answer_shape, dict) or not isinstance(answer_shape.get("type"), str)
    ):
        return False
    blocks = result.get("blocks")
    if not isinstance(blocks, list):
        return False
    for b in blocks:
        if not isinstance(b, dict) or not isinstance(b.get("type"), str):
            return False
        if not _valid_conditions(b):
            return False
        if not _valid_or_group(b):
            return False
        if b["type"] == "compare" and not _valid_compare(b):
            return False
    if not isinstance(session.get("question"), str) or not isinstance(session.get("decomposed"), dict):
        return False
    # 분해 결과는 새 세션에 그대로 저장되어 이어 묻기 때 다시 정규화된다 (matching.match가 or_group으로 묶음을 만든다)
    earlier = session["decomposed"].get("blocks", [])
    if not isinstance(earlier, list) or not all(_valid_earlier(b) for b in earlier):
        return False
    decided = session.get("decided", [])
    return isinstance(decided, list) and all(_valid_decided_item(item) for item in decided)


def replayed(body):
    """저장된 cypher·cypher_params를 읽기 전용으로 재실행해 ready 응답과 새 세션을 만든다.

    조건 블록 질의는 저장된 문자열 대신 result에서 build_cypher로 다시 만들어 실행하고,
    fallback 질의는 run_checked(READ_ACCESS·행 상한·단일 시간 예산)로 실행한다.
    조건 블록은 처음 검색(shown)과 같이 run_cypher로 한 번 조회해 전체 건수를 유지한다.

    period가 없으면 처음 검색처럼 기간별 결과(periods)까지 만든다. 있으면 그 기간 결과만 rows, total, people, evidence에
    채우고 periods는 null (#186). 조건 블록은 블록에 기간을 넣어 다시 만들고, Text2Cypher는 저장된 Cypher에 기간 값만 넣는다.
    기간을 넣을 수 없는 기록(대상 아님, $period_from 없는 옛 Text2Cypher 기록)에 period가 오면 PERIOD_UNAVAILABLE.
    """
    started = monotonic()
    params = dict(body.cypher_params or {})
    result = params.pop("result", None)
    session = params.pop("session", None)
    stored_notes = params.pop("notes", None)
    if not _validate_replay_metadata(result, session):
        raise Rejected("NOT_REPLAYABLE")

    initial_notes = [n for n in stored_notes if isinstance(n, str)] if isinstance(stored_notes, list) else []
    today = base_date()
    fallback = bool(result.get("fallback"))
    unavailable = period_unavailable(result, body.cypher) if fallback else filterable(result)
    period = (body.period.since, body.period.until) if body.period else None
    if period and unavailable:
        raise Rejected("PERIOD_UNAVAILABLE")
    deadline = started + PERIOD_SECONDS
    opened, buttons = result, facets.NONE  # opened는 기간을 넣기 전

    try:
        if fallback:
            if "today" in params or "$today" in body.cypher:
                params["today"] = today
            if "$period_from" in body.cypher:
                params["period_from"], params["period_to"] = period or (None, None)
            answer_shape = result.get("answer_shape")
            searched = fallback_rows(body.cypher, params, answer_shape, saved=True)
            all_ids = searched.pop("person_ids")
            ids, crowded, order = [], [], of_cypher(searched["rows"], body.cypher)
            periods = None if period or unavailable else period_results(
                searched, all_ids, today, deadline, fallback_period(body.cypher, params, answer_shape, saved=True))
        else:
            # 처음 검색(shown)과 같은 실행 경로: 한 번 조회해 전체 건수를 그대로 세고, 화면에는 SHOW_ROWS줄만.
            # 쿼리는 저장된 문자열이 아니라 build_cypher로 다시 만든 것이라 검사는 방어용으로 한 번 더
            if period:
                check_query(result)  # 기간을 넣은 뒤에는 조건 없는 기록도 조건이 있어 보인다 (#209)
                result = with_period(result, *period)
            cypher, rebuilt_params = build_cypher(result, today)
            check_cypher(cypher, rebuilt_params)
            rows, order = arrange(run_cypher(cypher, rebuilt_params), result, today)
            buttons = facets.choices(rows, result, today)
            shape = result.get("answer_shape") or {"type": "find"}
            searched = {"shape": shape, "rows": rows[:SHOW_ROWS], "total": len(rows)}
            periods = None if period or unavailable else period_results(
                searched, person_ids(rows), today, deadline, rule_period(result, today))
            ids, crowded = graph_people(searched, periods)
    except (CypherRejected, BadShape, ValueError) as e:
        # 저장 쿼리가 검사에 걸리거나 지금 그래프 구조·모양과 안 맞음 → 다시 시도해도 같음. Neo4j 일시 실패·시간 초과는 UPSTREAM_FAILED 그대로
        log.warning("저장된 쿼리 재실행 거부: %s", type(e).__name__)
        raise Rejected("NOT_REPLAYABLE") from None

    added, notes = details(result, ids, today)
    sid = str(uuid.uuid4())
    rebuilt = {k: v for k, v in session.items() if k != "user_id"}
    rebuilt["previous_id"] = None
    # 기간을 골라 연 결과는 화면에서 고른 기간 때문에 0명일 수 있어 조건 탓으로 보여 주지 않는다
    less = {"conditions": [], "near": []}
    try:
        found = headcount(searched["shape"], searched["rows"])
        if not fallback and not period and found is not None and found < facets.FEW:
            base_date(dictionary=True)  # 이름을 다시 찾아야 해서, 여기서만 사전 판을 본다
            less = relaxed(searched, rebuilt, today, deadline)
    except (KeyError, TypeError, AttributeError, *UPSTREAM) as e:  # 깨진 분해 결과(decomposed)나 사전 장애. 결과는 그대로 보여 준다
        log.warning("저장된 조건을 나누지 못함: %s", type(e).__name__)
    body_out = {
        "status": "ready",
        "session_id": sid,
        "notes": initial_notes + notes + crowded,
        **searched,
        "rows": plain(searched["rows"]),
        "order": order,
        "periods": plain(periods),
        "period_unavailable": None if period else unavailable,
        **buttons,
        **less,
        **added,
    }
    return body_out, sid, {**rebuilt, "result": opened}


def base_date(dictionary=False):
    """검색 기준일. 그래프 Meta.base_date(데이터 기준일)가 아니라 한국 시간 기준 오늘('YYYY-MM-DD')이다.
    Meta는 캐시 판단에만 읽는다. 전체 적재(loaded_at)뿐 아니라 outbox 부분 적재(patched_at)로 사람이 바뀌었을 때도 이름 목록 캐시를 새로 읽게 한다.
    사전 판(RDS)이 바뀌어도 사전을 새로 읽는데, 질문을 정규화하는 경로(dictionary=True)만 본다.
    추천순에 쓰는 이력(agent/history.py)도 그래프가 바뀌었으면 여기서 뒤로 돌려 새로 읽고, 비슷한 사람을 찾을 준비도 이어서 해 둔다."""
    rows = run_cypher("MATCH (m:Meta) RETURN m.loaded_at AS loaded_at, m.patched_at AS patched_at LIMIT 1", {})
    today = datetime.now(KST).date().isoformat()
    history.refresh(str(rows), lambda known: similar.vectors(known, today))
    data.version.set(str((rows, data.dictionary_revision() if dictionary else None)))
    return today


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


def touch(sid):
    """기존 세션 내용은 건드리지 않고 TTL만 연장한다. 만료·삭제된 세션은 되살리지 않고, 실패해도 로그만 남긴다."""
    ttl = int(os.getenv("ASK_SESSION_TTL_SECONDS", "1800"))
    try:
        store().expire(SESSION_KEY.format(sid), ttl)
    except UPSTREAM as e:
        log.warning("세션 TTL 연장 실패: %s", type(e).__name__)
