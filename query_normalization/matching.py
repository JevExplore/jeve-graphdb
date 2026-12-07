import copy
import re
import unicodedata
from collections import defaultdict
from itertools import chain

from cypher_conversion.build import or_groups
from query_normalization.data import cached, dictionary, master, people

NAME_FIELDS = ["person", "client", "program", "project"]
MASTER_FIELDS = {"domain": ["name"], "tech": ["name"], "role": ["name", "full_name", "ko_name"]}
FIELDS = [*NAME_FIELDS, *MASTER_FIELDS]
WORKS = ["client", "program", "project"]
PROJECT_FIELDS = {"program", "project"}  # 한 블록에 하나만 둔다. 둘 다 두면 그 사업에 속한 프로젝트만 찾는다 (#151)
SIDES = ("left", "right")  # 비교 블록의 두 쪽. 참여 블록과 같은 조건 칸을 갖는다 (#129)
LEGAL_FORMS = ("주식회사", "유한회사", "(주)", "(유)", "(사)", "(학)")
PROGRAM_ALIAS = re.compile(r"(?<![A-Za-z])[A-Z]{3,}(?![A-Za-z])")
VERSION = re.compile(r"^(?P<head>.*?\D)\s*v?\d+(?:\.\d+)*[a-z]?$", re.IGNORECASE)
SPACES = r"\s*"
LETTER = re.compile(r"[A-Za-z]")
# 이름 끝에 붙어 오는 말과 가운데 낀 말("KEPLA 사업 2차"). 원래 글자로 못 찾을 때만 뗀다. 맨 앞("사업 관리 시스템")은 안 뗀다
SUFFIXES = {"person": re.compile(r"(?<=\S)\s*[님씨]$"), **dict.fromkeys(WORKS, re.compile(r"(?<=\S)\s*(사업|프로젝트)$"))}
INSIDE = re.compile(r"(?<=\S)\s+(사업|프로젝트)(?=\s)")
GROUP_SUFFIX = re.compile(r"(?<=.)(역할|직군|직|담당|업무|쪽|자)$")
DOMAIN_SUFFIX = re.compile(r"(?<=..)(업계|업|권)$")
GIVEN_MIN = 2
# 찾아볼 목록 순서. 분해의 project 칸은 프로젝트 → 사업, 전 단계 참여 블록은 사업부터 (#70)
LOOKUP = {"person": ["person"], "client": ["client", "project", "program"],
          "project": ["project", "program", "client"], "program": ["program", "project", "client"]}


def lookup_key(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).casefold())


def loose_key(text):
    return re.sub(r"[-._]", "", lookup_key(text))


def client_key(text):
    for form in LEGAL_FORMS:
        text = text.replace(form, "")
    return lookup_key(text)


def unique_index(entries, excluded=()):
    """키 → (코드, 방법). 여러 코드로 가는 키와 제외 키는 뺀다 (팀 normalizer와 같다)."""
    index, ambiguous = {}, set(excluded)
    for key, code, method in entries:
        if key and index.setdefault(key, (code, method))[0] != code:
            ambiguous.add(key)
    return {key: hit for key, hit in index.items() if key not in ambiguous}


@cached
def indexes(kind):
    """master 칸은 일치한 칸 이름(name, full_name, ko_name)을 방법으로 남긴다."""
    names = [(e[f], e["id"], f) for e in master(kind) for f in MASTER_FIELDS[kind] if e.get(f)]
    found = {"master": unique_index((lookup_key(n), code, f) for n, code, f in names)}
    if kind == "domain":
        return found
    words = dictionary(kind)
    excluded = {lookup_key(t) for t in words["excluded"]}
    ids = {code for _, code, _ in names}  # 그래프에 아직 없는 코드는 별칭으로 정하지 않는다
    aliases = ((lookup_key(a), code, "dictionary") for a, code in words["aliases"] if code in ids)
    found["dictionary"] = unique_index(aliases, excluded)
    if kind == "tech":
        found["loose"] = unique_index((loose_key(n), code, "loose") for n, code, _ in names)
    if kind == "role":
        found["no_answer"] = {lookup_key(t) for t in words["no_answer"]}
        roles = master("role")
        found["groups"] = defaultdict(list)
        for r in roles:
            found["groups"][r.get("group")].append(r["id"])
        abbrs = [(r["name"], r["id"]) for r in roles if r["name"].isascii() and r["name"].isupper()]
        found["abbrs"] = sorted(abbrs, key=lambda r: -len(r[0]))
    return found


