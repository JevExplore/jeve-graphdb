import copy
import re
import uuid
from collections import defaultdict

from cypher_conversion.build import COMMON_FIELDS, MEASURED_SHAPES, build_cypher, check_block, check_query, or_groups, unconditional
from query_normalization import conditions, jev, projects, recorded, screen, simple, timing
from query_normalization.data import master
from query_normalization.decompose import decompose, to_json
from query_normalization.matching import (
    MASTER_FIELDS,
    Unsupported,
    find_name,
    has_person,
    lookup_key,
    match,
    match_names,
    mentioned,
    parts,
    spans,
    value_objects,
)
from query_normalization.notes import end_message, found_notes

GUARD_MESSAGE = "질문을 처리하지 못했어요. 다시 시도해 주세요."
NO_CONDITION_MESSAGE = "어떤 사람을 찾는지 조건이 없어서 검색할 수 없어요. 고객사, 프로젝트, 역할, 기술 같은 조건을 넣어 질문해 주세요."
REFUSALS = {
    "blocked": "처리할 수 없는 요청이에요. 찾고 싶은 사람의 조건을 적어 주세요.",
    "off_topic": "인재 검색으로 답할 수 있는 질문이 아니에요. 프로젝트 이력, 고객사, 역할, 기술, 입사일로 사람을 찾을 수 있어요.",
}
MISSING_MESSAGE = "질문에 나온 {} 조건을 반영하지 못했어요. 다른 표현으로 다시 질문해 주세요."
DROPPED = re.compile("말고|대신|빼고|빼줘|제외|없이|아니라")
ATTEMPTS = 2
SESSIONS = {}


class Stop(Exception):
    """안내 문구와 함께 끝낸다. reason은 화면이 안내를 고르는 사유다 (agent/response.py End). 블록으로 못 나타내는 질문이 기본이다."""

    def __init__(self, message, reason="too_complex"):
        super().__init__(message)
        self.reason = reason


class Missing(Exception):
    """질문에 나온 이름이 분해 결과에 없다. 빠진 표현을 담는다."""

    def __init__(self, texts):
        super().__init__(texts)
        self.texts = texts


def ask(question, previous_id=None, sessions=SESSIONS, today=None):
    """새 질문. 재질의면 이전 ready의 session을 previous_id로 넘긴다. 결과는 end, ready 중 하나다.
    못 찾은 값이 하나라도 있으면 검색하지 않고, 모든 단계에서 못 찾은 값을 모아 not_found와 안내를 담은 end로 끝낸다.
    sessions는 세션 저장소다. 검색 에이전트는 요청마다 Redis에서 꺼낸 세션만 담아 넘긴다. ready일 때만 세션을 남긴다.
    세션에는 Jev로 정한 값(decided)도 남겨, 이어지는 질문에서 같은 값은 다시 판정하지 않는다."""
    prior = sessions.get(previous_id, {})
    if previous_id and not prior:
        raise ValueError(f"{previous_id}는 없거나 만료된 검색이다")
    previous = (prior["question"], prior["decomposed"]) if prior else None
    if refused := screen.refusal(question, following=bool(prior)):
        return {"status": "end", "message": REFUSALS[refused], "reason": refused}
    try:
        # 사람 이름이 다른 칸에 붙어 왔거나, Cypher 변환이 받지 못하는 모양(블록에 맞지 않는 칸,
        # 날짜가 아닌 기간)이거나, 질문에 나온 이름이 빠졌으면(빠진 이름을 알려 주며) 분해를 한 번 더 한다
        lost = []
        # 짧고 흔한 질문은 규칙으로 먼저 나눈다 (#219). 그걸로 안 되면 LLM으로 처음부터 다시 한다
        ready_made = simple.decompose(question) if simple.enabled() and not prior else None
        for given in ([ready_made] if ready_made else []) + [None] * ATTEMPTS:
            try:
                # 조건을 뺀 세션의 질문은 "Kafka 조건 빼기"라, 거기 나온 이름은 앞에 있던 조건이 아니다.
                # 그 이름을 다시 빼는 말("Kafka 말고 Java")이면 이번에도 일부러 뺀 것이다
                seen = "" if prior.get("removed") and not DROPPED.search(question) else prior.get("question", "")
                decomposed, result, decided = interpret(question, previous, prior.get("decided", []), lost, today, seen, given)
            except Missing as missing:
                lost, result = [] if given else missing.texts, None
                continue
            lost = []
            if result and (not_found(result) or valid(result)):
                break
        else:
            names = ", ".join(f"'{text}'" for text in lost)
            raise Stop(MISSING_MESSAGE.format(names) if lost else GUARD_MESSAGE)
    except recorded.NeedsKey as stop:
        return {"status": "end", "message": str(stop), "reason": None}  # 키 없이 도는 모드의 안내라 질문 탓이 아니다
    except Stop as stop:
        return {"status": "end", "message": str(stop), "reason": stop.reason}
    if failed := not_found(result):
        shown = dict.fromkeys((f["field"], f["text"]) for f in failed)
        return {"status": "end", "message": end_message(failed), "reason": "not_found", "not_found": [
            {"field": field, "text": text, "spans": spans(question, text)} for field, text in shown]}

    sid = str(uuid.uuid4())
    continued = bool(prior) and result["mode"] == "continue"
    notes = [*result["notes"], *found_notes([*result["blocks"], *result["names"]])]
    before = (previous_id, prior["question"]) if continued else ()
    ready = ready_result(sid, question, result, *before)
    sessions[sid] = {"question": question, "decomposed": decomposed, "previous_id": previous_id, "decided": decided, "result": ready}
    return {"status": "ready", "session": sid, "notes": notes, "result": ready}


