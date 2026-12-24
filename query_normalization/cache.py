"""같은 질문이면 LLM을 다시 부르지 않고 앞에서 받은 답을 쓴다 (#217). 질문 분해와 Text2Cypher가 같이 쓴다.

- LLM에 보낸 요청 전체(모델, 프롬프트, 출력 형식, 질문, 앞 질문과 앞 조건, 오늘 날짜)의 해시가 키다. 하나라도 다르면 새로 부른다
- 답은 검색해서 결과가 나온 것만 저장한다 (settle). 0명이면 LLM이 잘못 나눈 탓일 수 있어 저장하지 않는다.
  저장해 둔 답으로 결과가 안 나오면 지워서 다음에는 새로 부른다
- agent/server.py가 요청마다 저장소를 정한다 (using). 정하지 않은 평가, 스크립트는 늘 LLM을 부른다
- 저장소가 끊기면 저장 없이 그대로 돈다. 답에 사람 이름이 있을 수 있어서 로그에는 오류 종류만 남긴다
"""
import hashlib
import json
import logging
import os
from contextlib import contextmanager
from contextvars import ContextVar

import redis

KEY = "ask:llm:{}"
FAILED = (redis.RedisError, OSError)

_request = ContextVar("llm_answers", default=None)
log = logging.getLogger(__name__)


class Answers:
    """요청 하나가 읽고 받은 답."""

    def __init__(self, store, ttl):
        self.store, self.ttl = store, ttl
        self.asked = set()  # 이 요청에서 물은 키. 같은 요청을 다시 보내는 건 앞 답이 잘못돼서라 저장한 답을 또 주지 않는다
        self.used, self.received = set(), {}  # 저장한 답을 쓴 키, 새로 받은 {키: 답}

    def saved(self, key):
        if key in self.asked:
            return None
        self.asked.add(key)
        try:
            text = self.store.get(KEY.format(key))
        except FAILED as e:
            log.warning("저장한 답을 읽지 못함: %s", type(e).__name__)
            return None
        if text is not None:
            self.used.add(key)
        return text

    def settle(self, worked):
        try:
            if worked:
                for key, text in self.received.items():
                    self.store.set(KEY.format(key), text, ex=self.ttl)
            else:
                for key in self.used:
                    self.store.delete(KEY.format(key))
        except FAILED as e:
            log.warning("받은 답을 저장하지 못함: %s", type(e).__name__)
        self.used, self.received = set(), {}


def ttl():
    """저장하는 시간(초). 0이면 끈다. 잘못 적으면 검색 서버가 뜰 때 ValueError로 멈춘다 (agent/server.py가 처음에 한 번 부름)."""
    seconds = int(os.getenv("LLM_ANSWER_TTL_SECONDS") or 86400)
    if seconds < 0:
        raise ValueError(f"LLM_ANSWER_TTL_SECONDS는 0 이상이어야 한다: {seconds}")
    return seconds


@contextmanager
def using(store):
    """이 안에서 부르는 LLM 답을 store(Redis)에 둔다. None이면 저장하지 않는다."""
    token = _request.set(Answers(store, seconds) if store is not None and (seconds := ttl()) else None)
    try:
        yield
    finally:
        _request.reset(token)


def answer(call, *request):
    """(LLM 답 글자, 사용량). request는 답을 바꾸는 것 전부. 저장한 답을 쓰면 call을 부르지 않고 사용량은 None이다."""
    if (answers := _request.get()) is None:
        return call()
    key = hashlib.sha256(json.dumps(request, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    if (text := answers.saved(key)) is not None:
        return text, None
    text, usage = call()
    answers.received[key] = text
    return text, usage


def settle(worked):
    """지금까지 받은 답으로 결과가 나왔는지. 나왔으면 저장하고, 아니면 이번에 쓴 저장한 답을 지운다."""
    if (answers := _request.get()) is not None:
        answers.settle(worked)
