"""검색 결과의 순서를 정한다 (#215). 처음 검색, 기간 탭, 기록 다시 열기, 그래프에서 다시 묻기가 모두 arrange를 쓴다.
화면에서 정렬 기준을 고르면(#222) result의 sort에 그 key가 있다 (agent/facets.py).

- recommended: 이력으로 잴 조건이 있는 사람 찾기. 사람마다 이유(reasons)와 약한 점(weak)을 붙인다
- hire, career: 잴 조건 없이 입사일이나 경력으로 찾은 결과. 조건을 더 넉넉히 채운 사람부터
- question: 질문이 순서를 정한 결과 (순위, 정렬을 물은 Text2Cypher)
- experience: 화면에서 고른 기술, 역할 등의 경험순. 추천순과 같은 식이고 조건이 그 하나다
- name: 나머지와 이름순을 고른 결과. 추천 계산이 실패하거나 이력을 아직 못 읽었을 때도 이름순이다
"""
import logging
from datetime import date
from statistics import median
from typing import NamedTuple

from agent import history
from agent.facets import FREE, NAME, value_of
from agent.ranking import Condition, Ranking, flat, months
from cypher_conversion.build import and_blocks
from cypher_conversion.graph_format import as_date
from text2cypher.result import SHOW_ROWS, asked_order, by_name, is_people

log = logging.getLogger(__name__)


def arrange(rows, result, today):
    """조건 블록 검색 결과의 (순서를 정한 줄, 순서 이름). 줄은 빼거나 더하지 않는다. 사람 목록이 아니면 순서 이름은 None."""
    shape = result["answer_shape"]["type"]
    if shape != "find":
        return rows, "question" if shape == "top_n" else None
    try:
        if (known := history.current()) and (sort := result.get("sort")) != NAME:
            until = as_date(today).toordinal() + 1
            if sort and (value := value_of(sort, known.names)):
                chosen = Condition(known.names[value], known.table.people(known.table.by.get(value, ()), until))
                return recommended(rows, [chosen], until), "experience"
            # 투입 가능한 사람 먼저: 그 안의 순서는 그대로 둔다
            later = (lambda person: history.busy_until(known.table, person, until) is not None) if sort == FREE else (lambda _: False)
            if found := history.conditions(result["blocks"], known.table, today):
                return recommended(rows, found, until, later), "recommended"
            rows, order = by_date(rows, result["blocks"], known) or (by_name(rows), "name")
            return sorted(rows, key=lambda r: later(r["person_id"])), order
    except Exception as e:  # 순서 때문에 이미 찾은 결과를 버리지 않는다
        log.warning("추천순을 계산하지 못함: %s", type(e).__name__)
    return by_name(rows), "name"


def of_cypher(rows, cypher):
    """Text2Cypher 답의 순서 이름. 줄은 이미 text2cypher/result.py in_order가 정렬했다."""
    return None if not is_people(rows) else "question" if asked_order(cypher) else "name"


def by_date(rows, blocks, known):
    """입사일, 경력 조건의 값 순. "2020년 이후 입사"는 최근에 입사한 사람부터, "경력 20년 이상"은 오래된 사람부터. 그 조건이 없으면 None."""
    block = next((b for b in and_blocks(blocks) if b["type"] == "hire_period" and not b.get("negate")), None)
    if block is None:
        return None
    basis, period = block.get("basis") or "hire", block.get("period") or {}
    newest = (period.get("kind") == "recent_years" or bool(period.get("from") and not period.get("to"))
              or (block.get("max_years") is not None and block.get("min_years") is None))

    def key(row):
        person = known.people.get(row["person_id"])
        day = person and getattr(person, basis)
        return day is None, (-1 if newest else 1) * (day.toordinal() if day else 0)
    return sorted(by_name(rows), key=key), basis


def recommended(rows, found, until, later=lambda _: False):
    """추천순으로 세우고 이유를 붙인 줄. later가 참인 사람은 뒤로 보낸다."""
    by_id = {r["person_id"]: r for r in rows}
    names = {i: r.get("person_name") or "" for i, r in by_id.items()}
    ranking = Ranking(found, until)
    scores = sorted(ranking.order(by_id, name=names.get), key=lambda s: later(s.person))
    usual = [usually(c, spans) for c, spans in zip(found, ranking.spans)]
    shown = [{**by_id[s.person], **explain(s, ranking, usual)} for s in scores[:SHOW_ROWS]]  # 이유는 화면에 보일 사람만
    return shown + [by_id[s.person] for s in scores[SHOW_ROWS:]]