def interpret(question, previous, decided, lost, today, seen="", given=None):
    """분해하고 코드를 찾는다. (분해 결과, 코드를 찾은 결과, Jev로 정한 값). 끝까지 못 찾은 값은 not_found로 남긴다.
    기술·역할·도메인에 사람 이름이 붙어 오면("이서연 PM") 사람 조건이 빠지므로 결과 없이 돌려 다시 분해하게 한다.
    decided는 이전 세션에서 Jev로 정한 값이다. 이어지는 질문에서 같은 칸·표현·conditions면 Jev를 부르지 않고 그대로 쓴다.
    이어지는 질문에 그 표현이 다시 나오면 다시 판정한다. "그중 CDC는 변경 데이터 캡처로"처럼 뜻을 고쳐 묻는 경우다.
    fallback 질문의 names(질문에 나온 이름)도 블록 값처럼 코드를 찾는다. lost는 앞 분해에서 빠진 이름이다.
    seen은 앞 질문 문장이다. 거기 있던 이름은 이번 분해에 없어도 빠진 것으로 보지 않는다.
    given은 규칙으로 나눈 결과다 (#219). 있으면 LLM을 부르지 않는다."""
    if (got := copy.deepcopy(given)) is None:
        with timing.measure("decompose"):
            got, _ = decompose(question, previous, missing=lost, today=today)
    if got["mode"] != "continue":
        decided = []
    check_shared(got)
    check_or_measure(got)
    if (fallback := got["fallback"]) and fallback["reason"] == "NO_DATA":
        missing = ", ".join(fallback.get("missing") or ["그"])
        raise Stop(f"{missing} 정보는 데이터에 없어요. 프로젝트 이력, 고객사, 역할, 기술, 입사일로 찾을 수 있어요.", "no_data")

    join_names(question, got, previous if got["mode"] == "continue" else None)
    decomposed = copy.deepcopy(got)
    try:
        result = match(got)
    except Unsupported as error:
        raise Stop(str(error)) from None
    if any(kind in MASTER_FIELDS and has_person(value["text"]) for kind, value in value_objects(result["blocks"])):
        return decomposed, None, []
    result["names"] = match_names(got["names"]) if result["fallback"] else []
    values = [value for _, value in value_objects([*result["blocks"], *result["names"]])]
    earlier = (seen, earlier_values(previous[1], decided)) if previous and got["mode"] == "continue" else ()
    if lost := missing_names(question, values, *earlier):
        raise Missing(lost)
    # "또는" 묶음의 한쪽만 비었으면 조건은 말한 질문이라 valid()에서 걸러 다시 분해한다
    if unconditional(result) and not or_groups(result["blocks"]):
        raise Stop(NO_CONDITION_MESSAGE, "no_condition")
    return decomposed, result, settle(question, result, decided)


