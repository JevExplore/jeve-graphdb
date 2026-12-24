"""추천순 계산 (#215). 근거 표만 보고 조건에 맞는 사람들의 순서를 정한다.

표 한 줄은 (사람, 시작, 끝, 같은 일 번호, 값들)이다. 고객사, 기술 같은 종류 이름은 여기서 쓰지 않는다.
다른 데이터가 와도 이 표로만 옮기면(agent/history.py) 같은 식으로 계산한다. 식의 뜻과 점검 방법은 docs/ranking.md.

- 경험량: 조건에 맞는 달마다 1 / (지난 햇수 + 1)을 더한 값. 겹친 기간은 한 번만 센다
- 조건 점수: 그 조건을 해 본 사람들의 경험량 중앙값(보통값)만큼 했으면 0.5
- 함께 점수: 두 조건이 같은 일에서 같은 때 맞은 기간으로 구한 조건 점수
- 점수: 조건 점수의 기하평균에 함께 점수만큼 얹는다. 순서를 정하는 데만 쓰고 화면에는 안 보인다

날짜는 date.toordinal() 값이고, 끝은 마지막 날의 다음 날이다. until은 오늘의 다음 날.
"""
import math
import os
from collections import defaultdict
from functools import cache
from itertools import combinations
from statistics import median
from typing import NamedTuple

MONTH = 365.25 / 12  # 한 달의 날수


class Line(NamedTuple):
    person: str
    start: int | None  # 모르면 None
    end: int | None  # 진행 중이면 None
    work: str  # 같은 일 번호. 한 프로젝트를 여러 줄로 나눠 적었으면 같은 번호
    values: frozenset  # {(종류, 코드)}
    months: float | None = None  # 날짜 없이 개월 수만 알 때
    room: tuple | None = None  # 날짜를 모를 때 그 일이 있었을 수 있는 범위 (시작, 끝)


class Span(NamedTuple):
    start: int
    end: int
    part: float = 1.0  # 그 기간 중 일한 비율. 날짜를 알면 1, 개월 수만 알면 개월 수 / 있었을 수 있는 범위


class Condition(NamedTuple):
    label: str
    people: dict  # 사람 → {같은 일 번호: [Span]}
    windowed: bool = False  # 질문이나 화면에서 고른 기간 안만 셌는지
    mixed: bool = False  # "또는"으로 묶인 것 중 기간이 다르거나 이력으로 못 재는 것이 있는지. 마지막 날짜와 약한 점을 말할 수 없다


class Settings(NamedTuple):
    by: str = "experience"  # experience(경험량) 또는 count(이력 건수). 점검에서 건수순이 더 나은 데이터면 count로 바꾼다
    recent_years: float = 1.0  # 지난 햇수에 더하는 값. 크면 오래된 경험도 많이 쳐 준다
    together: float = 0.5  # 함께 점수를 최대 얼마나 얹을지
    unseen: float = 0.05  # 조건에는 맞지만 이력이 없는 사람(보유로만 등록한 기술)을 보통값의 얼마로 볼지


@cache
def settings():
    """RANK_* 환경변수. 잘못 적으면 검색 서버가 뜰 때 ValueError로 멈춘다 (agent/server.py가 처음에 한 번 부름)."""
    default = Settings()
    got = Settings(os.getenv("RANK_BY") or default.by, *(
        float(os.getenv(f"RANK_{name.upper()}") or getattr(default, name)) for name in Settings._fields[1:]))
    if got.by not in ("experience", "count"):
        raise ValueError(f"RANK_BY는 experience, count 중 하나여야 한다: {got.by!r}")
    if not (0 < got.recent_years < math.inf and 0 <= got.together < math.inf and 0 < got.unseen <= 1):
        raise ValueError(f"RANK_* 값이 범위를 벗어났다: {got}")
    return got


class Table:
    """근거 표. 값으로 줄을 바로 찾게 묶어 둔다."""

    def __init__(self, lines):
        self.lines = lines
        self.by = defaultdict(set)  # (종류, 코드) → 줄 번호
        self.of = defaultdict(set)  # 사람 → 줄 번호
        self.active = {}  # 사람 → 날짜를 아는 이력의 (처음, 끝)
        for i, line in enumerate(lines):
            self.of[line.person].add(i)
            for value in line.values:
                self.by[value].add(i)
            if line.start is not None:
                first, last = self.active.get(line.person, (line.start, line.start))
                self.active[line.person] = min(first, line.start), max(last, line.end or line.start)
        known = [line.end - line.start for line in lines if line.start is not None and line.end]
        self.usual_months = median(known) / MONTH if known else 1.0
        self.whole = (min((a for a, _ in self.active.values()), default=None), max((b for _, b in self.active.values()), default=None))

    def span(self, i, until, window=None):
        """줄 하나에서 셀 기간. 오늘 뒤와 window 밖은 뺀다. 남는 날이 없으면 None."""
        line, part = self.lines[i], 1.0
        if line.start is not None:
            start, end = line.start, until if line.end is None else min(line.end, until)
        else:
            start, end = line.room or self.active.get(line.person) or self.whole
            start, end = until - round(10 * 12 * MONTH) if start is None else start, until if end is None else min(end, until)
            if start < end:  # 언제인지 모르니 있었을 수 있는 범위에 고르게 편다
                part = min(1.0, (line.months or self.usual_months) * MONTH / (end - start))
        if window:
            start, end = max(start, window[0]), min(end, window[1])
        return Span(start, end, part) if start < end else None

    def people(self, ids, until, window=None):
        """줄 번호들 → {사람: {같은 일 번호: [Span]}}."""
        out = defaultdict(lambda: defaultdict(list))
        for i in ids:
            if span := self.span(i, until, window):
                out[self.lines[i].person][self.lines[i].work].append(span)
        return out


