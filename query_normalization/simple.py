"""짧고 흔한 질문은 LLM 없이 규칙으로 나눈다 (#219). 결과 모양은 decompose()와 같다.

문장 전체가 아래 틀에 맞고, 이름 자리의 말이 목록 하나에 글자 그대로 있을 때만 쓴다. 조금이라도 다르면 None을 돌려 LLM에 넘긴다.
놓치는 것은 괜찮고(지금처럼 LLM이 한다) 틀리는 것은 안 된다. 뜻을 정하는 기준은 prompts/decompose_system.md를 따른다.
틀을 고치면 tests/test_simple.py가 평가 질문 전체에서 틀린 것이 없는지 본다.
"""
import os
import re

from query_normalization.data import master
from query_normalization.matching import DOMAIN_SUFFIX, domain_group, find_name, lookup_key, resolve

# 사전에는 기술 하나의 별칭인데 분야를 가리키는 말로도 쓰는 것. 분류 이름이 영어라 broad가 못 거른다
FIELD_WORDS = ("인프라 설계", "화면 설계", "제안")
LONGEST = 80  # 틀이 둘 붙은 질문도 이보다 짧다. 긴 글에서 나눌 자리를 다 찾느라 느려지지 않게
NAME = r"(?P<{}>\S(?:.*?\S)?)"  # 짧은 쪽부터 맞춰서 조사를 이름에 넣지 않는다
WORK, WHAT = NAME.format("work"), NAME.format("what")
YEARS = r"(?: 최소)? (?P<years>\d{1,2})년 ?(?:이상|넘게)"

# (사람을 꾸미는 말, 다음 조건으로 잇는 말)
DID = (r"한|했던|해 ?본|해 ?봤던|해 ?본 적이? 있는|경험이? ?있는", r"했고|해 ?봤고|경험이? ?있고")
USED = (r"쓴|썼던|써 ?본|써 ?봤던|써 ?본 적이? 있는|사용한|사용했던|사용해 ?본|다뤄 ?본", r"썼고|써 ?봤고|사용했고|사용해 ?봤고|다뤄 ?봤고")
JOINED = (r"참여한|참여했던|참여해 ?본", r"참여했고|참여해 ?봤고")
ABLE = (r"보유한|할 ?줄 아는|다룰 ?줄 아는|다룰 수 있는", r"보유하고|할 ?줄 알고|다룰 ?줄 알고")
GOOD = (r"잘 ?하는|잘 다루는", r"잘 ?하고|잘 다루고")
WORKED = (r"일한|일했던|일해 ?본", r"일했고|일해 ?봤고")
IS, HIRED = (r"인", r"이고"), (r"입사한", r"입사했고")
KINDS = ("client", "project", "domain", "role", "tech")
PROJECT = r" (?P<noun>프로젝트|사업)"

RECENT = re.compile(r"최근 (?P<recent>\d{1,2})년 ?(?:간|동안|안에|이내에?|사이에?)? (?P<rest>.+)")
ASK = r"(?: 좀)? (?:찾아|보여|알려|추천해) ?(?:줘|주세요|줄래)"
PEOPLE = re.compile(rf"(?P<core>.+) (?P<noun>사람|직원|분)들?(?:(?:을|를|은|이)?(?:{ASK})?| ?(?:있어|있나|있나요|있을까)|(?:은|이)? 누구(?:야|예요|인가요|지)?"
                    r"|(?P<count>(?:은|이)? 몇 ?명(?:이야|이에요|인가요|이지|있어)?))")  # "몇 명 알려줘"는 몇 사람만 알려 달라는 말일 수 있어 뺀다
PROFILE = re.compile(rf"{WHAT}(?:님|씨)? (?:이력|프로필)(?:을|를)?{ASK}")
AMONG = re.compile(r" (?:사람|직원|분)들? 중(?:에서|에)?,? ")


def enabled():
    return os.getenv("RULE_DECOMPOSE", "on").lower() not in ("off", "0", "false")