def settle(question, result, decided, reuse=False):
    """남은 값(pending)과 사업·프로젝트를 Jev로 정하고, 세션에 남길 판정을 돌려준다.
    reuse면 조건만 뺀 것이라(#212) 앞에서 정한 값을 그대로 쓰고 Jev를 부르지 않는다. 다시 물어야 하는 값이 있으면 ValueError."""
    known = {decision_key(d["field"], d["value"], d.get("clients", ())): d for d in decided}
    if reuse:  # 고객사 조건을 빼도 그 고객사를 보고 정한 사업은 그대로다. 고객사마다 다르게 정한 표현이면 어느 쪽인지 몰라 쓰지 않는다
        same = defaultdict(list)
        for d in decided:
            if d["field"] in ("program", "project"):
                same[decision_key(d["field"], d["value"])].append(d)
        known = {**{key: found[0] for key, found in same.items() if len(found) == 1}, **known}
    used = {}
    pending = []
    for kind, value in value_objects([*result["blocks"], *result["names"]]):
        if value["status"] != "pending":
            continue
        key = decision_key(kind, value)
        if (hit := known.get(key)) and (reuse or not spans(question, value["text"])):
            value.update(codes=hit["value"]["codes"], status="confirmed", method="jev")
            remember(used, key, hit)
        else:
            pending.append((kind, value))
    if pending and reuse:
        raise ValueError("앞에서 정한 값이 없다")
    if pending:
        asked = list(dict.fromkeys((kind, value["text"]) for kind, value in pending))
        state, questions = jev.request(question, asked)
        answers = jev.ask(state, questions)
        codes = {item: judged(*item, answers.get(qid, {})) for qid, item in zip(questions, asked)}
        for kind, value in pending:
            if code := codes[kind, value["text"]]:
                value.update(codes=[code], status="confirmed", method="jev")
                remember(used, decision_key(kind, value), {"field": kind, "to": kind, "value": copy.deepcopy(value)})
            else:
                value["status"] = "not_found"
    resolve_projects(question, result, known, used, reuse)
    result["notes"] = [note for block in parts(result["blocks"]) if (note := projects.fit_client(block))]
    return [entry for entry in used.values() if entry]


def removable(prior):
    """세션의 조건을 하나씩 빼거나 넓힌 검색 [{"key", "label", "broader", "step", "decomposed", "result", "decided"}]. LLM과 Jev를 부르지 않는다.
    빼고 나면 검색할 수 없는 것(조건이 안 남음, 순위를 잴 이력이 없음, 다시 판정해야 함)은 목록에 넣지 않는다."""
    decomposed = prior["decomposed"]
    if decomposed.get("fallback"):
        return []
    out = []
    for change in conditions.removals(decomposed["blocks"], domain_name):
        changed = {**decomposed, "blocks": change.pop("blocks")}
        if not changed["blocks"]:  # 세기, 순위는 조건이 없어도 답이 나오지만 전원이라 도움이 안 된다
            continue
        try:
            result = match(copy.deepcopy(changed))
            decided = settle("", result, prior.get("decided", []), reuse=True)
            build_cypher(result)
        except ValueError:
            continue
        if not not_found(result):
            out.append({**change, "decomposed": changed, "result": {**result, "names": []}, "decided": decided})
    return out


def domain_name(client):
    """고객사 표현의 도메인 이름. 고객사가 하나로 정해지지 않거나 도메인이 없으면 None."""
    if len(codes := find_name("client", client)) != 1:
        return None
    domain = next(c.get("domain_id") for c in master("client") if c["id"] in codes)
    return next((d["name"] for d in master("domain") if d["id"] == domain), None)


def refine(session_id, key, sessions):
    """세션의 조건 하나를 빼거나 넓혀서 이어지는 검색으로 만든다 (#212). ask()의 ready와 같은 모양. 뺄 수 없는 key면 None.
    질문 자리에는 바꾼 내용("Kafka 조건 빼기")을 남긴다. 이어지는 질문은 뺀 뒤의 조건에서 이어진다."""
    if not (change := next((c for c in removable(sessions[session_id]) if c["key"] == key), None)):
        return None
    label, broader, result = change["label"], change["broader"], change["result"]
    return changed(session_id, f"{label} 대신 {broader} 전체로 보기" if broader else f"{label} 조건 빼기", result,
                   {"decomposed": change["decomposed"], "decided": change["decided"], "removed": True}, sessions, **chosen_sort(sessions[session_id]))


def add(session_id, label, block, sessions):
    """세션에 조건 블록 하나를 더한다 (#222). 앞 조건은 정해 둔 코드를 그대로 써서 다시 판정하지 않는다. block은 분해 결과 모양이다."""
    prior = sessions[session_id]
    decomposed, result = prior["decomposed"], prior["result"]
    block, added = copy.deepcopy(block), match({"blocks": [copy.deepcopy(block)]})["blocks"]
    return changed(session_id, f"{label}만 보기", {**result, "blocks": [*result["blocks"], *added], "notes": [], "names": []},
                   {"decomposed": {**decomposed, "blocks": [*decomposed["blocks"], block]}, "decided": prior["decided"]}, sessions, **chosen_sort(prior))


