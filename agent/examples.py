"""검색 홈과 안내에 보여 줄 예시 질문 (#222). 그래프에 실제로 있는 이름으로, 결과가 나오는 것만 만든다.

규칙으로 나눌 수 있는 문장(query_normalization/simple.py)만 써서 누르면 LLM 없이 열린다. 날짜가 바뀌면 다른 이름이 나온다.
"""
import re
from collections import Counter
from itertools import product

from agent import history
from agent.facets import FEW
from agent.history import PRE_HIRE
from cypher_conversion.graph_format import as_date
from query_normalization import simple

ROTATION = 5  # 종류마다 많이 나온 이름 이만큼에서 날마다 돌아가며 고른다
EACH = 40  # 이름을 짝지어 볼 때 종류마다 볼 개수


def questions(today):
    """예시 질문 0~3개. 이력을 아직 못 읽었으면 빈 목록."""
    if not (known := history.current()):
        return []
    turn = as_date(today).toordinal()
    counts = Counter(value for values in known.has.values() for value in values)
    half = max(len(known.people) // 2, 1)

    def names(kind):
        """너무 흔하거나 드문 것을 뺀 이름. 많이 나온 것부터 보되 날마다 다른 데서 시작한다. 띄어쓰기가 있는 이름은 문장이 어색해져 뺀다."""
        found = [v for v, n in sorted(counts.items(), key=lambda c: (-c[1], c[0])) if v[0] == kind and FEW <= n <= half
                 and known.names.get(v) and not re.search(r"\s", known.names[v])][:EACH]
        head = found[:ROTATION]
        start = turn % len(head) if head else 0
        return head[start:] + head[:start] + found[ROTATION:]

    def first(text, values):
        """이름을 넣은 문장 중 결과가 충분하고 규칙으로 나눌 수 있는 첫 문장."""
        for value in values:
            question = text.format(*(known.names[v] for v in value))
            if not simple.enabled() or simple.decompose(question):
                return question
        return None

    in_house = {i for i, line in enumerate(known.table.lines) if PRE_HIRE not in line.values}
    by = known.table.by

    def together(pair):
        """둘 다 같은 참여에 있는 사람 수."""
        return len({known.table.lines[i].person for i in by[pair[0]] & by[pair[1]] & in_house})

    def both(pair):
        """둘 다 해 본 사람 수. 같은 참여가 아니어도 된다."""
        return sum(pair[0] in values and pair[1] in values for values in known.has.values())

    roles, techs, clients = names("role"), names("tech"), names("client")
    return [question for question in (
        first("{} 해 본 사람", ((r,) for r in roles)),
        first("{} 프로젝트에서 {} 써 본 사람", (p for p in product(clients, techs) if together(p) >= FEW)),
        first("{} 해 본 사람 중에 {} 써 본 사람", (p for p in product(roles[1:] + roles[:1], techs[1:] + techs[:1]) if both(p) >= FEW)),
    ) if question]
