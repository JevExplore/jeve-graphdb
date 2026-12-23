import pytest

from query_normalization import jev

pytestmark = pytest.mark.usefixtures("fixed_names")


def test_request():
    state, questions = jev.request("SKT 금융 프로젝트에서 오라클 쓴 사람", [("domain", "금융"), ("tech", "오라클")])
    assert state == {"작업": jev.TASK, "질문": "SKT 금융 프로젝트에서 오라클 쓴 사람"}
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


@pytest.mark.parametrize("prob, code", [(0.7, "D0007"), (0.69, None)])
def test_domain_threshold(prob, code):
    assert jev.decided("domain", {"choice": "D0007 제1금융", "probabilities": {"D0007 제1금융": prob}}) == code