def chosen_sort(prior):
    """버튼으로 고른 정렬 기준. 버튼으로 조건을 바꿀 때는 이어 가고, 새로 물으면 기본 순서로 돌아간다."""
    return {"sort": key} if (key := prior["result"].get("sort")) else {}


def sort(session_id, key, question, sessions):
    """세션의 결과를 다른 순서로 본다 (#222). 조건은 그대로라 이어지는 질문은 앞 질문에서 이어진다. key는 agent/facets.py orders의 것이다."""
    prior = sessions[session_id]
    kept = {k: prior[k] for k in ("question", "decomposed", "decided", "removed") if k in prior}
    return changed(session_id, question, {**prior["result"], "notes": [], "names": []}, kept, sessions, sort=key)


def changed(session_id, question, result, session, sessions, **more):
    """버튼으로 바꾼 검색의 ready. question은 질문 기록에 남길 말이다."""
    sid = str(uuid.uuid4())
    ready = {**ready_result(sid, question, result, session_id, sessions[session_id]["question"]), **more}
    sessions[sid] = {"question": question, **session, "previous_id": session_id, "result": ready}
    return {"status": "ready", "session": sid, "notes": [*result["notes"], *found_notes(result["blocks"])], "result": ready}


def ready_result(sid, question, result, previous_id=None, previous_question=None):
    return {
        "query_id": sid,
        "mode": result["mode"] if previous_id is None else "continue",
        "previous_query_id": previous_id,
        "question": question,
        "previous_question": previous_question,
        "names": ready_names(question, result["names"]),
        "blocks": result["blocks"],
        "answer_shape": result["answer_shape"],
        "fallback": result["fallback"],
    }


def join_names(question, got, previous):
    """고객사, 역할, 연도로 나뉜 사업·프로젝트 이름을 질문에 적힌 전체 이름으로 되돌린다 (#138).
    이름 밖에도 나온 말과 앞 검색에서 이어 온 조건은 그대로 둔다."""
    said = [text for text, _ in mentioned(question) if find_name("project", text) or find_name("program", text)]
    names = {lookup_key(text): text for text in said}.values()
    rest, earlier = question, to_json(previous[1]) if previous else ""
    for text in sorted(said, key=len, reverse=True):
        rest = rest.replace(text, "\n")

    def within(name, text):
        return spans(name, text) and not spans(rest, text) and to_json(text) not in earlier

    named = [n for n in got["names"] if n["field"] == "project"]
    for project in [*(b["project"] for b in parts(got["blocks"]) if "project" in b), *named]:
        full = [name for name in names if within(name, project["text"])]
        if len(full) == 1:
            project["text"] = full[0]
    got["names"] = [n for n in got["names"]
                    if n["field"] != "client" or not any(within(project["text"], n["text"]) for project in named)]
    for block in parts(got["blocks"]):
        if (name := block.get("project", {}).get("text")) not in names:
            continue
        for kind in {"client", *MASTER_FIELDS} & block.keys():
            block[kind]["texts"] = [text for text in block[kind]["texts"] if not within(name, text)]
            if not block[kind]["texts"]:
                del block[kind]
        # 이름 속 연도("2018년 IDC 인프라 운영")는 그해 전체 기간으로 나온다
        period = block.get("period", {})
        year = period.get("from", "")[:4]
        if (period == {"kind": "range", "from": f"{year}-01-01", "to": f"{year}-12-31"}
                and within(name, f"{year[2:]}년") and to_json(period) not in earlier):
            del block["period"]


def judged(kind, text, answer):
    """Jev가 정한 코드. 고른 고객사 이름이 표현 안에 그대로 있으면("KT DS"의 KT) 자회사라 버린다."""
    code = jev.decided(kind, answer)
    return None if kind == "client" and any(code in found for _, found in mentioned(text)) else code


