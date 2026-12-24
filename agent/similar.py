"""경력이 비슷한 사람 (#224). 인물 상세 창에서 "이 사람이 안 될 때 대신할 사람"을 찾는 데 쓴다.

기술, 역할, 도메인, 고객사마다 경험량(agent/ranking.py experience)이 얼마나 비슷하게 나뉘는지 코사인으로 재서 같은 비중으로 더한다.
많은 사람이 해 본 값은 가볍게, 드문 값은 무겁게 본다(IDF). 무엇이 비슷해야 하는지는 찾는 목적마다 달라서 비중을 정하지 않고,
겹치는 것을 종류별로 같이 보여 준다. LLM도 추가 조회도 없이 메모리에 읽어 둔 이력(agent/history.py)만 쓴다.
"""
import math
from threading import Lock

from agent import history
from agent.history import FACETS
from agent.ranking import experience, flat, settings
from cypher_conversion.graph_format import as_date

SHOWN = 5  # 보여 줄 사람 수
NAMES = 3  # 종류마다 겹치는 이름을 보여 줄 개수

_lock = Lock()
_made = None  # (이력, 벡터)


def vectors(known, today):
    """{종류: {사람: {코드: 무게}}}. 무게는 경험량 × IDF이고, 종류마다 길이가 1이 되게 맞춘다.
    이력을 새로 읽었을 때 뒤에서 한 번만 만든다 (agent/server.py base_date). 날이 바뀐다고 다시 만들지는 않는다. 한 달이 지나도 순서가 거의 그대로다."""
    global _made
    with _lock:
        if _made is None or _made[0] is not known:
            until = as_date(today).toordinal() + 1
            _made = known, {kind: unit_vectors(known, kind, until) for kind in FACETS}
        return _made[1]


def unit_vectors(known, kind, until):
    recent, out = settings().recent_years, {}
    for value in (v for v in known.table.by if v[0] == kind and v in known.names):
        found = known.table.people(known.table.by[value], until)
        rare = math.log(len(known.table.of) / len(found)) if found else 0  # 모두 해 본 값은 0
        for person, works in found.items() if rare else ():
            out.setdefault(person, {})[value[1]] = experience(flat(works), until, recent) * rare
    for mine in out.values():
        size = math.sqrt(sum(w * w for w in mine.values()))
        for code in mine:
            mine[code] /= size
    return out


def similar(person, result_people, today):
    """비슷한 사람 [{"person_id", "name", "in_result", "busy", "overlap"}]. 비교할 이력이 없으면 빈 목록.
    result_people(지금 검색 결과)에 있는 사람을 먼저 둔다. 질문 조건도 맞는 사람이라서다. 없는 사람이면 None."""
    if not (known := history.current()):  # 비슷한 사람이 없는 것과 구분한다. 잠시 뒤 다시 하면 된다
        raise RuntimeError("이력을 아직 못 읽음")
    if person not in known.people:
        return None
    found = vectors(known, today)
    mine = {kind: found[kind][person] for kind in FACETS if person in found[kind]}
    scores = {}
    for kind, weights in mine.items():
        for other, theirs in found[kind].items():
            if other != person and (shared := sum(w * theirs[code] for code, w in weights.items() if code in theirs)):
                scores[other] = scores.get(other, 0) + shared
    first = set(result_people)
    order = sorted(scores, key=lambda p: (p not in first, -round(scores[p], 9), known.people[p].name, p) if p in known.people else (True, 0, "", p))
    return [{"person_id": p, "name": known.people[p].name, "in_result": p in first, "busy": history.busy(p, today),
             "overlap": overlap(mine, {kind: found[kind].get(p, {}) for kind in mine}, known.names)} for p in order[:SHOWN]]


def overlap(mine, theirs, names):
    """겹치는 것 [{"kind", "names"}]. 많이 겹친 것부터 종류마다 세 개까지."""
    out = []
    for kind, weights in mine.items():
        shared = sorted((code for code in weights if code in theirs[kind]), key=lambda c: (-weights[c] * theirs[kind][c], c))
        if shared:
            out.append({"kind": kind, "names": [names[kind, code] for code in shared[:NAMES]]})
    return out
