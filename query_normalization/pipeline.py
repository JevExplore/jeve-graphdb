import copy
import os
import re
import uuid

from dotenv import load_dotenv

from cypher_conversion.build import check_query
from query_normalization import jev
from query_normalization.ask import (apply_answers, end_message, given_name_notes, include_all, name_questions,
                                     term_answers, term_questions)
from query_normalization.decompose import decompose, to_json, user_message
from query_normalization.masking import (FIELDS, ROOT, TAGS, kind_of, leaked_names, mask, masked_texts, remask,
                                         strings, unmask, value_object)
from query_normalization.matching import match

GUARD_MESSAGE = "질문을 처리하지 못했어요. 다시 시도해 주세요."
PERSON_TAG = re.compile(rf"\[{TAGS['person']}\d+\]")
ATTEMPTS = 2
SESSIONS = {}


class Stop(Exception):
    """안내 문구와 함께 끝낸다."""


def asking():
    """.env의 ASK_USER=1이면 User1에게 되묻고, 아니면 후보를 모두 넣는다."""
    load_dotenv(ROOT / ".env")
    return os.getenv("ASK_USER") == "1"


def ask(question, previous_id=None):
    """새 질문. 재질의면 이전 ready의 session을 previous_id로 넘긴다. 결과는 ask, end, ready 중 하나다."""
    prior = SESSIONS.get(previous_id, {})
    if previous_id and not prior:
        raise ValueError(f"{previous_id}는 없거나 만료된 검색이다")
    if prior and "decomposed" not in prior:
        raise ValueError(f"{previous_id}는 아직 결과가 나오지 않은 검색이다")
    masked, names = mask(question, prior.get("names"))
    sid = str(uuid.uuid4())
    SESSIONS[sid] = {"masked": masked, "names": names, "previous_id": previous_id, "asked": None,
                     "terms": copy.deepcopy(prior.get("terms", {}))}
    try:
        return proceed(sid)
    except Exception:
        SESSIONS.pop(sid, None)
        raise


def reply(sid, answers):
    """되묻기 답 ({"q1": [0]})을 반영하고 이어서 처리한다. 분해나 Jev가 실패하면 같은 답으로 다시 부를 수 있다.
    표현 되묻기(B)의 답은 분해와 Jev를 다시 부르지 않고 맡겨 둔 결과에 채운다."""
    session = SESSIONS[sid]
    if asked := session.get("asked_terms"):
        chosen, message = term_answers(asked, answers)
        if message:
            return end(sid, message)
        waiting = session.pop("waiting")
        fill(values(waiting["result"]), chosen)
        for kind, texts in chosen.items():
            session["terms"].setdefault(kind, {}).update(texts)
        return ready(sid, **waiting)
    if not session["asked"]:
        raise ValueError(f"{sid}에는 답할 질문이 없다")
    names, message = apply_answers(session["names"], session["asked"], answers)
    if message:
        return end(sid, message)
    session["names"] = names
    return proceed(sid)


def proceed(sid):
    session, asking_user = SESSIONS[sid], asking()
    if unknown := next((name["text"] for name in session["names"].values() if not name["codes"]), None):
        return end(sid, end_message("person", unknown))
    notes = given_name_notes(session["names"], session["masked"])
    if not asking_user:
        session["names"], included = include_all(session["names"])
        notes = included + notes
    elif asked := name_questions(session["names"]):
        session["asked"] = asked
        return {"status": "ask", "session": sid, "questions": list(asked.values())}

    prior = SESSIONS.get(session["previous_id"], {})
    previous = (prior["masked"], prior["decomposed"]) if prior else None
    try:
        if leaked_names(user_message(session["masked"], previous)):
            raise Stop(GUARD_MESSAGE)
        # 사람 자리표시가 다른 말과 붙었거나, Cypher 변환이 받지 못하는 모양(블록에 맞지 않는 칸,
        # 날짜가 아닌 기간)이면 분해를 한 번 더 한다. 모양은 Jev 후보를 모두 넣은 채로 검사하고, 고르게 하는 건 그다음이다
        for _ in range(ATTEMPTS):
            decomposed, result, found, choices = interpret(session, previous, asking_user)
            if result and (result["fallback"] or valid(result)):
                break
        else:
            raise Stop(GUARD_MESSAGE)
    except Stop as stop:
        return end(sid, str(stop))

    waiting = {"decomposed": decomposed, "result": result, "notes": notes + found,
               "previous_masked": prior.get("masked") if result["mode"] == "continue" else None}
    if choices:
        session.update(asked=None, asked_terms=term_questions(choices), waiting=waiting)
        return {"status": "ask", "session": sid,
                "questions": [q for texts in session["asked_terms"].values() for q in texts.values()]}
    return ready(sid, **waiting)