def merged(spans):
    """겹친 기간을 합친다. 날짜를 모르는 기간은 언제 겹쳤는지 알 수 없어, 같은 범위끼리 일한 비율만 더한다."""
    if len(spans) == 1:
        return spans
    out, loose = [], defaultdict(float)
    for span in sorted(spans):
        if span.part < 1:
            loose[span.start, span.end] += span.part
        elif out and span.start <= out[-1].end:
            out[-1] = Span(out[-1].start, max(out[-1].end, span.end))
        else:
            out.append(span)
    return out + [Span(*room, min(part, 1.0)) for room, part in loose.items()]


def overlap(left, right):
    """두 기간 목록이 겹친 기간."""
    return [Span(max(a.start, b.start), min(a.end, b.end), min(a.part, b.part))
            for a in merged(left) for b in merged(right) if max(a.start, b.start) < min(a.end, b.end)]


def flat(works):
    return [span for spans in works.values() for span in spans]


def months(spans):
    return sum((s.end - s.start) * s.part for s in merged(spans)) / MONTH


def experience(spans, until, recent_years):
    """경험량. 한 달의 무게가 지금 1, recent_years 전에 1/2이 되게 줄여 더한다 (적분이라 어떻게 나눠 적어도 같다)."""
    unit = recent_years * 12 * MONTH
    return sum(s.part * unit * math.log((until - s.start + unit) / (until - s.end + unit)) for s in merged(spans)) / MONTH


def grade(value, usual):
    """보통값만큼이면 0.5, 많을수록 1에 가까워진다."""
    return value / (value + usual)


class Score(NamedTuple):
    person: str
    value: float
    grades: list  # 조건마다의 점수
    together: list  # [(조건 번호, 조건 번호, 함께 점수, 겹친 기간)]
    works: int  # 맞는 일의 수
    last: int  # 맞는 이력의 마지막 날


class Ranking:
    def __init__(self, conditions, until, config=None):
        self.conditions, self.until, self.config = conditions, until, config or settings()
        self.spans = [{p: merged(flat(works)) for p, works in c.people.items()} for c in conditions]  # 사람마다 겹친 기간을 합친 것
        if self.config.by == "count":
            self.amounts = [{p: len(flat(works)) for p, works in c.people.items()} for c in conditions]
        else:
            self.amounts = [{p: self.amount(spans) for p, spans in found.items()} for found in self.spans]
        self.usual = [median(a.values()) if a else 1.0 for a in self.amounts]

    def amount(self, spans):
        return experience(spans, self.until, self.config.recent_years)

    def score(self, person):
        mine = [c.people.get(person) or {} for c in self.conditions]
        last = max((s.end for found in self.spans for s in found.get(person, ())), default=0)
        works = len({work for found in mine for work in found})
        if self.config.by == "count":
            return Score(person, sum(a.get(person, 0) for a in self.amounts), [], [], works, last)
        grades = [grade(max(a.get(person, 0.0), self.config.unseen * usual), usual) for a, usual in zip(self.amounts, self.usual)]
        value, together = math.exp(sum(map(math.log, grades)) / len(grades)), []
        for i, j in combinations(range(len(mine)), 2):
            shared = [s for work in mine[i].keys() & mine[j].keys() for s in overlap(mine[i][work], mine[j][work])]
            usual = math.sqrt(self.usual[i] * self.usual[j])
            together.append((i, j, grade(self.amount(shared), usual) if shared else 0.0, shared))
        if together:
            value *= 1 + self.config.together * sum(t[2] for t in together) / len(together)
        return Score(person, value, grades, together, works, last)

    def order(self, people, name=str):
        """점수순. 같으면 맞는 일이 많은 사람, 마지막 참여가 최근인 사람, 이름 순."""
        return sorted(map(self.score, people), key=lambda s: (-round(s.value, 9), -s.works, -s.last, name(s.person), s.person))