# ---------------------------------------------------------------- 이유

class Fact(NamedTuple):
    """조건 하나에 대해 이 사람이 한 것. 이력이 없으면 label만 있다."""
    label: str
    within: str = ""  # 기간을 골랐으면 "기간 안에 "
    done: str = ""  # "30개월"
    usual: str = ""  # 해 본 사람들의 보통. 해 본 사람이 한 명뿐이면 비교할 게 없어 비운다
    last: str = ""  # "2026-06" 또는 "진행 중". 날짜 모르는 이력이 섞였거나 기간을 골랐으면 비운다
    weak: str = ""  # 약한 점. 짧거나, 보통만큼 했지만 해 본 사람들보다 오래전이거나, 한 이력이 없을 때


def usually(condition, spans):
    """그 조건을 해 본 사람들의 보통 (개월 수, 일의 수, 마지막 날). 한 명뿐이면 비교할 게 없어 None."""
    if len(spans) < 2:
        return None
    return median(map(months, spans.values())), median(map(len, condition.people.values())), median(max(s.end for s in found) for found in spans.values())


def explain(score, ranking, usual):
    """{"reasons": 이유 두 개까지, "weak": 약한 점 또는 None}. 순서에 쓴 값에서 만든다."""
    facts = [fact(c, score.person, u, ranking.until) for c, u in zip(ranking.conditions, usual)]
    grades = score.grades or [1.0] * len(facts)
    low = min(range(len(facts)), key=grades.__getitem__)
    # 조건이 하나면 짧거나 오래된 것이 이유에 이미 보인다
    weak = low if grades[low] < 0.5 and facts[low].weak and (len(facts) > 1 or not facts[low].done) else None
    reasons = [(grades[i], reason(f)) for i, f in enumerate(facts) if f.done and i != weak]
    reasons += [(value, f"{facts[i].within or facts[j].within}{facts[i].label}, {facts[j].label} 같은 프로젝트에서 함께 {amount(months(spans))}")
                for i, j, value, spans in score.together if spans]
    if len(facts) == 1 and score.works > 1:
        reasons.append((0, f"맞는 프로젝트 {score.works}개"))
    reasons.sort(key=lambda r: -r[0])
    return {"reasons": [text for _, text in reasons[:2]], "weak": None if weak is None else facts[weak].weak}


def fact(condition, person, usual, until):
    label, within = condition.label, "기간 안에 " if condition.windowed else ""
    if not (works := condition.people.get(person)):  # 보유로만 등록했거나, 아직 시작 안 했거나, "또는"의 다른 쪽으로 맞은 사람
        return Fact(label, within, weak="" if condition.mixed else f"{within}{label} 이력 없음")
    spans, (normal, times, normal_last) = flat(works), usual or (0, 0, 0)
    mine, last = months(spans), max(s.end for s in spans)
    dated = not condition.windowed and not condition.mixed and all(s.part == 1 for s in spans)  # 고른 기간의 끝을 마지막으로 보이지 않게
    short = usual and normal < 1  # 하루짜리 기록처럼 기간이 짧은 데이터는 개월 대신 횟수로
    done = f"{len(works)}번" if short else amount(mine)
    often = "" if usual is None else f"{times:g}번" if short else amount(normal)
    ended = "" if not dated else "진행 중" if last == until else f"{date.fromordinal(last - 1):%Y-%m}"
    weak = ""
    if usual and not condition.mixed:
        if (len(works) < times) if short else (mine < normal and done != often):
            weak = f"{within}{label} {done}, 해 본 사람 보통은 {often}"
        elif dated and last < normal_last:
            weak = f"{label} 마지막이 {ended}"
    return Fact(label, within, done, often, ended, weak)


def reason(f):
    usual = f" (해 본 사람 보통 {f.usual})" if f.usual else ""
    last = f", {f.last}" if f.last == "진행 중" else f", 마지막 {f.last}" if f.last else ""
    return f"{f.within}{f.label} {f.done}{usual}{last}"


def amount(value):
    return "1개월 미만" if value < 1 else f"{round(value)}개월"
