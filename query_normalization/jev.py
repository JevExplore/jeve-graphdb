"""Jev(TypeSafe System One) 판정. 팀 정규화(jeve-jev)와 같은 요청 모양, 보기 이름('ID 이름'), 확정 기준을 쓴다."""
import json
import os
import time
from functools import cache
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from dotenv import load_dotenv

from query_normalization import recorded
from query_normalization.data import ROOT, cached, master

AUTO_THRESHOLD = 0.85
DOMAIN_THRESHOLD = 0.7  # 보기가 10개뿐이고 0.7을 넘은 답은 맞아서 낮춘다 (#130)
NONE_LABEL, UNSURE_LABEL = "해당 없음", "판단 불가"
RETRY_STATUS, ATTEMPTS, TIMEOUT = (429, 529), 2, 10
TASK = "인재 검색 질문 속 표현을 회사 표준 목록에 연결한다"

# 종류별 (질문 문장, 판정 기준, '해당 없음' 설명, '판단 불가' 설명). 기술·역할 기준은 팀 정규화 문장과 같다
SPEC = {
    "tech": (
        "검색 질문 속 기술 표현 「{}」는 어느 항목인가? ",
        "목록에는 제품(언어, 프레임워크, DB, 미들웨어, 클라우드, 장비)과 업무 역량(프로젝트 관리, 품질, 아키텍처, 인프라 설계·관리)이 함께 있다. "
        "버전, 제품군 접미어, 한글 표기, 약어 차이는 무시한다. 하위 모듈이나 이전 제품은 그 제품군의 대표 항목으로 본다. "
        "업무를 서술한 말은 그 업무에 해당하는 역량 항목으로 본다.",
        "위 목록의 어느 항목에도 해당하지 않음",
        "어느 항목인지 정할 단서가 부족함",
    ),
    "role": (
        "검색 질문 속 역할 표현 「{}」는 어느 역할인가? ",
        "역할은 프로젝트에서 맡은 자리(직책)다. 분야 접두어는 역할을 바꾸지 않는다. "
        "분야만 적은 개발 표기는 개발자, 인프라 실무 표기는 엔지니어로 본다. "
        "자리 이름 없이 업무만 적었으면 그 업무를 맡는 자리로 본다. 조직 직위(팀장)는 역할이 아니다.",
        "프로젝트에서 맡은 자리가 아닌 값(조직 직위, 업무나 시스템 이름 등)",
        "여러 역할 중 어느 것인지 표기만으로 정할 수 없음",
    ),
    "domain": (
        "검색 질문 속 분야 표현 「{}」는 어느 도메인인가? ",
        "도메인은 고객사가 속한 산업 분야다. 업종 표현은 그 업종의 고객사가 있는 도메인으로 본다. 표현이 여러 도메인에 걸치면 하나로 정하지 않는다.",
        "산업 분야가 아니거나 위 목록에 없는 분야",
        "여러 도메인 중 어느 것인지 표현만으로 정할 수 없음",
    ),
    "client": (
        "검색 질문 속 고객사 표현 「{}」는 어느 회사인가? ",
        "오타, 띄어쓰기, 한글·영문 표기, 줄임말 차이는 무시한다. 같은 그룹의 계열사나 자회사는 다른 회사다. "
        "목록의 회사 이름 뒤에 다른 사업 이름이 더 붙어 있으면 그 회사의 자회사이므로 목록에 없는 회사로 본다. "
        "그룹 이름만 적었으면 하나로 정하지 않는다.",
        "위 목록에 없는 회사(목록에 있는 회사의 자회사 포함)이거나 회사 이름이 아님",
        "여러 회사 중 어느 것인지 표현만으로 정할 수 없음",
    ),
}
DESCRIBE = {"tech": lambda e: e["category"], "role": lambda e: f"{e['full_name']}, {e['ko_name']}",
            "domain": lambda e: "고객사 예: " + ", ".join(c["display_name"] for c in master("client") if c["domain_id"] == e["id"]),
            "client": lambda e: ", ".join(dict.fromkeys(filter(None, [e["display_name"], e["abbr"]])))}


class NoRedirect(HTTPRedirectHandler):
    """키가 다른 주소로 가지 않게 리다이렉트를 따라가지 않는다."""

    def redirect_request(self, *args):
        return None


OPENER = build_opener(NoRedirect())


@cache
def settings():
    load_dotenv(ROOT / ".env")
    key = os.getenv("JEV_API_KEY") or os.getenv("TYPESAFE_API_KEY")
    if not key:
        raise RuntimeError(".env에 JEV_API_KEY를 설정하세요")
    base = (os.getenv("JEV_BASE_URL") or "https://api.typesafe.ai").rstrip("/").removesuffix("/v1")
    if not base.startswith("https://"):
        raise RuntimeError("JEV_BASE_URL은 https 주소여야 한다")
    return f"{base}/v1/systemone", key, os.getenv("JEV_MODEL") or "jev-latest"


@cached
def criteria(kind):
    _, _, none, unsure = SPEC[kind]
    options = {f"{e['id']} {e['name']}": DESCRIBE[kind](e) for e in master(kind)}
    return {**options, NONE_LABEL: none, UNSURE_LABEL: unsure}


def request(question, pending):
    """(state, 질문들). pending은 [(종류, 표현)], 질문 ID는 q0부터 pending 순서다."""
    questions = {f"q{i}": {"type": "choice", "instructions": SPEC[kind][0].format(text) + SPEC[kind][1],
                           "criteria": criteria(kind)} for i, (kind, text) in enumerate(pending)}
    return {"작업": TASK, "질문": question}, questions


def ask(state, questions):
    """{질문 ID: {"choice", "probabilities", ...}}. 429·529는 기다렸다가 다시 보낸다."""
    if recorded.enabled():
        raise recorded.NeedsKey(recorded.NO_JEV)
    url, key, model = settings()
    body = json.dumps({"model": model, "state": state, "questions": questions}, ensure_ascii=False).encode()
    sent = Request(url, data=body, headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    for attempt in range(ATTEMPTS):
        try:
            with OPENER.open(sent, timeout=TIMEOUT) as response:
                return json.load(response)["answers"]
        except HTTPError as error:
            if error.code not in RETRY_STATUS or attempt == ATTEMPTS - 1:
                raise RuntimeError(f"Jev 요청 실패 (HTTP {error.code})") from None
            time.sleep(2 ** attempt)


def chosen(answer, options, threshold):
    """보낸 보기 중 끝 보기가 아닌 것을 골랐고 확률이 기준 이상이면 그 코드('ID 이름'의 ID), 아니면 None."""
    label = answer.get("choice")
    prob = (answer.get("probabilities") or {}).get(label) or 0
    if label in options and label not in (NONE_LABEL, UNSURE_LABEL) and prob >= threshold:
        return label.split(" ", 1)[0]


def decided(kind, answer):
    return chosen(answer, criteria(kind), DOMAIN_THRESHOLD if kind == "domain" else AUTO_THRESHOLD)
