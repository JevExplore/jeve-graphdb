"""LLM 키 없이 검색을 돌려 보는 녹화 응답 모드 (#198). LLM_MODE=recorded면 OpenAI, Jev를 부르지 않는다.

- 질문 분해는 tests/decompose_cases*.json에 적어 둔 정답을 돌려준다. LLM이 낸 답이 아니라 사람이 정한 정답이라,
  이 모드의 결과로 분해 정확도를 말할 수 없다
- 사업은 좁히는 말(conditions)이 없으면 사업 전체, 있으면 이름에 그 말이 든 소속 프로젝트로 본다 (원래는 Jev가 판정)
- 나머지(정답이 없는 질문, 목록에 없는 표현, 조회 문장 만들기)는 NeedsKey로 끝내고 화면에 안내한다

로컬에서 화면과 그래프를 확인하는 용도다. 배포 이미지에는 tests/가 없어서 이 모드로 띄우면 시작할 때 멈춘다.
"""
import copy
import json
import os
from functools import cache

from dotenv import load_dotenv

from query_normalization.data import ROOT

load_dotenv(ROOT / ".env")  # 불러올 때 한 번만 읽는다. enabled()에서 매번 읽으면 테스트가 지운 설정이 다시 채워진다

KEYS = ("OPENAI_API_KEY", "JEV_API_KEY")  # 이 모드에서는 없어도 되는 설정
CASE_FILES = ("decompose_cases.json", "decompose_cases_realistic.json")
NO_ANSWER = "지금은 LLM 키 없이 도는 모드라 미리 정답을 적어 둔 질문만 답할 수 있어요."
NO_LLM = "이 질문은 LLM 키가 있어야 답할 수 있어요. 지금은 키 없이 도는 모드예요."
NO_JEV = "목록에 그대로 없는 표현은 판정 모델(Jev) 키가 있어야 찾을 수 있어요. 지금은 키 없이 도는 모드예요."


class NeedsKey(Exception):
    """외부 모델이 꼭 필요한 자리. 화면 안내 문구를 담는다."""


def enabled():
    return os.getenv("LLM_MODE") == "recorded"


def key(question):
    return "".join(question.split()).casefold()


@cache
def answers():
    """{(질문, 앞 질문 또는 None): 정답 분해 결과}."""
    cases = {c["id"]: c for name in CASE_FILES for c in json.loads((ROOT / "tests" / name).read_text(encoding="utf-8"))["cases"]}
    return {(key(c["question"]), key(cases[c["previous"]]["question"]) if "previous" in c else None): c["expected"]
            for c in cases.values()}


def decompose(question, previous=None):
    """previous는 (앞 질문, 앞 분해 결과). 앞 질문까지 맞는 정답이 먼저고, 없으면 처음 묻는 질문의 정답을 쓴다."""
    found = answers().get((key(question), key(previous[0]))) if previous else None
    if not (found := found or answers().get((key(question), None))):
        raise NeedsKey(NO_ANSWER)
    return {"names": [], **copy.deepcopy(found)}


def members(conditions, names):
    """projects.members 대신. names는 {소속 프로젝트 ID: 이름}. 사업 전체면 None."""
    if not conditions:
        return None
    if not (ids := [pid for pid, name in names.items() if key(conditions) in key(name)]):
        raise NeedsKey(NO_JEV)
    return None if len(ids) == len(names) else ids
