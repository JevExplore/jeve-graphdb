import pytest

from query_normalization.ask import apply_answers, include_all, name_questions, term_answers, term_questions
from query_normalization.masking import mask, value_object


def test_same_name_question():
    _, names = mask("김민수님이랑 일한 사람")
    assert name_questions(names) == {"[사람1]": {"id": "q1", "text": "'김민수'님이 두 명 있어요. 누구인가요?", "multi": False, "options": [
        {"label": "김민수 · Hi-Tech사업팀 · Software Architect", "codes": ["V0067"]},
        {"label": "김민수 · AX DB기술팀 · Middleware/Database Engineering", "codes": ["V0074"]},
        {"label": "둘 다 아니에요", "codes": []}]}}


def test_group_question():
    _, names = mask("SK 프로젝트 해본 사람")
    question = name_questions(names)["[고객사1]"]
    labels = [o["label"] for o in question["options"]]
    assert question["text"] == "'SK'에 맞는 회사를 골라 주세요." and question["multi"]
    assert labels[:3] == ["SK 계열 전체 (13곳)", "SK(주)만", "SK텔레콤"] and labels[-1] == "목록에 없는 회사예요"
    assert len(question["options"][0]["codes"]) == 13 and len(labels) == 15


def test_group_without_exact_name():
    _, names = mask("LG 프로젝트 해본 사람")
    assert [o["label"] for o in name_questions(names)["[고객사1]"]["options"]] == [
        "LG 계열 전체 (2곳)", "LG유플러스", "LG화학", "목록에 없는 회사예요"]


def test_single_candidate_not_asked():
    _, names = mask("SKT에서 SOFA 해본 이서연")
    assert name_questions(names) == {}


def test_answers_confirm_codes():
    _, names = mask("SK에서 김민수님이랑 일한 사람")
    asked = name_questions(names)
    names, message = apply_answers(names, asked, {"q1": [0], "q2": [1]})
    client, person = value_object(names["[고객사1]"]), value_object(names["[사람1]"])
    assert message is None and len(client["codes"]) == 13 and client["status"] == "confirmed" and client["method"] == "user"
    assert person == {"text": "김민수", "codes": ["V0074"], "status": "confirmed", "method": "user"}


def test_include_all():
    _, names = mask("SK에서 김민수님이랑 SKT 해본 사람")
    names, notes = include_all(names)
    client, person = value_object(names["[고객사1]"]), value_object(names["[사람1]"])
    assert len(client["codes"]) == 13 and client["method"] == "all_candidates"
    assert person == {"text": "김민수", "codes": ["V0067", "V0074"], "status": "confirmed", "method": "all_candidates"}
    assert value_object(names["[고객사2]"])["method"] != "all_candidates" and notes == [
        "'SK'에 맞는 후보 13개를 모두 조건에 넣었어요.", "'김민수'님이 두 명이라 모두 조건에 넣었어요."]


def test_none_answer_ends():
    _, names = mask("김민수님이랑 일한 사람")
    assert apply_answers(names, name_questions(names), {"q1": [2]}) == (
        None, "'김민수'님을 찾을 수 없어서 검색할 수 없어요. 이름을 확인해 주세요.")


@pytest.mark.parametrize("answers", [{}, {"q1": []}, {"q1": [0, 1]}, {"q1": [-1]}, {"q1": [3]}])
def test_invalid_answers(answers):
    _, names = mask("김민수님이랑 일한 사람")
    with pytest.raises(ValueError):
        apply_answers(names, name_questions(names), answers)


def test_term_questions_and_answers():
    asked = term_questions({"domain": {"금융": [("D0007", "제1금융"), ("D0008", "제2금융")]}, "role": {"설계": [("R0003", "AA")]}})
    assert [q["text"] for texts in asked.values() for q in texts.values()] == [
        "'금융'에 맞는 분야를 골라 주세요.", "'설계'에 맞는 역할을 골라 주세요."]
    assert term_answers(asked, {"q1": [1, 0], "q2": [0]}) == ({"domain": {"금융": ["D0007", "D0008"]}, "role": {"설계": ["R0003"]}}, None)
    assert term_answers(asked, {"q1": [2], "q2": [0]})[1].startswith("'금융'에 맞는 항목이")
    with pytest.raises(ValueError):
        term_answers(asked, {"q1": [0]})