def program_aliases(programs, projects):
    """사업 이름 속 영문 단어(MIRAK, SOFA) 중 기술·역할 이름이 아니고, 다른 사업과 그 사업 밖 프로젝트 이름에 없는 것."""
    terms = {key for kind in ("tech", "role") for key in [*indexes(kind)["master"], *indexes(kind)["dictionary"]]}
    project_names = {p["id"]: p["name"] for p in projects}
    aliases = {}
    for program in programs:
        outside = [p["name"] for p in programs if p is not program]
        outside += [name for pid, name in project_names.items() if pid not in program["project_ids"]]
        for word in PROGRAM_ALIAS.findall(program["name"]):
            if lookup_key(word) not in terms and not any(word in name for name in outside):
                aliases.setdefault(program["id"], []).append(word)
    return aliases


@cached
def person_index():
    """사람 이름 조회 키 → {코드: 방법}."""
    index = defaultdict(dict)
    for person in people():
        if name := person["person_name"]:
            index[lookup_key(name)][person["person_id"]] = "name"
    return index


@cached
def name_index():
    """고객사·사업·프로젝트 → {조회 키: {코드: 방법}}. 먼저 넣은 방법이 남는다."""
    index = defaultdict(lambda: defaultdict(dict))

    def add(kind, code, names, method, key=lookup_key):
        for name in filter(None, names):
            index[kind][key(name)].setdefault(code, method)

    clients = master("client")
    for client in clients:
        for field in ("name", "display_name", "abbr"):
            add("client", client["id"], [client.get(field)], field, client_key)
    client_ids = {client["id"] for client in clients}
    words = dictionary("client")
    excluded = {client_key(t) for t in words["excluded"]}
    for alias, code in words["aliases"]:
        if code in client_ids and client_key(alias) not in excluded:
            add("client", code, [alias], "dictionary", client_key)
    programs, projects = master("program"), master("project_master")
    aliases = program_aliases(programs, projects)
    for program in programs:
        add("program", program["id"], [program["name"]], "name")
        add("program", program["id"], aliases.get(program["id"], []), "abbr")
    for project in projects:
        add("project", project["id"], [project["name"]], "name")
    return index


def find_name(kind, text):
    """이름 칸 표현 → {코드: 방법}. 목록 이름과 글자가 같아야 한다."""
    index = person_index() if kind == "person" else name_index()[kind]
    return index.get(client_key(text) if kind == "client" else lookup_key(text), {})


def given_name(text):
    """그 글자(2글자 이상)로 끝나는 사람 이름 ("민수" → 김민수, 남궁민수). 성이 몇 글자인지 몰라도 된다."""
    if len(key := lookup_key(text)) < GIVEN_MIN:
        return {}
    return {code: "given_name" for name, codes in person_index().items() if name.endswith(key) for code in codes}


@cached
def mention_index():
    """질문에서 찾을 이름 → 코드 (#91). 사람(전체 이름), 고객사, 사업, 프로젝트, 기술(master, 사전)."""
    index = defaultdict(set)
    for names in (person_index(), *name_index().values()):
        for key, codes in names.items():
            index[key].update(codes)
    for found in ("master", "dictionary"):
        for key, (code, _) in indexes("tech")[found].items():
            index[key].add(code)
    return index


