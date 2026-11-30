import copy
import json
import os
import re
import unicodedata
from collections import Counter, defaultdict
from functools import cache
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
TAGS = {"person": "사람", "client": "고객사", "program": "사업", "project": "프로젝트"}
FIELDS = [*TAGS, "tech", "role", "domain"]
PRIORITY = ["term", *TAGS]
SLOTS = {tag: kind for kind, tag in TAGS.items()}
PLACEHOLDER = re.compile(rf"\[({'|'.join(SLOTS)})\d+\]")
LEGAL_FORMS = ("주식회사", "유한회사", "(주)", "(유)", "(사)", "(학)")
PROGRAM_ALIAS = re.compile(r"(?<![A-Za-z])[A-Z]{3,}(?![A-Za-z])")
GROUP_PREFIX = re.compile(r"[A-Za-z]{2,}(?![A-Za-z0-9])")
HONORIFIC = re.compile(r"\s?[님씨]")
HONORED_TAG = re.compile(rf"(\[{TAGS['person']}\d+\]){HONORIFIC.pattern}")
UNKNOWN_NAME = re.compile(r"(?<![가-힣])[가-힣]{3}(?=\s?[님씨])")
CLIENT_TAILS = ("계열사", "계열", "그룹사", "그룹", "관계사", "자회사", "고객사", "주식회사", "유한회사", "프로젝트", "사업", "전체",
                "관련", "출신", "경력", "근무", "재직", "시절", "담당", "향", "쪽", "측", "건", "일", "때", "등", "외",
                "에서", "에선", "에게서", "에게", "에겐", "엔", "한테서", "한테", "한텐", "으로", "이랑", "하고", "부터", "까지", "처럼", "보다", "이나", "이든지", "이든", "든지", "든",
                "뿐", "은", "는", "이", "가", "을", "를", "에", "의", "와", "과", "도", "로", "랑", "만", "나")
CODA_TAILS = {"이", "이랑", "이나", "이든", "이든지", "은", "을", "과", "으로"}
END_TAILS = {"이", "가", "은", "는", "을", "를", "의", "나", "이나"}


def lookup_key(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).casefold())


def kind_of(tag):
    return SLOTS[PLACEHOLDER.fullmatch(tag)[1]]


def client_key(text):
    for form in LEGAL_FORMS:
        text = text.replace(form, "")
    return lookup_key(text)


def is_latin(char):
    return char.isascii() and char.isalnum()


@cache
def data_dir():
    load_dotenv(ROOT / ".env")
    if not (path := os.environ.get("DATA_DIR")):
        raise RuntimeError(".env에 DATA_DIR(n_data 폴더 경로)을 설정하세요")
    return Path(path)


def read(path):
    return json.loads((data_dir() / path).read_text(encoding="utf-8"))


@cache
def people():
    return [json.loads(path.read_text(encoding="utf-8")) for path in sorted((data_dir() / "n_raw").glob("*.json"))]


def program_aliases(programs, projects, terms):
    """사업 이름 속 영문 단어 중 다른 사업과 그 사업 밖 프로젝트 이름에 없는 것."""
    project_names = {p["id"]: p["name"] for p in projects}
    aliases = {}
    for program in programs:
        outside = [p["name"] for p in programs if p is not program]
        outside += [name for pid, name in project_names.items() if pid not in program["project_ids"]]
        for word in PROGRAM_ALIAS.findall(program["name"]):
            if lookup_key(word) not in terms and not any(word in name for name in outside):
                aliases.setdefault(program["id"], []).append(word)
    return aliases


@cache
def name_index():
    """(종류, 조회 키) → {코드: 방법}. 먼저 넣은 방법이 남는다. term(기술·역할·도메인)은 가리지 않는 보호 구간이다."""
    index = defaultdict(dict)

    def add(kind, code, names, method, key=lookup_key):
        for name in filter(None, names):
            index[kind, key(name)].setdefault(code, method)

    terms = {lookup_key(n) for kind in ("tech", "role") for e in read(f"nor_dict/{kind}.json")["entries"]
             for n in [e["name"], *e["aliases"]]}
    terms |= {lookup_key(d["name"]) for d in read("n_master/domain.json")}
    index.update({("term", key): {} for key in terms})

    for person in people():
        add("person", person["person_id"], [person["person_name"]], "name")
        add("given", person["person_id"], [person["person_name"][1:]], "given_name")

    clients = [(c["id"], c.get(f), f) for c in read("n_master/client.json") for f in ("name", "display_name", "abbr")]
    clients += [(e["id"], a, "dictionary") for e in read("nor_dict/client.json")["entries"] for a in e["aliases"]]
    for code, name, method in clients:
        add("client", code, [name], method, client_key)
        add("client", code, [name], method)
    for code, name, _ in clients:
        if name and (m := GROUP_PREFIX.match(name)) and len(m[0]) < len(name) and lookup_key(m[0]) not in terms:
            add("client", code, [m[0]], "prefix")

    programs, projects = read("n_master/program.json"), read("n_master/project_master.json")
    aliases = program_aliases(programs, projects, terms)
    for program in programs:
        add("program", program["id"], [program["name"]], "name")
        add("program", program["id"], aliases.get(program["id"], []), "abbr")
    for project in projects:
        add("project", project["id"], [project["name"]], "name")
    return dict(index)


