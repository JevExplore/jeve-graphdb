"""분해 결과에서 조건을 하나씩 뺀다 (#212). 결과가 적을 때 어떤 조건 때문인지 보여 주고, 고른 조건만 빼고 다시 검색하는 데 쓴다.
고객사 조건은 빼는 대신 그 고객사의 도메인으로 넓힐 수도 있다 (#222).

분해 결과(text만 있는 블록)를 고친다. 이어지는 질문이 이 분해 결과를 앞 조건으로 받으므로, 빼고 나서 물어도 바뀐 조건에서 이어진다.
빼면 사람이 줄어드는 자리는 따로 빼지 않는다. "또는" 묶음과 부정 블록은 통째로만 뺀다.
"""
import copy
import re
from collections import Counter

from cypher_conversion.build import REQUIRED, and_blocks, or_groups

LISTS = ("client", "domain", "role", "tech")
NAMES = ("person", "project", *LISTS)
LIMITS = (("period",), ("min_count",), ("min_shared_projects",), ("min_years", "max_years"),
          ("min_project_count", "max_project_count"), ("min_proficiency", "max_proficiency"))
SHOWN = 3  # 값이 여럿인 조건("백엔드"는 기술 16개)에서 이름을 보여 줄 개수
WHOLE = {"person", "program_all_stages", "compare"}  # 칸 하나만 빼면 뜻이 없어지는 블록
FREE = {"type": "participation", "negate": True, "period": {"kind": "current"}}  # 지금 하는 일이 없는 사람
PERIOD, LIMIT, WIDER, REST = range(4)  # 먼저 풀어 볼 차례. 언제 했는지, 얼마나 했는지, 비슷한 고객사까지, 무엇을 했는지


def removals(blocks, domain_of=lambda _: None):
    """[{"key", "label", "broader", "step", "blocks"}]. blocks는 그 조건을 뺀 새 블록 목록. key는 같은 분해 결과에서만 뜻이 있는 자리 이름이다.
    broader가 있으면 빼는 대신 그 도메인으로 넓힌 것이다. domain_of는 고객사 표현의 도메인 이름을 돌려준다. step이 작은 것부터 풀어 본다."""
    out = []

    def add(key, label, left, block=None, step=REST, broader=None):
        out.append({"key": key, "label": label, "broader": broader, "step": step, "blocks": copy.deepcopy(left), "inside": block})

    alone = [id(b) for b in and_blocks(blocks)]
    seen = set()
    for i, block in enumerate(blocks):
        if id(block) not in alone:
            if (group := block["or_group"]) not in seen:
                seen.add(group)
                members = or_groups(blocks)[group]
                add(f"or{group}", " 또는 ".join(describe(b) for b in members), [b for b in blocks if b.get("or_group") != group])
            continue

        def replaced(new, i=i):
            return [*blocks[:i], new, *blocks[i + 1:]]

        names, limits = names_of(block), limits_of(block)
        required = "person" in REQUIRED.get(block["type"], ())
        if not block.get("negate") and block["type"] not in WHOLE:
            for key, label, left in names if len(names) > 1 or required else ():
                add(f"{i}.{key}", label, replaced(left), block)
            for key, label, left in limits if names or required or len(limits) > 1 else ():
                add(f"{i}.{key}", label, replaced(left), block, PERIOD if key == "period" else LIMIT)
            if wide := wider(block, domain_of):
                add(f"{i}.wider", name_label("client", block["client"]), replaced(wide), None, WIDER, name_label("domain", wide["domain"]))
        # 이름이 하나뿐이면 그것만 빼고 "5년 이상"만 남길 수 없어 블록째 뺀다. 상대가 꼭 있어야 하는 블록도 상대를 빼는 건 블록째다
        if block.get("negate") or block["type"] in WHOLE or required or len(names) + (len(limits) if not names else 0) <= 1:
            add(str(i), describe(block), [*blocks[:i], *blocks[i + 1:]], step=REST if names or block.get("negate") or block["type"] in WHOLE else LIMIT)
    # "A사에서 DBA 했고 A사에서 Java 쓴 사람"처럼 같은 말이 두 번 나오면 어느 쪽인지 붙인다
    said = Counter(c["label"] for c in out if not c["broader"])
    for c in out:
        if (block := c.pop("inside")) and said[c["label"]] > 1:
            c["label"] = f"{c['label']} ({describe(block)})"
    return out


def wider(block, domain_of):
    """고객사를 그 도메인으로 넓힌 블록. 사업·프로젝트나 도메인을 같이 물었거나, 고객사를 모두 해야 하거나, 도메인을 모르면 None."""
    client = block.get("client")
    if not client or block.get("domain") or block.get("project") or (client["match"] == "all" and len(client["texts"]) > 1):
        return None
    domains = list(dict.fromkeys(map(domain_of, client["texts"])))
    return None if None in domains else {**{k: v for k, v in block.items() if k != "client"}, "domain": {"match": "any", "texts": domains}}


