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
PRIORITY = ["term", *TAGS]
SLOTS = {tag: kind for kind, tag in TAGS.items()}
PLACEHOLDER = re.compile(rf"\[({'|'.join(SLOTS)})\d+\]")
LEGAL_FORMS = ("주식회사", "유한회사", "(주)", "(유)", "(사)", "(학)")
PROGRAM_ALIAS = re.compile(r"(?<![A-Za-z])[A-Z]{3,}(?![A-Za-z])")
GROUP_PREFIX = re.compile(r"[A-Za-z]{2,}(?![A-Za-z0-9])")


def lookup_key(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).casefold())


def client_key(text):
    for form in LEGAL_FORMS:
        text = text.replace(form, "")
    return lookup_key(text)


def is_latin(char):
    return char.isascii() and char.isalnum()


@cache
def skeleton():
    load_dotenv(ROOT / ".env")
    return Path(os.environ["SKELETON_DIR"])


def read(path):
    return json.loads((skeleton() / path).read_text(encoding="utf-8"))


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

    terms = {lookup_key(n) for kind in ("tech", "role") for e in read(f"dictionary/{kind}.json")["entries"]
             for n in [e["name"], *e["aliases"]]}
    terms |= {lookup_key(d["name"]) for d in read("master/domain.json")}
    index.update({("term", key): {} for key in terms})

    for path in sorted((skeleton() / "raw").glob("*.json")):
        person = json.loads(path.read_text(encoding="utf-8"))
        add("person", person["person_id"], [person["person_name"]], "master_name")

    clients = [(c["id"], [c["name"], c["display_name"], c.get("abbr")], "master_name") for c in read("master/client.json")]
    clients += [(e["id"], e["aliases"], "dictionary") for e in read("dictionary/client.json")["entries"]]
    for code, names, method in clients:
        add("client", code, names, method, client_key)
    for code, names, _ in clients:
        prefixes = [m[0] for n in filter(None, names) if (m := GROUP_PREFIX.match(n)) and len(m[0]) < len(n)]
        add("client", code, [p for p in prefixes if lookup_key(p) not in terms], "loose")

    programs, projects = read("master/program.json"), read("master/project_master.json")
    aliases = program_aliases(programs, projects, terms)
    for program in programs:
        add("program", program["id"], [program["name"], *aliases.get(program["id"], [])], "master_name")
    for project in projects:
        add("project", project["id"], [project["name"]], "master_name")
    return dict(index)


def bounded(text, start, end):
    left = start == 0 or not (is_latin(text[start - 1]) and is_latin(text[start]))
    right = end == len(text) or not (is_latin(text[end - 1]) and is_latin(text[end]))
    return left and right


def find_names(text):
    """긴 이름부터, 겹치지 않게 (시작, 끝, 종류, {코드: 방법})."""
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
            if bounded(text, start, end):
                found.append((start, end, kind, codes))
            at = flat.find(key, at + 1)

    chosen = []
    for span in sorted(found, key=lambda s: (s[0] - s[1], PRIORITY.index(s[2]))):
        if all(span[1] <= c[0] or c[1] <= span[0] for c in chosen):
            chosen.append(span)
    return sorted(chosen)


def mask(question, names=None):
    """가린 질문과 {자리표시: {"text", "codes"}}. 재질의는 이전 names를 넘겨 같은 대상에 같은 자리표시를 쓴다."""
    names = dict(names or {})
    tags = {(SLOTS[PLACEHOLDER.fullmatch(tag)[1]], frozenset(n["codes"])): tag for tag, n in names.items()}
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


def leaked_names(text):
    """보호 구간을 뺀 뒤, 영문 이름은 단어 단위로, 나머지는 3글자 이상을 공백 무시 부분 일치로 찾는다."""
    for start, end, kind, _ in reversed(find_names(text)):
        if kind == "term":
            text = text[:start] + " " + text[end:]
    flat = lookup_key(text)
    words = set(re.findall(r"[a-z0-9]+", unicodedata.normalize("NFKC", text).casefold()))
    names = {key for kind, key in name_index() if kind != "term"}
    return sorted(key for key in names if (key in words if key.isascii() else len(key) >= 3 and key in flat))


def value_object(name):
    codes = sorted(name["codes"])
    status = "confirmed" if len(codes) == 1 else "ask_user"
    return {"text": name["text"], "codes": codes, "status": status, "method": name["codes"][codes[0]]}


def unmask(result, names):
    """자리표시를 값 객체로 되돌린다. 모델이 다른 칸에 넣었으면 종류에 맞는 칸으로 옮긴다."""
    for block in result["blocks"]:
        match = block.get("client", {}).get("match", "any")
        found = []
        for kind in TAGS:
            value = block.pop(kind, None)
            texts = [t.strip() for t in (value["texts"] if isinstance(value, dict) else [value] if value else [])]
            found += [t for t in texts if t in names]
            kept = [PLACEHOLDER.sub(lambda m: names.get(m[0], {}).get("text", m[0]), t) for t in texts if t not in names]
            if kept:
                block[kind] = {"match": match, "texts": kept} if kind == "client" else kept[0]
        for tag in found:
            kind, restored = SLOTS[PLACEHOLDER.fullmatch(tag)[1]], value_object(names[tag])
            if kind == "client":
                block.setdefault("client", {"match": match}).setdefault("values", []).append(restored)
            else:
                block[kind] = restored
    return result
