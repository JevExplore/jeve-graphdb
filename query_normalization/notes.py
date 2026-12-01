from query_normalization.masking import TAGS, kind_of, people

COUNTS = {2: "두 ", 3: "세 ", 4: "네 "}
END_MESSAGES = {
    "person": "{}님을 찾을 수 없어서 검색할 수 없어요. 이름을 확인해 주세요.",
    "client": "고객사 목록에서 {}에 맞는 회사를 찾지 못해 검색할 수 없어요.",
    "name": "목록에서 {}에 맞는 것을 찾지 못해 검색할 수 없어요.",
    "term": "{}에 맞는 항목이 목록에 없어서 검색할 수 없어요. 다른 표현으로 다시 질문해 주세요.",
}


def include_all(names):
    """후보가 여럿인 이름(동명이인, 그룹 이름)은 후보를 모두 넣는다. (names, 안내 문장)."""
    names, notes = dict(names), []
    for tag, name in names.items():
        if "chosen" in name or len(name["codes"]) < 2:
            continue
        names[tag] = {**name, "chosen": sorted(name["codes"]), "chosen_by": "all_candidates"}
        n, text = len(name["codes"]), name["text"]
        notes.append(f"'{text}'님이 {COUNTS.get(n, n)}명이라 모두 조건에 넣었어요." if kind_of(tag) == "person"
                     else f"'{text}'에 맞는 후보 {n}개를 모두 조건에 넣었어요.")
    return names, notes


def given_name_notes(names, masked):
    """성을 빼고 부른 이름이 한 사람에게만 맞으면 누구로 찾았는지 알린다. 이번 질문에 나온 이름만."""
    full = {p["person_id"]: p["person_name"] for p in people()}
    return [f"'{name['text']}'님을 {full[code]}님으로 찾았어요."
            for tag, name in names.items() if tag in masked and list(name["codes"].values()) == ["given_name"]
            for code in name["codes"]]


def end_message(failed):
    """[(종류, 표현)] → 끝낼 때의 안내. 같은 문구를 쓰는 표현은 한 문장에 모은다."""
    grouped = {}
    for kind, text in failed:
        key = kind if kind in ("person", "client") else "name" if kind in TAGS else "term"
        grouped.setdefault(key, {})[text] = None
    return "\n".join(END_MESSAGES[key].format(", ".join(f"'{t}'" for t in texts)) for key, texts in grouped.items())
