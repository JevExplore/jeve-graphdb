import re
import unicodedata
from functools import cache

from query_normalization.masking import TAGS, lookup_key, read

MASTER_FIELDS = {"domain": ["name"], "tech": ["name"], "role": ["name", "full_name", "ko_name"]}
VERSION = re.compile(r"^(?P<head>.*?\D)\s*v?\d+(?:\.\d+)*[a-z]?$", re.IGNORECASE)
SPACES = r"\s*"


def loose_key(text):
    return re.sub(r"[-._]", "", lookup_key(text))


def unique_index(entries, excluded=()):
    """키 → (코드, 방법). 여러 코드로 가는 키와 제외 키는 뺀다 (팀 normalizer와 같다)."""
    index, ambiguous = {}, set(excluded)
    for key, code, method in entries:
        if key and index.setdefault(key, (code, method))[0] != code:
            ambiguous.add(key)
    return {key: hit for key, hit in index.items() if key not in ambiguous}


@cache
def indexes(kind):
    """master 칸은 일치한 칸 이름(name, full_name, ko_name)을 방법으로 남긴다."""
    names = [(e[f], e["id"], f) for e in read(f"n_master/{kind}.json") for f in MASTER_FIELDS[kind] if e.get(f)]
    found = {"master": unique_index((lookup_key(n), code, f) for n, code, f in names)}
    if kind == "domain":
        return found
    dictionary = read(f"nor_dict/{kind}.json")
    excluded = {lookup_key(t) for e in dictionary["entries"] for t in e.get("context_required") or []}
    aliases = ((lookup_key(a), e["id"], "dictionary") for e in dictionary["entries"] for a in e["aliases"])
    found["dictionary"] = unique_index(aliases, excluded)
    if kind == "tech":
        found["loose"] = unique_index((loose_key(n), code, "loose") for n, code, _ in names)
    if kind == "role":
        found["no_answer"] = {lookup_key(t) for t in dictionary["lookup"].get("no_answer") or []}
        abbrs = [(r["name"], r["id"]) for r in read("n_master/role.json") if r["name"].isascii() and r["name"].isupper()]
        found["abbrs"] = sorted(abbrs, key=lambda r: -len(r[0]))
    return found


def role_suffix(text):
    """역할 약어로 끝나면 그 역할 ("개발 PL" → PL). 약어 바로 앞이 영문·숫자면 아니다 (DBA를 BA로 읽지 않게)."""
    text = unicodedata.normalize("NFKC", text).strip().upper()
    compact = re.sub(r"\s+", "", text)
    for abbr, code in indexes("role")["abbrs"]:
        if len(compact) > len(abbr) and re.search(rf"(?<![A-Z0-9]){SPACES.join(map(re.escape, abbr))}$", text):
            return code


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


def matched_value(kind, text):
    code, method = resolve(kind, text) if kind in MASTER_FIELDS else (None, None)
    if code:
        return {"text": text, "codes": [code], "status": "confirmed", "method": method}
    # 사람·고객사·사업·프로젝트와 사전이 정할 수 없다고 한 역할은 User1에게, 나머지는 Sub 3의 Jev 판정으로 간다
    status = "ask_user" if kind in TAGS or method == "no_answer" else "pending"
    return {"text": text, "codes": [], "status": status}


def move_domains(block):
    """고객사 칸에 들어간 도메인 이름("제1금융 프로젝트")은 도메인 칸으로 옮긴다."""
    client = block.get("client")
    if not client or not (domains := [t for t in client.get("texts", []) if resolve("domain", t)[0]]):
        return
    client["texts"] = [t for t in client["texts"] if t not in domains]
    block["domain"] = {"match": "any", **block.get("domain", {})}
    block["domain"]["texts"] = block["domain"].get("texts", []) + domains
    if not client["texts"] and not client.get("values"):
        del block["client"]


def match(result):
    """되돌린 결과에 남은 표현(texts, 문자열 칸)을 값 객체로 바꾼다."""
    for block in result["blocks"]:
        move_domains(block)
        for kind in (*TAGS, *MASTER_FIELDS):
            value = block.get(kind)
            if isinstance(value, str):
                block[kind] = matched_value(kind, value)
            elif isinstance(value, dict) and "texts" in value:
                values = value.get("values", []) + [matched_value(kind, t) for t in value.pop("texts")]
                block[kind] = {"match": value["match"], "values": values}
    return result
