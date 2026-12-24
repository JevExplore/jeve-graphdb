"""결과를 나누는 기준 (#222). 정렬 기준 버튼과, 결과가 많을 때 조건을 하나 더하는 추천을 만든다.

메모리에 읽어 둔 이력(agent/history.py)만 보고 고른다. LLM도 추가 조회도 없다. 이력을 아직 못 읽었으면 버튼 없이 결과만 준다.
버튼을 누르면 key가 POST /search/refine으로 돌아온다. key는 "기술:코드" 모양이라 어느 결과에서 받았는지와 상관없이 뜻이 같다.
"""
import logging
from collections import Counter
from itertools import chain

from agent import history
from agent.history import FACETS
from cypher_conversion.build import and_blocks
from cypher_conversion.graph_format import as_date
from query_normalization import conditions
from query_normalization.matching import match, value_objects

log = logging.getLogger(__name__)

FEW = 5  # 결과가 이보다 적으면 좁히는 대신 조건이 하나만 안 맞는 사람을 보여 준다 (agent/server.py relaxed)
DEFAULT, NAME, FREE = "default", "name", "free"
NONE = {"orders": [], "suggestions": []}
SORTS = 3  # 경험순 버튼 개수
ORDERS = {"recommended": "추천순", "hire": "입사일순", "career": "경력순", "name": "이름순"}
FREE_FIRST, FREE_ONLY = "투입 가능한 사람 먼저", "지금 투입 중이 아닌 사람"
QUESTIONS = {"role": "{} 역할을 맡은 사람", "tech": "{} 써 본 사람", "client": "{} 프로젝트 한 사람", "domain": "{} 프로젝트 한 사람"}


def default_order(blocks):
    """정렬 기준을 고르지 않았을 때의 순서 이름 (agent/order.py)."""
    if any(map(history.measurable, blocks)):
        return "recommended"
    hired = next((b for b in and_blocks(blocks) if b["type"] == "hire_period" and not b.get("negate")), None)
    return (hired.get("basis") or "hire") if hired else "name"


def value_of(key, names):
    """"tech:S0001" → ("tech", "S0001"). 모르는 값이면 None."""
    kind, _, code = key.partition(":")
    return (kind, code) if kind in FACETS and (kind, code) in names else None


def choices(rows, result, today):
    """{"orders", "suggestions"}. rows는 자르기 전 전체 결과. 곁들이는 것이라 만들다 실패해도 결과는 그대로 준다."""
    try:
        known = history.current()
        if known and result["answer_shape"]["type"] == "find":
            ids = [r["person_id"] for r in rows]
            found = dividing(ids, result["blocks"], known)
            free = sum(history.busy_until(known.table, i, as_date(today).toordinal() + 1) is None for i in ids)
            some = 0 < free < len(ids)
            return {"orders": orders(ids, result, found, known, some), "suggestions": suggestions(ids, found, known, free if some else 0)}
    except Exception as e:
        log.warning("정렬 기준, 추천을 만들지 못함: %s", type(e).__name__)
    return NONE


def dividing(ids, blocks, known):
    """종류마다 결과를 절반에 가장 가깝게 나누는 값 하나 [((종류, 코드), 인원)]. 절반에 가까운 것부터. 질문에 나온 값은 뺀다."""
    asked = {(kind, code) for kind, value in value_objects(blocks) for code in value["codes"]}
    counts = Counter(chain.from_iterable(known.has.get(i, ()) for i in ids))
    best = {}
    for value in sorted(counts, key=lambda v: (abs(2 * counts[v] - len(ids)), v)):
        if counts[value] < len(ids) and value not in asked and value in known.names:
            best.setdefault(value[0], (value, counts[value]))
    return list(best.values())


def orders(ids, result, found, known, some_free):
    """정렬 기준 버튼 [{"key", "label", "selected"}]. 고를 것이 없으면 빈 목록.
    추천순이 없는 질문에만 경험순을 붙인다. 추천순은 이미 질문의 조건으로 정한 순서다."""
    chosen, usual = result.get("sort") or DEFAULT, default_order(result["blocks"])
    out = {DEFAULT: ORDERS[usual]}
    if some_free:
        out[FREE] = FREE_FIRST
    if usual != "recommended":
        out |= {":".join(value): sort_label(value, known.names) for value, _ in found[:SORTS]}
    if usual != "name":
        out[NAME] = ORDERS["name"]
    if chosen not in out:  # 그래프가 다시 적재돼 나누는 기준이 달라졌어도 지금 순서는 보여 준다
        out[chosen] = FREE_FIRST if chosen == FREE else sort_label(value_of(chosen, known.names), known.names)
    if len(ids) < 2 or len(out) < 2:
        return []
    return [{"key": key, "label": label, "selected": key == chosen} for key, label in out.items()]


def sort_label(value, names):
    return f"{names[value]} 경험순"


def suggestions(ids, found, known, free):
    """더할 조건 [{"key", "label", "total"}]. total은 더했을 때 남는 인원. 종류마다 하나씩만."""
    if len(ids) < FEW:
        return []
    out = [{"key": ":".join(value), "label": QUESTIONS[value[0]].format(known.names[value]), "total": n}
           for value, n in found if named_once(value, known.names)]
    return out + ([{"key": FREE, "label": FREE_ONLY, "total": free}] if free else [])


def named_once(value, names):
    """이름으로 다시 찾아도 그 코드 하나인지. 이름이 같은 마스터가 또 있으면 둘 다 찾아져서 센 인원과 달라지고, 버튼으로도 구별이 안 된다."""
    kind, code = value
    found = match({"blocks": [condition(":".join(value), names)[1]]})["blocks"][0].get(kind)
    return bool(found) and [v["codes"] for v in found["values"]] == [[code]]


def condition(key, names):
    """더할 조건의 (화면에 보여 줄 말, 분해 결과 모양의 블록). 모르는 key면 None."""
    if key == FREE:
        return FREE_ONLY, conditions.FREE
    if not (value := value_of(key, names)):
        return None
    kind, name = value[0], names[value]
    return QUESTIONS[kind].format(name), {"type": "participation", "negate": False,
                                          kind: {"match": "all" if kind == "tech" else "any", "texts": [name]}}


def order_question(key, blocks, names):
    """정렬을 바꾼 것을 질문 기록에 남길 말. 모르는 key면 None."""
    if key == FREE:
        return f"{FREE_FIRST} 보기"
    if key in (DEFAULT, NAME):
        return f"{ORDERS[NAME if key == NAME else default_order(blocks)]}으로 보기"
    value = value_of(key, names)
    return value and f"{sort_label(value, names)}으로 보기"