def mentioned(question):
    """질문에 나온 이름 [(질문 속 표현, 코드)]. 겹치면 긴 이름만 남긴다 ("SKT" 안의 "KT", "자바스크립트" 안의 "자바")."""
    compact = lookup_key(question)
    hits = [(s["start"], s["end"], codes) for key, codes in mention_index().items() if key in compact
            for s in spans(question, key)]
    return [(question[a:b], codes) for a, b, codes in hits
            if not any(c <= a and b <= d and d - c > b - a for c, d, _ in hits)]


def spans(question, text):
    """질문에서 그 표현이 나온 자리 [{"start", "end"}] (유니코드 글자 단위, end는 포함 안 함).
    띄어쓰기, 대소문자 차이는 무시한다. 영문으로 시작하거나 끝나면 다른 영문 단어 안("Food"의 "Foo")은 뺀다."""
    if not (compact := re.sub(r"\s+", "", text)):
        return []
    pattern = r"\s*".join(map(re.escape, compact))
    if LETTER.fullmatch(compact[0]):
        pattern = rf"(?<!{LETTER.pattern}){pattern}"
    if LETTER.fullmatch(compact[-1]):
        pattern = rf"{pattern}(?!{LETTER.pattern})"
    return [{"start": m.start(), "end": m.end()} for m in re.finditer(pattern, question, re.IGNORECASE)]


def role_suffix(text):
    """역할 약어로 끝나면 그 역할 ("개발 PL" → PL). 약어 바로 앞이 영문·숫자면 아니다 (DBA를 BA로 읽지 않게)."""
    text = unicodedata.normalize("NFKC", text).strip().upper()
    compact = re.sub(r"\s+", "", text)
    for abbr, code in indexes("role")["abbrs"]:
        if len(compact) > len(abbr) and re.search(rf"(?<![A-Z0-9]){SPACES.join(map(re.escape, abbr))}$", text):
            return code


def role_group(text):
    """역할 묶음 이름이면 소속 역할 코드 ("관리 역할" → PM, PO, PL, PMO, TL). 사전에 있는 말("자문")은 묶음으로 안 본다."""
    name = GROUP_SUFFIX.sub("", lookup_key(text))
    return [] if any(resolve("role", name)) else [*indexes("role")["groups"].get(name, [])]


def domain_group(text):
    """이름에 그 말이 들어간 도메인 코드 ("금융" → 제1금융, 제2금융)."""
    key = DOMAIN_SUFFIX.sub("", lookup_key(text))
    return [d["id"] for d in master("domain") if len(key) > 1 and spans(d["name"], key)]


def resolve(kind, text):
    """(코드, 방법). 못 찾으면 (None, None), 사전이 정할 수 없다고 한 표기는 (None, "no_answer")."""
    found, key = indexes(kind), lookup_key(text)
    if hit := found["master"].get(key) or found.get("dictionary", {}).get(key):
        return hit
    if kind == "tech":
        if hit := found["loose"].get(loose_key(text)):
            return hit
        if (m := VERSION.match(unicodedata.normalize("NFKC", text).strip())) and (head := m["head"].strip()):
            if hit := found["master"].get(lookup_key(head)) or found["loose"].get(loose_key(head)):
                return hit[0], "version"
    if kind == "role":
        if key in found["no_answer"]:
            return None, "no_answer"
        if code := role_suffix(text):
            return code, "suffix"
    return None, None


def term_value(kind, text):
    """기술·역할·도메인 값 객체. 사전에 없으면 Jev 판정(pending), 사전이 정할 수 없다고 한 역할은 not_found."""
    code, method = resolve(kind, text)
    if code:
        return {"text": text, "codes": [code], "status": "confirmed", "method": method}
    group = {"role": role_group, "domain": domain_group}.get(kind)
    if group and not method and (codes := group(text)):
        return {"text": text, "codes": codes, "status": "confirmed", "method": "group"}
    return {"text": text, "codes": [], "status": "not_found" if method == "no_answer" else "pending"}