def names_of(block):
    """이름 조건 [(자리, 표시, 뺀 블록)]. 모두 맞아야 하는 값이 여럿이면("Java와 Kafka 둘 다") 하나씩 나눈다. 꼭 있어야 하는 칸은 뺀다."""
    out = []
    for field in NAMES:
        if not (value := block.get(field)) or field in REQUIRED.get(block["type"], ()):
            continue
        # "22년 KEPLA"의 연도는 사업 범위와 기간 두 곳에 있다. 사업만 빼면 기간이 말없이 남는다
        gone = {field, "period"} if field == "project" and dated(block) else {field}
        rest = {k: v for k, v in block.items() if k not in gone}
        if field in LISTS and value["match"] == "all" and len(value["texts"]) > 1:
            for n, text in enumerate(value["texts"]):
                texts = [t for m, t in enumerate(value["texts"]) if m != n]
                out.append((f"{field}{n}", text, {**rest, field: {**value, "texts": texts}}))
        else:
            out.append((field, name_label(field, value), rest))
    return out


def limits_of(block):
    """기간, 횟수, 연수처럼 좁히는 조건 [(자리, 표시, 뺀 블록)]."""
    return [(fields[0].removeprefix("min_"), limit_label(block, fields), {k: v for k, v in block.items() if k not in fields})
            for fields in LIMITS if any(block.get(f) is not None for f in fields) and not (fields == ("period",) and dated(block))]


def dated(block):
    """기간이 사업 범위("22년 KEPLA")에서 온 것인지. 기간만 빼도 범위에 연도가 남아 그대로라 따로 빼지 않는다.
    범위에 적힌 연도가 기간의 시작이나 끝과 같을 때만이다 ("5년차 유지보수"와 "최근 5년"은 따로 물은 조건이다)."""
    years = {year[-2:] for year in re.findall(r"(\d{2,4})\s*년", (block.get("project") or {}).get("conditions") or "")}
    period = block.get("period") or {}
    return any((period.get(end) or "")[2:4] in years for end in ("from", "to"))


def describe(block):
    """블록 하나를 화면에 보여 줄 말로."""
    kind = block["type"]
    if block == FREE:
        return "지금 투입 가능"
    if kind == "compare":
        return f"{describe({**block['left'], 'type': 'participation'})}, {describe({**block['right'], 'type': 'participation'})} 비교"
    names = [name_label(f, block[f]) for f in NAMES if block.get(f) and not (kind == "worked_with" and f == "person")]
    text = " · ".join(names + [label for _, label, _ in limits_of(block)])
    if kind == "worked_with":
        text = " · ".join(filter(None, [f"{block['person']}님과 같이 일함", text]))
    elif kind == "program_all_stages":
        text = f"{text} 모든 단계"
    elif kind == "pre_hire":
        text = f"입사 전 {text}" if text else "입사 전 이력"
    text = text or "프로젝트 이력"
    return f"{text} 제외" if block.get("negate") else text


def name_label(field, value):
    if field == "person":
        return value
    if field == "project":
        text, scope = value.get("text", ""), value.get("conditions")
        return text if not scope or scope in text else f"{text} {scope}"
    texts = value["texts"]
    label = (" · " if value["match"] == "all" else " 또는 ").join(texts[:SHOWN])
    return label if len(texts) <= SHOWN else f"{label} 등 {len(texts)}개"


def limit_label(block, fields):
    if fields == ("period",):
        label = period_label(block["period"])
        return f"{label} {'경력 시작' if block.get('basis') == 'career' else '입사'}" if block["type"] == "hire_period" else label
    low, high = (block.get(f) for f in (fields * 2)[:2])
    if len(fields) == 1:
        return f"{low:g}번 이상"
    if fields[0] == "min_proficiency":
        before, unit = "숙련도 ", ""
        low, high = (None if low == "하" and high else low), (None if high == "상" and low else high)
        if "상" == low or "하" == high:
            return f"{before}{low or high}"
    else:
        before, unit = ("", "년") if fields[0] == "min_years" else ("프로젝트 ", "개")
        low, high = (None if n is None else f"{n:g}" for n in (low, high))
    if block["type"] == "hire_period":
        before = "경력 " if block.get("basis") == "career" else "입사 "
    if low == high:
        return f"{before}{low}{unit}"
    if low is not None and high is not None:
        return f"{before}{low}~{high}{unit}"
    return f"{before}{low}{unit} 이상" if high is None else f"{before}{high}{unit} 이하"


def period_label(period):
    if period["kind"] == "current":
        return "지금 참여 중"
    if period["kind"] == "recent_years":
        years = period["value"]
        return f"최근 {years:g}년" if years >= 1 else f"최근 {round(years * 12)}개월"
    start, end = period.get("from"), period.get("to")
    if start and end and start[:4] == end[:4] and start.endswith("01-01") and end.endswith("12-31"):
        return f"{start[:4]}년"
    if start and start.endswith("01-01"):
        start = f"{start[:4]}년"
    if end and end.endswith("12-31"):
        end = f"{end[:4]}년"
    if start and end:
        return f"{start}~{end}"
    return f"{start} 이후" if start else f"{end}까지"