def decompose(question):
    """규칙으로 나눈 결과. 틀에 안 맞으면 None. 이어지는 질문은 앞 질문을 고치는 말일 수 있어 부르는 쪽(pipeline.ask)이 넘기지 않는다."""
    if len(question) > LONGEST:
        return None
    text = re.sub(r"[\s?.!~]+$", "", re.sub(r"\s+", " ", question).strip())
    text = re.sub(r"(?<=프로젝트|. 사업) 참여자", "에 참여한 사람", text)
    if (found := PROFILE.fullmatch(text)) and kind_of(found["what"]) == "person":
        return result([{"type": "person", "negate": False, "person": found["what"]}])
    if not (asked := PEOPLE.fullmatch(text)):
        return None
    core, period = asked["core"], None
    if asked["noun"] == "분" and core.endswith(" 한"):  # "PM 한 분"은 한 명이라는 말로 더 많이 쓴다
        return None
    if recent := RECENT.fullmatch(core):
        core, period = recent["rest"], {"kind": "recent_years", "value": int(recent["recent"])}
    parsed = [blocks for blocks in readings(core) if period is None or dated(blocks, period)]
    if not parsed or any(blocks != parsed[0] for blocks in parsed):  # 두 가지로 읽히면 넘긴다
        return None
    return result(parsed[0], {"type": "count" if asked["count"] else "find"})


def result(blocks, answer_shape=None):
    return {"mode": "new", "blocks": blocks, "names": [], "answer_shape": answer_shape or {"type": "find"}, "fallback": None}


def dated(blocks, period):
    """"최근 3년"은 조건이 하나인 참여에만 붙인다. 둘이면 어디까지 걸리는지 모른다."""
    [first, *more] = blocks
    if more or first["type"] != "participation" or "min_years" in first:
        return False
    first["period"] = period
    return True


def readings(core):
    """읽을 수 있는 모든 방법 [[블록, ...]]. 조건 하나, "A 해 본 사람 중에 B 써 본", "A 해 봤고 B 써 본"."""
    if one := clause(core, last=True):
        yield [one]
    for m in AMONG.finditer(core):
        if (first := clause(core[:m.start()], last=True)) and (second := clause(core[m.end():], last=True)):
            yield [first, second]
    for m in re.finditer(r",? ", core):
        # "SKT 프로젝트에서 PM 해 봤고 Kafka 써 본"은 Kafka도 SKT 이야기인지 모른다
        first = clause(core[:m.start()], last=False)
        if first and sum(kind in first for kind in KINDS) <= 1 and (second := clause(core[m.end():], last=True)):
            yield [first, second]


def clause(text, last):
    """조건 하나 → 블록. last면 "사람" 앞에서 끝나는 말, 아니면 다음 조건으로 잇는 말."""
    def said(pattern, verbs):
        return re.fullmatch(rf"{pattern} ?(?P<verb>{verbs[0 if last else 1]})", text, re.IGNORECASE)

    # SKT 프로젝트에서 PM 해 본, SKT 프로젝트에서 Kafka 쓴
    for verbs, kinds in ((DID, ("role", "tech")), (USED, ("tech",))):
        if m := said(rf"{WORK} (?P<noun>프로젝트|사업|도메인)에서 {WHAT}(?:을|를|으로|로)?", verbs):
            if (place := work(m)) and kind_of(m["what"]) in kinds:
                return participation(**place, **named(m["what"]))
    # SKT 프로젝트 해 본, SKT 프로젝트에 참여한, SOFA 사업 2년 이상 한. "SKT 프로젝트 하고"도 잇는 말이다
    for pattern, verbs in ((rf"{WORK}{PROJECT}(?:을|를|도)?(?:{YEARS})?", DID if last else (None, rf"{DID[1]}|하고")), (rf"{WORK}{PROJECT}에", JOINED)):
        if (m := said(pattern, verbs)) and (place := work(m)):
            return participation(**place, **years(m))
    # PM 해 본, 자바 5년 이상 한, SKT 해 본
    if (m := said(rf"{WHAT}(?P<josa>을|를|도)?(?:{YEARS})?", DID)) and kind_of(m["what"]) not in (None, "person"):
        if m["verb"] == "한" and not m["josa"] and not m["years"]:  # "PM 한 사람"은 PM 한 명이라는 말일 수 있다
            return None
        return participation(**named(m["what"]), **years(m))
    if (m := said(rf"{WHAT}(?:을|를|도)?(?:{YEARS})?", USED)) and kind_of(m["what"]) == "tech":
        return participation(**named(m["what"]), **years(m))
    # Kafka 할 줄 아는, AWS는 잘하는
    for verbs, level in ((ABLE, {}), (GOOD, {"min_proficiency": "중"})):
        if (m := said(rf"{WHAT}(?:을|를|은|는|도)?", verbs)) and kind_of(m["what"]) == "tech":
            return {"type": "has_skill", "negate": False, **named(m["what"]), **level}
    if (m := said(rf"{WHAT}(?:님|씨)?(?:이랑|랑|하고|과|와) ?(?:같이|함께)", WORKED)) and kind_of(m["what"]) == "person":
        return {"type": "worked_with", "negate": False, "person": m["what"]}
    if m := said(r"(?:총 )?(?:경력|연차)이? (?P<years>\d{1,2})년 이상", IS):
        return {"type": "hire_period", "negate": False, "basis": "career", "min_years": int(m["years"])}
    if m := said(r"(?P<year>(?:19|20)\d\d)년 이후에?", HIRED):
        return {"type": "hire_period", "negate": False, "basis": "hire", "period": {"kind": "range", "from": f"{m['year']}-01-01"}}
    return None