def name_value(kind, text, conditions=None):
    """(칸, 값 객체). 후보가 여럿이면(동명이인) 모두 넣는다.
    고객사·사업·프로젝트는 LOOKUP 순서로 세 목록을 찾아, 찾은 종류의 칸으로 옮긴다 ("SOFA 프로젝트"를 고객사로 분해한 경우).
    어디에도 없는 고객사는 Jev 판정(pending)으로 넘긴다.
    원래 글자로 먼저 찾고, 없으면 끝에 붙어 온 말("사업", "프로젝트", "님", "씨")을 하나씩 떼며 찾는다.
    사람은 그래도 전체 이름이 없으면 호칭을 뗀 글자로 끝나는 이름을 찾는다.
    그래도 없으면 그 글자들에서 가운데 낀 띄어 쓴 말("KEPLA 사업 2차"의 사업)까지 떼고 찾는다.
    값의 text는 질문에 이어서 나오는 글자로 남긴다. 가운데 말을 떼서 찾았으면 떼기 전 글자, 못 찾으면 끝 말만 뗀 글자다
    (질문 속 위치를 찾고, 다음 판정에 원래 표현을 넘기려고).
    사업·프로젝트 범위를 좁히는 말(conditions)은 사업·프로젝트 값에만 남긴다."""
    said = [text.strip()]
    while (shorter := SUFFIXES[kind].sub("", said[-1])) != said[-1]:
        said.append(shorter)
    forms = dict(zip(said, said))  # 찾을 글자 → 값에 남길 글자
    for surface in said if kind in WORKS else ():
        forms.setdefault(INSIDE.sub("", surface), surface)
    hits = ((found_kind, surface, codes) for form, surface in forms.items() for found_kind in LOOKUP[kind]
            if (codes := find_name(found_kind, form)))
    if kind == "person":  # 전체 이름이 어디에도 없을 때만 끝 글자로
        hits = chain(hits, (("person", said[-1], codes) for codes in [given_name(said[-1])] if codes))
    if hit := next(hits, None):
        found_kind, surface, codes = hit
        method = next(iter(codes.values())) if len(codes) == 1 else "all_candidates"
        value = {"text": surface, "codes": sorted(codes), "status": "confirmed", "method": method}
    else:
        found_kind, value = kind, {"text": said[-1], "codes": [], "status": "pending" if kind == "client" else "not_found"}
    if conditions and found_kind in ("program", "project"):
        value["conditions"] = conditions
    return found_kind, value


def match_names(names):
    """분해의 names → 값 객체를 하나씩 담은 참여 블록 (#91). 같은 이름은 한 번만.
    블록 값과 같이 찾은 종류의 칸으로 옮기고, 사업·프로젝트 판정도 블록처럼 거치게 참여 블록 모양으로 둔다."""
    seen = dict.fromkeys((n["field"], n["text"].strip(), n.get("conditions")) for n in names if n["text"].strip())
    return [{"type": "participation", **dict([name_value(*name)])} for name in seen]


def has_person(text):
    """기술·역할·도메인 표현에 직원 이름이 들어 있는지 ("이서연 PM")."""
    key = lookup_key(text)
    return any(name in key for name in person_index())


def move_domains(block):
    """고객사 칸에 들어간 도메인 이름("제1금융 프로젝트")은 도메인 칸으로 옮긴다."""
    client = block.get("client")
    if not client or not (domains := [t for t in client["texts"] if term_value("domain", t)["codes"]]):
        return
    client["texts"] = [t for t in client["texts"] if t not in domains]
    block["domain"] = {"match": "any", **block.get("domain", {})}
    block["domain"]["texts"] = block["domain"].get("texts", []) + domains
    if not client["texts"]:
        del block["client"]


class Unsupported(ValueError):
    """블록으로 나타낼 수 없는 조건. 안내 문구를 담는다."""