def bounded(text, start, end):
    left = start == 0 or not (is_latin(text[start - 1]) and is_latin(text[start]))
    right = end == len(text) or not (is_latin(text[end - 1]) and is_latin(text[end]))
    return left and right


def tail_start(text):
    """끝까지 조사나 "계열", "그룹" 같은 말로만 이어지는 부분이 시작하는 위치. 없으면 len(text).
    받침이 있어야 붙는 조사("이", "은")는 받침 없는 글자 뒤에서 떼지 않는다 ("LG디스플레이"를 "LG디스플레"로 자르지 않게).
    뒤에 다른 조사가 붙지 않는 조사("가", "나")는 맨 끝에서만 뗀다 ("LG마그나에서"를 "LG마그"로 자르지 않게)."""
    valid, start = [False] * len(text) + [True], len(text)
    for i in range(len(text) - 1, -1, -1):
        valid[i] = any(text.startswith(tail, i) and valid[i + len(tail)]
                       and (tail not in END_TAILS or i + len(tail) == len(text))
                       and not (i and tail in CODA_TAILS and (ord(text[i - 1]) - ord("가")) % 28 == 0)
                       for tail in CLIENT_TAILS)
        if valid[i]:
            start = i
    return start


@cache
def surnames():
    return {p["person_name"][0] for p in people()}


def find_names(text):
    """긴 이름부터, 겹치지 않게 (시작, 끝, 종류, {코드: 방법}).
    성을 뺀 이름과 명단에 없는 세 글자 이름(코드 없음)은 뒤에 "님", "씨"가 붙을 때만 사람으로 본다.
    성을 뺀 이름 앞에 한글이 붙어 있으면 그 한글까지 명단에 없는 이름으로 본다 ("봉광호님"을 최광호, 이광호로 잡지 않게).
    길이와 종류가 같으면 명단에 있는 이름을 먼저 고른다 ("이서연님"을 명단 밖 이름으로 잡지 않게).
    고객사 바로 뒤에 조사나 "계열", "그룹" 같은 말이 아닌 한글이 붙으면 거기까지 목록에 없는 고객사로 본다
    ("LG전자"를 LG유플러스, LG화학으로 잡지 않게)."""
    flat, origin = "", []
    for i, char in enumerate(text):
        piece = lookup_key(char)
        flat += piece
        origin += [i] * len(piece)

    found = []
    for (kind, key), codes in name_index().items():
        at = flat.find(key)
        while at != -1:
            start, end = origin[at], origin[at + len(key) - 1] + 1
            if kind == "given":
                if HONORIFIC.match(text, end):
                    left = start
                    while left and "가" <= text[left - 1] <= "힣":
                        left -= 1
                    found.append((left, end, "person", codes if left == start else {}))
            elif bounded(text, start, end):
                found.append((start, end, kind, codes))
            at = flat.find(key, at + 1)
    found += [(m.start(), m.end(), "person", {}) for m in UNKNOWN_NAME.finditer(text) if m[0][0] in surnames()]

    chosen = []
    for span in sorted(found, key=lambda s: (s[0] - s[1], PRIORITY.index(s[2]), not s[3])):
        if all(span[1] <= c[0] or c[1] <= span[0] for c in chosen):
            chosen.append(span)
    chosen.sort()
    for i, (start, end, kind, _) in enumerate(chosen):
        if kind != "client":
            continue
        limit, stop = chosen[i + 1][0] if i + 1 < len(chosen) else len(text), end
        while stop < limit and "가" <= text[stop] <= "힣":
            stop += 1
        if cut := tail_start(text[end:stop]):
            chosen[i] = (start, end + cut, kind, {})
    return chosen