def resolve_projects(question, result, known, used, reuse=False):
    """블록과 names의 사업·프로젝트를 정한다. 블록은 고객사를 보고 정하므로, 같은 표현·범위의 블록이 하나뿐인 이름은
    그 블록이 정한 값을 그대로 쓴다. 따로 정하면 블록은 사업 전체, names는 프로젝트 하나처럼 범위가 갈릴 수 있다.
    질문에 그 표현이 두 번 이상 나오면 고객사가 다른 프로젝트일 수 있어("한빛 통합시스템", "새빛 통합시스템") 따로 정한다."""
    settled = defaultdict(list)
    for named, block in [*((False, b) for b in parts(result["blocks"])), *((True, n) for n in result["names"])]:
        field, value = projects.target(block)
        if not field:
            continue
        if block.get("type") == "program_all_stages":  # 비교 블록 양쪽에는 type이 없다
            # 사업 전 단계는 사업 코드로만 정한다. 앞 판정 재사용(known, settled)은 프로젝트로 좁힌 값일 수 있어서 쓰지 않는다
            if reuse and not projects.fixed(block):
                raise ValueError("사업 전 단계는 다시 판정해야 한다")
            projects.resolve(question, block)
            to, after = projects.target(block)
            if value["status"] != "confirmed" and after["status"] == "confirmed":
                # 새로 정한 사업은 같은 표현의 Text2Cypher names에도 넘긴다. names는 사업 전 단계가 아니라 보기가 달라
                # 사업이 빠지면 못 찾음으로 끝날 수 있다. 못 정한 names는 project 칸에 있어서 그 키로 둔다
                settled[("project", value["text"], value.get("conditions"))].append((to, after))
            continue
        same = (field, value["text"], value.get("conditions"))
        if named and len(settled[same]) == 1 and len(spans(question, value["text"])) == 1:
            to, after = settled[same][0]
            del block[field]
            block[to] = copy.deepcopy(after)
            continue
        clients = projects.block_clients(block)
        key = decision_key(field, value, clients)
        if (hit := known.get(key)) and (reuse or not spans(question, value["text"])):
            del block[field]
            block[hit["to"]] = {**hit["value"], "text": value["text"]}
            remember(used, key, hit)
        else:
            if reuse and not projects.fixed(block):
                raise ValueError("앞에서 정한 사업·프로젝트가 없다")
            projects.resolve(question, block)
            to, after = projects.target(block)
            if after is not value and after["status"] == "confirmed":
                remember(used, key, {"field": field, "to": to, "value": copy.deepcopy(after), "clients": clients})
        if not named:
            settled[same].append(projects.target(block))


def remember(used, key, entry):
    """판정을 세션에 남길 값으로 모은다. 한 질문에서 같은 키에 다른 코드가 나오면 그 키는 남기지 않는다.
    남기면 이어지는 질문에서 두 값이 한 코드로 합쳐져 앞 검색과 조건이 달라진다. 다음 질문에서 다시 판정한다."""
    if key not in used:
        used[key] = entry
    elif used[key] and (used[key]["to"], used[key]["value"]["codes"]) != (entry["to"], entry["value"]["codes"]):
        used[key] = None


def earlier_values(decomposed, decided):
    """앞 검색의 조건 값. 그 전 질문부터 이어 온 것과 Jev로 정한 것도 있다 ("SKT" → "그중 PM만" → "SKT 말고 KT로").
    이 값은 missing_names에서 앞에 나온 이름을 빼는 데만 써서 블록마다 따로 정규화한다. 블록끼리의 "또는" 묶음(#142)은 보지 않아,
    앞 검색 뒤에 그래프가 바뀌어 묶음 블록을 나눠야 해도 이름은 남는다. 그래도 블록으로 못 나타내는 블록만 뺀다."""
    blocks = []
    for block in decomposed["blocks"]:
        try:
            blocks += match({"blocks": [copy.deepcopy(block)]})["blocks"]
        except Unsupported:
            continue
    before = blocks + (match_names(decomposed["names"]) if decomposed["fallback"] else [])
    return [*(value for _, value in value_objects(before)), *(d["value"] for d in decided)]


