from functools import cache

from query_normalization.masking import TAGS, kind_of, people, read

COUNTS = {2: "두 ", 3: "세 ", 4: "네 "}
END_MESSAGES = {
    "person": "{}님을 찾을 수 없어서 검색할 수 없어요. 이름을 확인해 주세요.",
    "client": "고객사 목록에서 {}에 맞는 회사를 찾지 못해 검색할 수 없어요.",
    "name": "목록에서 {}에 맞는 것을 찾지 못해 검색할 수 없어요.",
    "term": "{}에 맞는 항목이 목록에 없어서 검색할 수 없어요. 다른 표현으로 다시 질문해 주세요.",
}


@cache
def labels():
    """코드 → 보기 이름. 사람은 이름 · 현재 팀 · 직무로 동명이인을 구분한다."""
    found = {}
    for p in people():
        team = next((r["team_name"] for r in p["career_history"] if r["end_date"] == "현재"), None)
        jobs = ", ".join(j["skillset"] for j in p["job_profile"])
        found[p["person_id"]] = " · ".join(filter(None, [p["person_name"], team, jobs]))
    found |= {c["id"]: c["display_name"] for c in read("n_master/client.json")}
    found |= {e["id"]: e["name"] for path in ("program", "project_master") for e in read(f"n_master/{path}.json")}
    return found


def options(text, codes):
    """그룹 이름이면 계열 전체를 맨 위에, 이름이 똑같은 회사는 "만"을 붙여 그다음에 둔다."""
    if "prefix" not in codes.values():
        return [{"label": labels()[c], "codes": [c]} for c in sorted(codes)]
    exact = sorted(c for c, method in codes.items() if method != "prefix")
    rest = sorted(c for c, method in codes.items() if method == "prefix")
    return ([{"label": f"{text} 계열 전체 ({len(codes)}곳)", "codes": sorted(codes)}]
            + [{"label": f"{labels()[c]}만", "codes": [c]} for c in exact]
            + [{"label": labels()[c], "codes": [c]} for c in rest])


def ambiguous(names):
    """후보가 여럿이고 아직 고르지 않은 이름."""
    return {tag: name for tag, name in names.items() if "chosen" not in name and len(name["codes"]) > 1}


def include_all(names):
    """되묻지 않을 때는 후보를 모두 넣는다. (names, 안내 문장)."""
    names, notes = dict(names), []
    for tag, name in ambiguous(names).items():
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


def name_questions(names):
    """후보가 여럿이고 아직 고르지 않은 이름마다 묻는 말. {자리표시: 질문}, 보기의 codes가 비면 "없음"이다.
    이름 바로 뒤에는 조사를 붙이지 않는다 (받침에 따라 달라져서)."""
    asked = {}
    for tag, name in ambiguous(names).items():
        n, kind, text = len(name["codes"]), kind_of(tag), name["text"]
        if kind == "person":
            prompt = f"'{text}'님이 {COUNTS.get(n, n)}명 있어요. 누구인가요?"
            none = "둘 다 아니에요" if n == 2 else "모두 아니에요"
        elif kind == "client":
            prompt, none = f"'{text}'에 맞는 회사를 골라 주세요.", "목록에 없는 회사예요"
        else:
            prompt, none = f"'{text}'에 맞는 것을 골라 주세요.", "목록에 없어요"
        asked[tag] = {"id": f"q{len(asked) + 1}", "text": prompt, "multi": kind == "client",
                      "options": [*options(text, name["codes"]), {"label": none, "codes": []}]}
    return asked


def end_message(failed):
    """[(종류, 표현)] → 끝낼 때의 안내. 같은 문구를 쓰는 표현은 한 문장에 모은다."""
    grouped = {}
    for kind, text in failed:
        key = kind if kind in ("person", "client") else "name" if kind in TAGS else "term"
        grouped.setdefault(key, {})[text] = None
    return "\n".join(END_MESSAGES[key].format(", ".join(f"'{t}'" for t in texts)) for key, texts in grouped.items())


def apply_answers(names, asked, answers):
    """고른 보기의 코드를 chosen에 담는다. (names, None), "없음"을 고르면 (None, 안내 문구)."""
    names = dict(names)
    for tag, question in asked.items():
        picked = answers.get(question["id"], [])
        valid = picked and (question["multi"] or len(picked) == 1)
        if not valid or not all(0 <= i < len(question["options"]) for i in picked):
            raise ValueError(f"{question['id']}의 답이 잘못됐다: {picked}")
        selected = [question["options"][i] for i in picked]
        if any(not o["codes"] for o in selected):
            return None, end_message([(kind_of(tag), names[tag]["text"])])
        names[tag] = {**names[tag], "chosen": sorted({c for o in selected for c in o["codes"]})}
    return names, None