def ready(sid, decomposed, result, notes, previous_masked):
    session = SESSIONS[sid]
    session.update(decomposed=decomposed, asked=None, asked_terms=None)
    used = session["masked"] + (previous_masked or "") + to_json(decomposed)
    return {"status": "ready", "session": sid, "notes": notes, "result": {
        "query_id": sid,
        "mode": result["mode"],
        "previous_query_id": session["previous_id"] if previous_masked else None,
        "masked_question": session["masked"],
        "previous_masked_question": previous_masked,
        "placeholders": {tag: {"type": kind_of(tag).capitalize(), "codes": value_object(name)["codes"]}
                         for tag, name in session["names"].items() if tag in used},
        "blocks": remask(result["blocks"], masked_texts(decomposed, session["names"])),
        "answer_shape": result["answer_shape"],
        "fallback": result["fallback"],
    }}


def interpret(session, previous, asking_user):
    """분해하고 코드를 찾는다. (분해 결과, 코드를 찾은 결과, 후보로 넣은 안내, 물을 표현 {종류: {표현: 후보}}).
    앞선 검색에서 고른 표현은 그 답을 다시 쓴다.
    사람 자리표시가 다른 말과 붙어 있으면("[사람1] PM") 짐작해서 나누지 않고 결과 없이 돌려 다시 분해하게 한다."""
    got, _ = decompose(session["masked"], previous)
    check_shared(got)
    if (fallback := got["fallback"]) and fallback["reason"] == "NO_DATA":
        missing = ", ".join(fallback.get("missing") or ["그"])
        raise Stop(f"{missing} 정보는 데이터에 없어요. 프로젝트 이력, 고객사, 역할, 기술, 입사일로 찾을 수 있어요.")

    decomposed, notes = copy.deepcopy(got), []
    result, choices = match(unmask(got, session["names"])), {}
    if glued_person(result["blocks"]):
        return decomposed, None, notes, choices
    fill(unresolved(result), session["terms"])
    if pending := [(kind, value) for kind, value in unresolved(result) if value["status"] == "pending"]:
        masked = masked_texts(decomposed, session["names"])
        state, questions = jev.request(session["masked"], [(kind, masked.get(v["text"], v["text"])) for kind, v in pending])
        if leaked_names(to_json([state, [q["instructions"] for q in questions.values()]])):
            raise Stop(GUARD_MESSAGE)
        answers = jev.ask(state, questions)
        for qid, (kind, value) in zip(questions, pending):
            answer = answers.get(qid, {})
            if code := jev.decided(kind, answer):
                value.update(codes=[code], status="confirmed", method="jev")
            elif found := jev.candidates(kind, answer):
                value.update(codes=sorted(c for c, _ in found), status="confirmed", method="jev_candidates")
                if asking_user:
                    choices.setdefault(kind, {})[value["text"]] = found
                    continue
                labels = ", ".join(n for _, n in found)
                notes.append(f"'{value['text']}'에 맞는 항목이 확실하지 않아 가장 가까운 항목으로 찾았어요: {labels}"
                             if len(found) == 1 else
                             f"'{value['text']}'에 맞는 항목을 하나로 정하지 못해 후보를 모두 조건에 넣었어요: {labels}")
    # Jev 후보도 없는 값은 묻지 않고 안내하고 끝낸다
    if hit := next(unresolved(result), None):
        kind, value = hit
        raise Stop(end_message(kind, value["text"]))
    return decomposed, result, notes, choices


def glued_person(blocks):
    """사람 자리표시가 다른 말과 붙어 남은 값이 있는지 ("[사람1] PM")."""
    return any(PERSON_TAG.search(s) and not PERSON_TAG.fullmatch(s) for s in strings(blocks))


def valid(result):
    try:
        check_query(result)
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


def values(result):
    """블록 안의 (종류, 값 객체)."""
    for block in result["blocks"]:
        for kind in FIELDS:
            if value := block.get(kind):
                yield from ((kind, v) for v in value.get("values", [value]))


def unresolved(result):
    """확정되지 않은 (종류, 값 객체)."""
    return ((kind, v) for kind, v in values(result) if v["status"] != "confirmed")


def fill(found, terms):
    """User1이 고른 표현 코드({종류: {표현: 코드}})를 값에 넣는다."""
    for kind, value in found:
        if codes := terms.get(kind, {}).get(value["text"]):
            value.update(codes=codes, status="confirmed", method="user")


def end(sid, message):
    SESSIONS.pop(sid)
    return {"status": "end", "message": message}