def participation(**conditions):
    return {"type": "participation", "negate": False, **conditions}


def years(m):
    said = m.groupdict().get("years")
    return {"min_years": int(said)} if said else {}


def work(m):
    """"SKT 프로젝트", "SOFA 사업", "금융 도메인"의 앞말 → 칸. "PM 프로젝트", "SKT 사업"처럼 짝이 안 맞으면 None."""
    allowed = {"프로젝트": ("client", "domain", "project"), "사업": ("project",), "도메인": ("domain",)}
    return named(m["work"]) if kind_of(m["work"]) in allowed[m["noun"]] else None


def named(text):
    kind = kind_of(text)
    return {kind: {"text": text}} if kind == "project" else {kind: {"match": "all" if kind == "tech" else "any", "texts": [text]}}


def kind_of(text):
    """글자 그대로 들어 있는 목록의 칸. 없거나 두 목록에 있으면 None.
    역할은 master 이름만 본다. 사전의 "백엔드", "보안 엔지니어"는 LLM이 기술 목록으로 풀어 적는 넓은 말이다. 기술 사전의 넓은 말도 뺀다.
    사업·프로젝트에 숫자가 있으면 차수나 연도를 따로 떼야 해서 넘긴다."""
    kinds = {kind for kind in ("person", "client") if find_name(kind, text)}
    if find_name("program", text) or find_name("project", text):
        kinds.add("project")
    if resolve("role", text)[1] == "name":
        kinds.add("role")
    if (method := resolve("tech", text)[1]) == "name" or (method == "dictionary" and not broad(text)):
        kinds.add("tech")
    if is_domain(text):
        kinds.add("domain")
    kind = kinds.pop() if len(kinds) == 1 else None
    return None if kind == "project" and re.search(r"\d", text) else kind


def broad(text):
    """기술 하나가 아니라 분야를 가리킬 수 있는 말. 기술 이름 둘 이상에 들어 있거나("모니터링") 분류 이름에 있는 말("UI/UX", "장애관리")이다."""
    key, techs = lookup_key(text), master("tech")
    if key in map(lookup_key, FIELD_WORDS):
        return True
    fields = {frozenset(word.split("/")) for t in techs for word in re.split(r"[_,()\s]+", (t.get("category") or "").casefold())}
    return frozenset(key.split("/")) in fields or sum(key in lookup_key(t["name"]) for t in techs) > 1


def is_domain(text):
    """업종 이름이거나 그 앞부분("금융" → 제1금융, "제조" → 제조 대외). 가운데 말("유통/물류/서비스"의 "서비스")은 업종으로 말한 것인지 모른다."""
    if resolve("domain", text)[0]:
        return True
    names = {d["id"]: lookup_key(d["name"]) for d in master("domain")}
    key = DOMAIN_SUFFIX.sub("", lookup_key(text))
    found = domain_group(text)
    return bool(found) and all(re.match(rf"(제\d)?{re.escape(key)}", names[code]) for code in found)
