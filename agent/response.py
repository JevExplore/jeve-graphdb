"""/search/questions 응답 모양 (#82). /docs에 보여 주기만 하고 응답을 거르지 않는다. 실제 응답과 같은지는 test_agent.py에서 본다."""
from typing import Literal

from pydantic import BaseModel, Field


class Named(BaseModel):
    code: str
    name: str


class Period(BaseModel):
    start: str = Field(alias="from")
    end: str = Field(alias="to")


class Context(BaseModel):
    program: Named | None
    client: Named | None
    criteria: Literal["collab", "program"] | None
    period: Period | None


class Person(BaseModel):
    person_id: str
    name: str
    years: int | None
    roles: list[str]
    phases: list[str]
    skills: list[str]
    project_count: int
    colleague_count: int
    busy: str | None = Field(None, description="지금 하는 일 (\"2027-03까지 투입 예정\"). 없으면 null, 아직 모르면 칸이 빠진다")


class Node(BaseModel):
    id: str
    kind: str
    name: str
    attrs: dict


class Edge(BaseModel):
    id: str
    type: str
    source: str
    target: str
    attrs: dict


class Evidence(BaseModel):
    nodes: list[Node]
    edges: list[Edge]
    paths: dict[str, list[str]]


class PeriodResult(BaseModel):
    start: str | None = Field(alias="from", description="전체 기간이면 null")
    end: str | None = Field(alias="to", description="전체 기간이면 null")
    total: int | None
    rows: list[dict] = Field(description="SHOW_ROWS(100)줄까지")
    person_ids: list[str] | None = Field(
        description="그 기간에 맞은 사람 id 전체 (100줄로 자르기 전). Text2Cypher 행 상한에 걸려 다 모르면 null")


class Periods(BaseModel):
    """기간 필터 프리셋별 결과 (#186). 최근 N년은 기준일 연도 - N년 1월 1일 ~ 기준일 연도 12월 31일.
    시간 안에 못 돌린 기간은 그 칸만 null."""
    all: PeriodResult
    y1: PeriodResult | None
    y3: PeriodResult | None
    y5: PeriodResult | None


class Condition(BaseModel):
    key: str = Field(description="POST /search/refine의 remove에 넣는 값. 이 응답의 session_id와 같이 써야 한다")
    label: str
    broader: str | None = Field(description="빼는 대신 넓힐 도메인 (\"통신\"). 고객사 조건에만 있다")
    total: int = Field(description="이 조건만 빼거나 넓혔을 때의 인원. 순위는 n명까지")


class Near(BaseModel):
    person_id: str
    person_name: str | None
    missing: str = Field(description="안 맞는 조건. conditions의 key")
    reasons: list[str] = Field(default_factory=list, description="나머지 조건으로 추천순을 매긴 이유")
    weak: str | None = None
    busy: str | None = Field(None, description="people의 busy와 같다")


class Sort(BaseModel):
    key: str = Field(description="POST /search/refine의 order에 넣는 값")
    label: str
    selected: bool


class Suggestion(BaseModel):
    key: str = Field(description="POST /search/refine의 add에 넣는 값")
    label: str
    total: int = Field(description="이 조건을 더했을 때 남는 인원")


class Ready(BaseModel):
    status: Literal["ready"]
    session_id: str
    notes: list[str]
    shape: dict = Field(description="type은 find, count, group_count, top_n, aggregate. Text2Cypher로 찾은 답은 table(kind 있음), value")
    columns: list[str] = Field(default_factory=list, description="Text2Cypher로 찾은 답에만 있다")
    rows: list[dict]
    total: int | None
    order: Literal["recommended", "experience", "hire", "career", "question", "name"] | None = Field(
        description="줄의 순서 (#215). 추천순, 고른 값의 경험순, 입사일순, 경력순, 질문이 정한 순서, 이름순. 사람 목록이 아니면 null. "
                    "추천순, 경험순이면 사람 줄마다 reasons(이유 두 개까지)와 weak(약한 점 또는 null)가 있다. 기간별 rows도 그 기간의 추천순이다")
    context: Context
    people: list[Person]
    evidence: Evidence
    orders: list[Sort] = Field(description="고를 수 있는 정렬 기준 (#222). 사람 찾기가 아니거나 고를 것이 없으면 빈 목록")
    suggestions: list[Suggestion] = Field(description="결과가 많을 때 더해 볼 조건. 종류마다 하나씩, 결과를 절반 가까이 나누는 것부터")
    periods: Periods | None = Field(description="기간 필터를 쓸 수 없으면 null. rows, total은 전체 기간 결과 그대로")
    period_unavailable: Literal["no_history", "asked_period", "not_parameterized"] | None = Field(
        description="기간 필터를 못 쓰는 이유. 참여 조건 없음, 질문에 기간 있음, 기간 파라미터 없는 Text2Cypher")
    conditions: list[Condition] = Field(description="찾은 사람이 5명 미만일 때 하나씩 빼 볼 수 있는 조건 (#212). 세기, 순위는 0명일 때만. 답이 충분하면 빈 목록")
    near: list[Near] = Field(description="조건이 하나만 안 맞는 사람 (#222). conditions를 만든 사람 찾기에만 있다")
    question: str | None = Field(None, description="/search/refine 응답에만 있다. 질문 기록에 남길 말 (\"Kafka 조건 빼기\", \"이름순으로 보기\")")
    cypher: str
    cypher_params: dict


class Span(BaseModel):
    start: int
    end: int


class NotFound(BaseModel):
    field: str
    text: str
    spans: list[Span]


class End(BaseModel):
    status: Literal["end"]
    reason: Literal["empty", "not_found", "no_data", "no_condition", "off_topic", "blocked", "too_complex", "timeout"] | None = Field(
        description="검색하지 못한 이유 (#211). 결과 0명, 목록에 없는 이름, 데이터에 없는 정보, 조건 없음, 인재 검색과 무관, "
                    "지시를 바꾸려는 질문, 블록이나 조회문으로 못 만듦, 시간 초과. 키 없이 도는 모드의 안내면 null")
    guide: str
    not_found: list[NotFound]
