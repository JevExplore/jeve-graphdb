from functools import cache

from query_normalization.masking import TAGS, kind_of, people, read

COUNTS = {2: "두 ", 3: "세 ", 4: "네 "}
TERM_OBJECTS = {"tech": "기술을", "role": "역할을", "domain": "분야를"}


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


def end_message(kind, text):
    if kind == "person":
        return f"'{text}'님을 찾을 수 없어서 검색할 수 없어요. 이름을 확인해 주세요."
    if kind == "client":
        return f"고객사 목록에서 '{text}'에 맞는 회사를 찾지 못해 검색할 수 없어요."
    if kind in TAGS:
        return f"목록에서 '{text}'에 맞는 것을 찾지 못해 검색할 수 없어요."
    return f"'{text}'에 맞는 항목이 목록에 없어서 검색할 수 없어요. 다른 표현으로 다시 질문해 주세요."


def term_questions(choices):
    """Jev가 하나로 정하지 못한 표현마다 묻는 말. choices는 {종류: {표현: [(코드, 이름)]}}, 결과는 {종류: {표현: 질문}}.
    후보는 Jev 확률 높은 순이고, 여러 개 고르면 "또는"이다."""
    asked, n = {}, 0
    for kind, texts in choices.items():
        for text, found in texts.items():
            n += 1
            asked.setdefault(kind, {})[text] = {
                "id": f"q{n}", "text": f"'{text}'에 맞는 {TERM_OBJECTS[kind]} 골라 주세요.", "multi": True,
                "options": [*({"label": name, "codes": [code]} for code, name in found), {"label": "목록에 없어요", "codes": []}]}
    return asked


def picked(asked, answers):
    """{키: 고른 보기}. 답이 빠졌거나, 범위 밖 번호거나, 하나만 고르는 질문에 여러 개면 ValueError."""
    selected = {}
    for key, question in asked.items():
        numbers = answers.get(question["id"], [])
        valid = numbers and (question["multi"] or len(numbers) == 1)
        if not valid or not all(0 <= i < len(question["options"]) for i in numbers):
            raise ValueError(f"{question['id']}의 답이 잘못됐다: {numbers}")
        selected[key] = [question["options"][i] for i in numbers]
    return selected


def chosen_codes(options):
    return sorted({c for o in options for c in o["codes"]})


def apply_answers(names, asked, answers):
    """고른 보기의 코드를 chosen에 담는다. (names, None), "없음"을 고르면 (None, 안내 문구)."""
    names = dict(names)
    for tag, options in picked(asked, answers).items():
        if any(not o["codes"] for o in options):
            return None, end_message(kind_of(tag), names[tag]["text"])
        names[tag] = {**names[tag], "chosen": chosen_codes(options)}
    return names, None


def term_answers(asked, answers):
    """고른 표현 코드 ({종류: {표현: 코드}}, None), "목록에 없어요"를 고르면 (None, 안내 문구)."""
    flat = {(kind, text): q for kind, texts in asked.items() for text, q in texts.items()}
    chosen = {}
    for (kind, text), options in picked(flat, answers).items():
        if any(not o["codes"] for o in options):
            return None, end_message(kind, text)
        chosen.setdefault(kind, {})[text] = chosen_codes(options)
    return chosen, None
