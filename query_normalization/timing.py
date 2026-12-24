"""평가용 검색 단계별 소요 시간. 비교 실행기가 X-Eval-Timings: 1 헤더를 보낸 /search/questions 요청에서만 잰다.
total은 agent.server.handle이 스레드 풀 대기까지 넣어 다시 잰다.
재지 않는 요청에서는 measure가 아무것도 하지 않아 검색 동작과 응답이 그대로다.
요청은 스레드 풀에서 돌고 풀은 스레드를 다시 쓰므로, collect가 끝날 때 값을 되돌려 다음 요청에 남지 않게 한다."""
import time
from contextlib import contextmanager
from contextvars import ContextVar

_current = ContextVar("stage_timings", default=None)


@contextmanager
def collect(enabled):
    """enabled면 블록 안에서 잰 단계 시간을 모은 dict를 준다 ({단계: [초, 횟수]}, 끝나면 'total'). 아니면 None."""
    if not enabled:
        yield None
        return
    got, started = {}, time.perf_counter()
    token = _current.set(got)
    try:
        yield got
    finally:
        _current.reset(token)
        got["total"] = [time.perf_counter() - started, 1]


@contextmanager
def measure(name):
    """잴 때만 블록에 걸린 시간을 더한다. 같은 단계가 여러 번 돌면(분해 재시도) 시간과 횟수를 합친다. 예외는 그대로 올린다."""
    got = _current.get()
    if got is None:
        yield
        return
    started = time.perf_counter()
    try:
        yield
    finally:
        seconds, calls = got.get(name, [0.0, 0])
        got[name] = [seconds + time.perf_counter() - started, calls + 1]


def summary(got):
    """응답에 붙일 모양 (초, 소수 셋째 자리). interpret는 질문 해석 전체(pipeline.ask)이고,
    normalize는 거기서 분해를 뺀 나머지(사전 매칭, Jev 판정, 재분해 여부 검사)다. periods는 최근 1·3·5년 조회를 동시에 돌린 시간."""
    sec = {name: value[0] for name, value in got.items()}
    out = {
        "prepare": sec.get("prepare", 0.0),
        "decompose": sec.get("decompose", 0.0),
        "normalize": max(0.0, sec.get("interpret", 0.0) - sec.get("decompose", 0.0)),
        "query": sec.get("query", 0.0),
        "rank": sec.get("rank", 0.0),
        "periods": sec.get("periods", 0.0),
        "evidence": sec.get("evidence", 0.0),
        "total": sec.get("total", 0.0),
    }
    return {**{k: round(v, 3) for k, v in out.items()}, "decompose_calls": got.get("decompose", [0, 0])[1]}
