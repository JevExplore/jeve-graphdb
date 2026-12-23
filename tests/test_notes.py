import pytest

from query_normalization.notes import end_message, found_notes

pytestmark = pytest.mark.usefixtures("fixed_names")


def test_found_notes_once_per_value():
    person = {"text": "김민수", "codes": ["V0067", "V0074"], "status": "confirmed", "method": "all_candidates"}
    given = {"text": "서연", "codes": ["V0159"], "status": "confirmed", "method": "given_name"}
    blocks = [{"type": "worked_with", "person": person}, {"type": "worked_with", "person": given},
              {"type": "worked_with", "person": person}]
    assert found_notes(blocks) == ["'김민수'님이 두 명이라 모두 조건에 넣었어요.", "'서연'님을 이서연님으로 찾았어요."]


def test_found_notes_tell_role_group():
    role = {"text": "설계 역할", "codes": ["R0006", "R0007", "R0008", "R0009"], "status": "confirmed", "method": "group"}
    blocks = [{"type": "participation", "role": {"match": "any", "values": [role]}}]
    assert found_notes(blocks) == ["'설계 역할'에 맞는 역할을 모두 조건에 넣었어요: BA, AA, TA, DA"]


def test_found_notes_tell_domain_group():
    domain = {"text": "금융", "codes": ["D0007", "D0008"], "status": "confirmed", "method": "group"}
    blocks = [{"type": "participation", "domain": {"match": "any", "values": [domain]}}]
    assert found_notes(blocks) == ["'금융'에 맞는 분야를 찾았어요: 제1금융, 제2금융"]


def test_found_notes_tell_jev_projects():
    blocks = [{"type": "participation", "project": {"text": "KEPLA", "conditions": "22년", "codes": ["P0768", "P0871"],
                                                    "status": "confirmed", "method": "jev"}},
              {"type": "participation", "program": {"text": "하이닉스 수요 계획", "codes": ["B0012"],
                                                    "status": "confirmed", "method": "jev"}},
              {"type": "participation", "program": {"text": "KEPLA", "codes": ["B0012"],
                                                    "status": "confirmed", "method": "abbr"}}]
    assert found_notes(blocks) == [
        "'KEPLA', '22년'에 맞는 프로젝트를 찾았어요: SK하이닉스 KEPLA 수요 공급 계획 고도화 1차, SK하이닉스 KEPLA 수요 공급 계획 고도화 2차",
        "'하이닉스 수요 계획'에 맞는 사업을 찾았어요: SK하이닉스 KEPLA 수요 공급 계획 고도화"]


def test_found_notes_shorten_many_projects():
    codes = ["P0768", "P0871", "P0948", "P1053"]
    blocks = [{"type": "participation", "project": {"text": "KEPLA", "codes": codes, "status": "confirmed", "method": "jev"}}]
    assert found_notes(blocks) == ["'KEPLA'에 맞는 프로젝트 4개를 찾았어요: SK하이닉스 KEPLA 수요 공급 계획 고도화 1차, "
                                   "SK하이닉스 KEPLA 수요 공급 계획 고도화 2차, SK하이닉스 KEPLA 수요 공급 계획 고도화 3차 외 1개"]


def test_end_message_groups_texts():
    failed = [{"field": "tech", "text": "몽고"}, {"field": "domain", "text": "금융"}, {"field": "client", "text": "LG전자"}]
    assert end_message(failed) == (
        "'몽고', '금융'에 맞는 항목이 목록에 없어서 검색할 수 없어요. 다른 표현으로 다시 질문해 주세요.\n"
        "고객사 목록에서 'LG전자'에 맞는 회사를 찾지 못해 검색할 수 없어요.")


def test_end_message_names_program_first():
    failed = [{"field": "tech", "text": "몽고"},
              {"field": "program", "text": "KEPLA", "program": "B0012", "scope": "2030년"}]
    assert end_message(failed) == (
        "SK하이닉스 KEPLA 수요 공급 계획 고도화 사업에 '2030년'에 맞는 프로젝트가 없어서 검색할 수 없어요.\n"
        "'몽고'에 맞는 항목이 목록에 없어서 검색할 수 없어요. 다른 표현으로 다시 질문해 주세요.")
