from query_normalization import projects
from query_normalization.data import people, read
from query_normalization.matching import NAME_FIELDS, value_objects

COUNTS = {2: "두 ", 3: "세 ", 4: "네 "}
SHOWN = 3  # Jev로 찾은 프로젝트 안내에 이름을 보여 줄 개수
END_MESSAGES = {
    "person": "{}님을 찾을 수 없어서 검색할 수 없어요. 이름을 확인해 주세요.",
    "client": "고객사 목록에서 {}에 맞는 회사를 찾지 못해 검색할 수 없어요.",
    "name": "목록에서 {}에 맞는 것을 찾지 못해 검색할 수 없어요.",
    "term": "{}에 맞는 항목이 목록에 없어서 검색할 수 없어요. 다른 표현으로 다시 질문해 주세요.",
}
SCOPE_MESSAGE = "{} 사업에 '{}'에 맞는 프로젝트가 없어서 검색할 수 없어요."


def found_notes(blocks):
    """후보나 묶음을 모두 넣었거나, 성을 뺀 이름이나 Jev로 이름·분야를 찾은 값을 알리는 문장. 같은 값은 한 번만."""
    full = {p["person_id"]: p["person_name"] for p in people()}
    notes = {}
    for kind, value in value_objects(blocks):
        text, n = value["text"], len(value["codes"])
        if value.get("method") == "jev" and kind in ("project", "program"):
            table, what = (projects.masters()[1], "사업을") if kind == "program" else (projects.masters()[0], "프로젝트를")
            said = ", ".join(f"'{t}'" for t in (text, value.get("conditions")) if t)
            names = ", ".join(table[c]["name"] for c in value["codes"][:SHOWN])
            if n > SHOWN:
                what, names = f"프로젝트 {n}개를", f"{names} 외 {n - SHOWN}개"
            notes[f"{said}에 맞는 {what} 찾았어요: {names}"] = None
        elif value.get("method") == "jev" and kind == "client":
            name = next(c["display_name"] for c in read("n_master/client.json") if c["id"] in value["codes"])
            notes[f"'{text}'에 맞는 고객사를 찾았어요: {name}"] = None
        elif value.get("method") in ("jev", "group") and kind == "domain":
            names = ", ".join(d["name"] for d in read("n_master/domain.json") if d["id"] in value["codes"])
            notes[f"'{text}'에 맞는 분야를 찾았어요: {names}"] = None
        elif value.get("method") == "group":
            names = ", ".join(r["name"] for r in read("n_master/role.json") if r["id"] in value["codes"])
            notes[f"'{text}'에 맞는 역할을 모두 조건에 넣었어요: {names}"] = None
        elif value.get("method") == "all_candidates":
            notes[f"'{text}'님이 {COUNTS.get(n, n)}명이라 모두 조건에 넣었어요." if kind == "person"
                  else f"'{text}'에 맞는 후보 {n}개를 모두 조건에 넣었어요."] = None
        elif value.get("method") == "given_name":
            notes[f"'{text}'님을 {full[value['codes'][0]]}님으로 찾았어요."] = None
    return list(notes)


def end_message(failed):
    """못 찾은 값 [{"field", "text"}] → 끝낼 때의 안내. 같은 문구를 쓰는 표현은 한 문장에 모은다.
    사업은 찾았지만 맞는 소속 프로젝트가 없는 값("program"이 있음)은 사업 이름을 넣어 따로 알린다."""
    grouped, scoped = {}, []
    for f in failed:
        if "program" in f:
            scoped.append(SCOPE_MESSAGE.format(projects.masters()[1][f["program"]]["name"], f["scope"]))
            continue
        key = f["field"] if f["field"] in ("person", "client") else "name" if f["field"] in NAME_FIELDS else "term"
        grouped.setdefault(key, {})[f["text"]] = None
    return "\n".join([*scoped, *(END_MESSAGES[key].format(", ".join(f"'{t}'" for t in texts))
                                  for key, texts in grouped.items())])
