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


class Ready(BaseModel):
    status: Literal["ready"]
    session_id: str
    notes: list[str]
    shape: dict = Field(description="type은 find, count, group_count, top_n, aggregate. Text2Cypher로 찾은 답은 table(kind 있음), value")
    columns: list[str] = Field(default_factory=list, description="Text2Cypher로 찾은 답에만 있다")
    rows: list[dict]
    total: int | None
    context: Context
    people: list[Person]
    evidence: Evidence
    follow_ups: list[str] = Field(description="이어서 물어볼 질문 0~3개")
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
    guide: str
    not_found: list[NotFound]
