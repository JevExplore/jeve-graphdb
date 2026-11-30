import pytest

from query_normalization import jev

pytestmark = pytest.mark.needs_data


def test_request():
    state, questions = jev.request("[고객사1] 금융 프로젝트에서 오라클 쓴 사람", [("domain", "금융"), ("tech", "오라클")])
    assert state == {"작업": jev.TASK, "질문": "[고객사1] 금융 프로젝트에서 오라클 쓴 사람"}
    assert list(questions) == ["q0", "q1"] and questions["q1"]["instructions"].startswith("검색 질문 속 기술 표현 「오라클」")
    domains = questions["q0"]["criteria"]
    assert list(domains)[-2:] == [jev.NONE_LABEL, jev.UNSURE_LABEL] and len(domains) == 12
    assert questions["q1"]["criteria"]["S0067 Oracle"] == "DB운영_RDB"


@pytest.mark.parametrize("answer, code", [
    ({"choice": "S0067 Oracle", "probabilities": {"S0067 Oracle": 0.85}}, "S0067"),
    ({"choice": "S0067 Oracle", "probabilities": {"S0067 Oracle": 0.84}}, None),
    ({"choice": jev.UNSURE_LABEL, "probabilities": {jev.UNSURE_LABEL: 0.99}}, None),
    ({"choice": "S0067 Oracle"}, None),
    ({"choice": "Oracle", "probabilities": {"Oracle": 0.99}}, None),
])
def test_decided(answer, code):
    assert jev.decided("tech", answer) == code


@pytest.mark.parametrize("choice, probs, found", [
    ("D0007 제1금융", {"D0008 제2금융": 0.4, "D0007 제1금융": 0.5, "D0006 공공": 0.04}, [("D0007", "제1금융"), ("D0008", "제2금융")]),
    ("D0001 통신", {"D0001 통신": 0.3, "D0002 제조 대내 Hi-Tech": 0.2, "D0003 유통/물류/서비스": 0.2, "D0006 공공": 0.1},
     [("D0001", "통신"), ("D0002", "제조 대내 Hi-Tech"), ("D0003", "유통/물류/서비스")]),
    ("금융", {jev.UNSURE_LABEL: 0.06, "금융": 0.5, "D0007 제1금융": 0.04}, []),
    (jev.NONE_LABEL, {jev.NONE_LABEL: 0.88, "D0008 제2금융": 0.07, "D0006 공공": 0.05}, []),
    (jev.UNSURE_LABEL, {jev.UNSURE_LABEL: 0.5, "D0007 제1금융": 0.3, "D0008 제2금융": 0.2},
     [("D0007", "제1금융"), ("D0008", "제2금융")]),
    (None, {}, []),
])
def test_candidates(choice, probs, found):
    assert jev.candidates("domain", {"choice": choice, "probabilities": probs}) == found
