import copy
import uuid

from query_normalization import jev
from query_normalization.ask import apply_answers, end_message, name_questions
from query_normalization.decompose import decompose, to_json, user_message
from query_normalization.masking import FIELDS, kind_of, leaked_names, mask, unmask, value_object
from query_normalization.matching import match

GUARD_MESSAGE = "질문을 처리하지 못했어요. 다시 시도해 주세요."
SESSIONS = {}


def ask(question, previous_id=None):
    """새 질문. 재질의면 이전 ready의 session을 previous_id로 넘긴다. 결과는 ask, end, ready 중 하나다."""
    prior = SESSIONS.get(previous_id, {})
    if previous_id and not prior:
        raise ValueError(f"{previous_id}는 없거나 만료된 검색이다")
    if prior and "decomposed" not in prior:
        raise ValueError(f"{previous_id}는 아직 결과가 나오지 않은 검색이다")
    masked, names = mask(question, prior.get("names"))
    sid = str(uuid.uuid4())
    SESSIONS[sid] = {"masked": masked, "names": names, "previous_id": previous_id, "asked": None}
    try:
        return proceed(sid)
    except Exception:
        SESSIONS.pop(sid, None)
        raise


def reply(sid, answers):
    """되묻기 답 ({"q1": [0]})을 반영하고 이어서 처리한다. 분해나 Jev가 실패하면 같은 답으로 다시 부를 수 있다."""
    session = SESSIONS[sid]
    if not session["asked"]:
        raise ValueError(f"{sid}에는 답할 질문이 없다")
    names, message = apply_answers(session["names"], session["asked"], answers)
    if message:
        return end(sid, message)
    session["names"] = names
    return proceed(sid)


def proceed(sid):
    session = SESSIONS[sid]
    if asked := name_questions(session["names"]):
        session["asked"] = asked
        return {"status": "ask", "session": sid, "questions": list(asked.values())}

    prior = SESSIONS.get(session["previous_id"], {})
    previous = (prior["masked"], prior["decomposed"]) if prior else None
    if leaked_names(user_message(session["masked"], previous)):
        return end(sid, GUARD_MESSAGE)
    got, _ = decompose(session["masked"], previous)
    check_shared(got)
    if (fallback := got["fallback"]) and fallback["reason"] == "NO_DATA":
        missing = ", ".join(fallback.get("missing") or ["그"])
        return end(sid, f"{missing} 정보는 데이터에 없어요. 프로젝트 이력, 고객사, 역할, 기술, 입사일로 찾을 수 있어요.")

    decomposed = copy.deepcopy(got)
    result = match(unmask(got, session["names"]))
    if pending := [(kind, value) for kind, value in unresolved(result) if value["status"] == "pending"]:
        state, questions = jev.request(session["masked"], [(kind, value["text"]) for kind, value in pending])
        if leaked_names(to_json([state, [q["instructions"] for q in questions.values()]])):
            return end(sid, GUARD_MESSAGE)
        answers = jev.ask(state, questions)
        for qid, (kind, value) in zip(questions, pending):
            if code := jev.decided(kind, answers.get(qid, {})):
                value.update(codes=[code], status="confirmed", method="jev")
    # 되묻기 B가 붙기 전까지 확정 못 한 값은 안내하고 끝낸다
    if hit := next(unresolved(result), None):
        kind, value = hit
        return end(sid, end_message(kind, value["text"]))

    session.update(decomposed=decomposed, asked=None)
    prior = prior if result["mode"] == "continue" else {}
    used = session["masked"] + prior.get("masked", "") + to_json(decomposed)
    return {"status": "ready", "session": sid, "result": {
        "query_id": sid,
        "mode": result["mode"],
        "previous_query_id": session["previous_id"] if prior else None,
        "masked_question": session["masked"],
        "previous_masked_question": prior.get("masked"),
        "placeholders": {tag: {"type": kind_of(tag).capitalize(), "codes": value_object(name)["codes"]}
                         for tag, name in session["names"].items() if tag in used},
        "blocks": result["blocks"],
        "answer_shape": result["answer_shape"],
        "fallback": result["fallback"],
    }}


def check_shared(got):
    """같이 한 프로젝트 수는 함께 일한 상대 블록을 맨 앞에 두고 잰다. 상대가 없으면 AGG로 넘긴다."""
    if got["answer_shape"].get("by") != "shared_project_count" or got["fallback"]:
        return
    blocks = got["blocks"]
    if partner := next((b for b in blocks if b["type"] == "worked_with" and not b.get("negate")), None):
        blocks.insert(0, blocks.pop(blocks.index(partner)))
    else:
        got["fallback"] = {"reason": "AGG"}


def unresolved(result):
    """확정되지 않은 (종류, 값 객체)."""
    for block in result["blocks"]:
        for kind in FIELDS:
            if value := block.get(kind):
                yield from ((kind, v) for v in value.get("values", [value]) if v["status"] != "confirmed")


def end(sid, message):
    SESSIONS.pop(sid)
    return {"status": "end", "message": message}