def match(result):
    """분해 결과의 표현(texts, 문자열 칸)을 값 객체로 바꾼다.
    사업이나 프로젝트가 이미 있는 블록에 하나 더 들어오면 같은 블록을 하나 더 만든다 ("SOFA랑 KEPLA 둘 다").
    "또는"으로 묶은 고객사 중 다른 칸으로 옮길 이름이 있으면 블록이 "그리고"가 되므로 안내하고 끝낸다 ("SKT나 SOFA").
    "또는" 묶음(or_group, #142)에 든 블록을 나누면 나눈 블록끼리 "또는"이 되어 안내하고 끝낸다
    ("SOFA랑 KEPLA 둘 다 했거나 자바 보유": (SOFA 그리고 KEPLA) 또는 자바를 블록으로 나타낼 수 없다).
    번호가 혼자인 블록은 나눈 블록에 번호가 같이 붙으면 묶음이 생기므로 번호를 뗀다.
    비교 블록은 left와 right를 각각 블록처럼 바꾼다."""
    grouped = or_groups(result["blocks"])
    blocks = []
    for block in result["blocks"]:
        for side in SIDES:
            if side in block and len(match({"blocks": [block[side]]})["blocks"]) > 1:
                raise Unsupported("사업이나 프로젝트 여러 개를 묶어서 비교하는 조건은 아직 찾을 수 없어요. 하나씩 나눠서 물어봐 주세요.")
        move_domains(block)
        for kind in MASTER_FIELDS:
            if value := block.get(kind):
                block[kind] = {"match": value["match"], "values": [term_value(kind, t) for t in value["texts"]]}
        client = block.pop("client", None)
        names = [("client", t, None) for t in (client or {}).get("texts", [])]
        if "person" in block:
            names.append(("person", block.pop("person"), None))
        if project := block.pop("project", None):
            if re.fullmatch(r"\s*(사업|프로젝트)?\s*", project.get("text", "")):
                raise Unsupported("사업이나 프로젝트 이름을 알아보지 못했어요. 이름을 넣어서 다시 물어봐 주세요.")
            kind = "program" if block.get("type") == "program_all_stages" else "project"
            names.append((kind, project["text"], project.get("conditions")))
        found = [name_value(*name) for name in names]
        either = found[:len(client["texts"])] if client and client["match"] == "any" else []
        if len(either) > 1 and any(kind != "client" for kind, _ in either):
            texts = "', '".join(value["text"] for _, value in either)
            raise Unsupported(f"'{texts}'처럼 고객사, 사업, 프로젝트를 \"또는\"으로 묶은 조건은 아직 찾을 수 없어요. 하나씩 나눠서 물어봐 주세요.")
        extra = []
        for kind, value in found:
            if kind == "client":
                block.setdefault("client", {"match": (client or {}).get("match", "any"), "values": []})["values"].append(value)
            elif kind != "person" and PROJECT_FIELDS & block.keys():
                extra.append((kind, value))
            else:
                block[kind] = value
        if extra:
            if block.get("or_group") in grouped:
                texts = "', '".join(value["text"] for _, value in found)
                raise Unsupported(f"'{texts}' 모두 해야 하는 조건을 다른 조건과 \"또는\"으로 묶은 질문은 아직 찾을 수 없어요. "
                                  "조건을 나눠서 물어봐 주세요.")
            block.pop("or_group", None)
        rest = {k: v for k, v in block.items() if k not in PROJECT_FIELDS}
        blocks += [block, *({**copy.deepcopy(rest), kind: value} for kind, value in extra)]
    result["blocks"] = blocks
    return result


def parts(blocks):
    """비교 블록은 left와 right로 나누고, 나머지 블록은 그대로."""
    for block in blocks:
        yield from [block[side] for side in SIDES if side in block] or [block]


def value_objects(blocks):
    """(칸, 값 객체)."""
    for block in parts(blocks):
        for kind in FIELDS:
            if value := block.get(kind):
                yield from ((kind, v) for v in value.get("values", [value]))
