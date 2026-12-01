import pytest

from query_normalization.masking import mask, value_object
from query_normalization.notes import end_message, include_all

pytestmark = pytest.mark.needs_data


def test_include_all():
    _, names = mask("SK에서 김민수님이랑 SKT 해본 사람")
    names, notes = include_all(names)
    client, person = value_object(names["[고객사1]"]), value_object(names["[사람1]"])
    assert len(client["codes"]) == 13 and client["method"] == "all_candidates"
    assert person == {"text": "김민수", "codes": ["V0067", "V0074"], "status": "confirmed", "method": "all_candidates"}
    assert value_object(names["[고객사2]"])["method"] != "all_candidates" and notes == [
        "'SK'에 맞는 후보 13개를 모두 조건에 넣었어요.", "'김민수'님이 두 명이라 모두 조건에 넣었어요."]


def test_end_message_groups_texts():
    assert end_message([("tech", "몽고"), ("domain", "금융"), ("tech", "몽고"), ("client", "LG전자")]) == (
        "'몽고', '금융'에 맞는 항목이 목록에 없어서 검색할 수 없어요. 다른 표현으로 다시 질문해 주세요.\n"
        "고객사 목록에서 'LG전자'에 맞는 회사를 찾지 못해 검색할 수 없어요.")