def missing_names(question, values, previous_question="", earlier=()):
    """질문에 나온 이름(master, 사전) 중 값 객체 어디에도 없는 표현. 코드가 겹치거나 값 표현 안에 그 이름이 있으면 있는 걸로 본다
    ("KEPLA 4차" 안의 KEPLA). 값 표현 안의 이름도 긴 이름만 보므로 "SKT"가 있다고 KT가 있는 걸로 보지 않는다.
    값 표현 하나에 이름이 둘 이상이면("Java와 Python") 표현으로는 보지 않고 코드로만 본다.
    이어지는 질문에서 앞 질문이나 앞 조건(earlier)에 있던 이름은 안 본다. "SKT 말고 KT로"의 SKT는 일부러 뺀 것이다.
    코드가 하나인 이름은 앞의 다른 표기도 같은 이름으로 본다 ("SKT" 다음 "SK텔레콤 말고", "유플" 다음 "LG유플러스 말고")."""
    codes = {code for value in values for code in value["codes"]}
    present = {lookup_key(text) for value in values if len(inside := mentioned(value["text"])) == 1 for text, _ in inside}
    hits = [hit for text in [previous_question, *(value["text"] for value in earlier)] for hit in mentioned(text)]
    before = {lookup_key(text) for text, _ in hits}
    before_codes = {code for found in [*(found for _, found in hits), *(value["codes"] for value in earlier)]
                    if len(found) == 1 for code in found}
    return list(dict.fromkeys(text for text, found in mentioned(question)
                              if not found & codes and lookup_key(text) not in present | before
                              and not (len(found) == 1 and found <= before_codes)))


def ready_names(question, named):
    """names 참여 블록 → [{"field", "text", "codes", ...}]. 질문에 나온 순서대로 둔다 (Text2Cypher의 $person1, $person2 순서)."""
    names = [{"field": kind, **value} for kind, value in value_objects(named)]
    return sorted(names, key=lambda n: next((s["start"] for s in spans(question, n["text"])), len(question)))


def decision_key(field, value, clients=()):
    """Jev로 정한 값을 다시 쓸지 보는 키. 정한 값도 원래 표현과 conditions를 그대로 갖고 있다.
    표현은 Jev에 넘긴 그대로 비교한다. 띄어쓰기만 다른 두 표현("AB C", "A BC")이 한 판정으로 합쳐지지 않게 한다.
    사업·프로젝트는 블록의 고객사 코드도 본다. 임베딩과 J1이 고객사를 보고 후보를 고르기 때문이다."""
    return field, value["text"], value.get("conditions"), tuple(sorted(clients))


def not_found(result):
    """못 찾은 값 [{"field", "text"}]. 같은 값은 한 번만.
    사업은 찾았지만 맞는 소속 프로젝트가 없으면 안내에 쓰려고 "program"(사업 코드)과 "scope"(좁힌 말)를 더한다.
    같은 사업을 다른 범위로 못 찾았으면("2030년 KEPLA", "2031년 KEPLA") 범위마다 남긴다."""
    found = {}
    for kind, value in value_objects([*result["blocks"], *result["names"]]):
        if value["status"] == "not_found":
            item = {"field": kind, "text": value["text"]}
            if kind == "program" and value["codes"]:
                item |= {"program": value["codes"][0], "scope": value.get("conditions", value["text"])}
            found.setdefault((kind, value["text"], item.get("scope")), item)
    return list(found.values())


def valid(result):
    """Cypher 변환이 받는 모양인지. fallback이면 Text2Cypher로 가서 블록 검사를 안 하지만, 비교 블록(#129)은
    left, right가 빠지거나 비면 화면 표시(context)가 조회 뒤에 깨져서 본다."""
    if any(b.get("or_group") and all(k in COMMON_FIELDS or v == {"kind": "range"} for k, v in b.items())
           for b in result["blocks"]):
        return False  # 조건이 빈 블록을 "또는"으로 묶으면 모든 사람이 나온다
    try:
        if not result["fallback"]:
            check_query(result)
        for block in result["blocks"]:
            if block.get("type") == "compare":
                check_block(block)
    except ValueError:
        return False
    return True


def check_shared(got):
    """같이 한 프로젝트 수는 함께 일한 상대 블록을 맨 앞에 두고 잰다. 상대가 없으면 AGG로 넘긴다."""
    if got["answer_shape"].get("by") != "shared_project_count" or got["fallback"]:
        return
    blocks = got["blocks"]
    if partner := next((b for b in blocks if b["type"] == "worked_with" and not b.get("negate")), None):
        blocks.insert(0, blocks.pop(blocks.index(partner)))
    else:
        got["fallback"] = {"reason": "AGG"}


def check_or_measure(got):
    """"또는" 묶음(#142)이 있는 순위, 항목별 세기, 계산은 Cypher 변환이 받지 않아 AGG로 Text2Cypher에 넘긴다.
    여기서 넘기지 않으면 변환 검사 실패를 분해 실패로 보고 다시 분해하다가 검색 없이 끝난다."""
    if not got["fallback"] and got["answer_shape"]["type"] in MEASURED_SHAPES and or_groups(got["blocks"]):
        got["fallback"] = {"reason": "AGG"}