def mask(question, names=None):
    """가린 질문과 {자리표시: {"text", "codes"}}. 재질의는 이전 names를 넘겨 같은 대상에 같은 자리표시를 쓴다."""
    question, names = unicodedata.normalize("NFC", question), dict(names or {})
    tags = {(kind_of(tag), frozenset(n["codes"])): tag for tag, n in names.items()}
    counts = Counter(kind for kind, _ in tags)
    masked, last = "", 0
    for start, end, kind, codes in find_names(question):
        if kind == "term":
            continue
        identity = (kind, frozenset(codes))
        if identity not in tags:
            counts[kind] += 1
            tags[identity] = f"[{TAGS[kind]}{counts[kind]}]"
            names[tags[identity]] = {"text": question[start:end], "codes": codes}
        masked += question[last:start] + tags[identity]
        last = end
    return masked + question[last:], names


def strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, (dict, list)):
        for value in node.values() if isinstance(node, dict) else node:
            yield from strings(value)


def restore(text, names):
    return PLACEHOLDER.sub(lambda m: names[m[0]]["text"] if m[0] in names and kind_of(m[0]) != "person" else m[0], text)


def masked_texts(decomposed, names):
    """되돌린 글자 → 분해 결과에 있던 모양 ("SKT2차 PM" → "[고객사1]2차 PM")."""
    return {restore(t.strip(), names): t.strip() for t in strings(decomposed) if PLACEHOLDER.search(t)}


def remask(node, masked):
    """원래 글자로 코드를 찾은 값의 text를 분해 결과에 있던 모양으로 돌린다 ("LG전자" → "[고객사1]전자").
    값 전체가 같을 때만 바꿔서 자리표시가 없던 값("DNS")은 건드리지 않는다."""
    def hide(node):
        if isinstance(node, list):
            return [hide(n) for n in node]
        if not isinstance(node, dict):
            return node
        node = {k: hide(v) for k, v in node.items()}
        if "text" in node:
            node["text"] = masked.get(node["text"], node["text"])
        if "texts" in node:
            node["texts"] = [masked.get(t, t) for t in node["texts"]]
        return node
    return hide(node)


def leaked_names(text):
    """가리기와 같은 규칙으로 찾은 이름의 조회 키. 기술·역할·도메인 구간은 뺀다."""
    text = unicodedata.normalize("NFC", text)
    return sorted({lookup_key(text[start:end]) for start, end, kind, _ in find_names(text) if kind != "term"})


def value_object(name):
    """고른 값(chosen)이 있으면 그것으로 확정한다. 후보(codes)는 재질의에서 같은 자리표시를 찾는 데 쓴다."""
    if "chosen" in name:
        return {"text": name["text"], "codes": name["chosen"], "status": "confirmed",
                "method": name.get("chosen_by", "user")}
    codes = sorted(name["codes"])
    status = "confirmed" if len(codes) == 1 else "ask_user"
    return {"text": name["text"], "codes": codes, "status": status, "method": name["codes"][codes[0]] if codes else None}


def unmask(result, names):
    """자리표시를 값 객체로 되돌린다. 값의 text는 자리표시로 둬서 결과에 실명이 남지 않게 한다.
    모델이 다른 칸에 넣었으면 종류에 맞는 칸으로 옮기고, 그 칸이 이미 차 있으면 같은 블록을 하나 더 만든다.
    글자 중간에 낀 자리표시("[고객사1]전자")는 사전에서 찾을 수 있게 원래 글자로 되돌린다. 사람은 되돌리지 않는다.
    호칭만 붙은 사람("[사람1]님")은 호칭을 뗀다."""
    blocks = []
    for block in result["blocks"]:
        match = block.get("client", {}).get("match", "any")
        found, extra = [], []
        for kind in FIELDS:
            if (value := block.pop(kind, None)) is None:
                continue
            texts = [HONORED_TAG.sub(r"\1", t.strip()) for t in (value["texts"] if isinstance(value, dict) else [value])]
            found += [t for t in texts if t in names]
            if kept := [restore(t, names) for t in texts if t not in names]:
                block[kind] = {"match": value["match"], "texts": kept} if isinstance(value, dict) else kept[0]
        for tag in found:
            kind, restored = kind_of(tag), {**value_object(names[tag]), "text": tag}
            if kind == "client":
                block.setdefault("client", {"match": match}).setdefault("values", []).append(restored)
            elif kind in block:
                extra.append((kind, restored))
            else:
                block[kind] = restored
        blocks += [block, *({**copy.deepcopy(block), kind: restored} for kind, restored in extra)]
    result["blocks"] = blocks
    return result
