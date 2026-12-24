"""조건을 하나씩 빼기 (#212)."""
import copy

import pytest

from query_normalization.conditions import removals


def texts(*found, match="any"):
    return {"match": match, "texts": list(found)}


def labels(*blocks):
    return [(c["key"], c["label"]) for c in removals(list(blocks))]


SKT_PM = {"type": "participation", "negate": False, "client": texts("SKT"), "role": texts("PM")}


def test_each_name_is_removed_alone():
    assert labels(SKT_PM) == [("0.client", "SKT"), ("0.role", "PM")]
    before = copy.deepcopy(SKT_PM)
    left = {c["key"]: c["blocks"] for c in removals([SKT_PM])}
    assert left["0.client"] == [{"type": "participation", "negate": False, "role": texts("PM")}]
    left["0.role"][0]["client"]["texts"].append("바꿈")
    assert SKT_PM == before  # 세션에 든 원본은 그대로다


def test_values_that_must_all_match_split():
    both = {"type": "participation", "tech": texts("Java", "Kafka", match="all")}
    assert labels(both) == [("0.tech0", "Java"), ("0.tech1", "Kafka")]
    assert removals([both])[1]["blocks"] == [{"type": "participation", "tech": texts("Java", match="all")}]
    assert labels({"type": "participation", "tech": texts("Java", "Kafka")}) == [("0", "Java 또는 Kafka")]


def test_limit_goes_alone_or_with_its_only_name():
    """"자바 5년 이상"에서 자바만 빼면 "아무 일이나 5년 이상"이 되므로, 5년 이상만 빼거나 통째로 뺀다."""
    java = {"type": "participation", "tech": texts("자바", match="all"), "min_years": 5}
    assert labels(java) == [("0.years", "5년 이상"), ("0", "자바 · 5년 이상")]
    assert [c["blocks"] for c in removals([java])] == [[{"type": "participation", "tech": texts("자바", match="all")}], []]


def test_client_widens_to_its_domain():
    """넓힐 수 있는 고객사 조건만. 나머지 칸은 그대로 둔다 (#222)."""
    def wide(block):
        return [(c["key"], c["label"], c["broader"], c["blocks"]) for c in removals([block], {"SKT": "통신", "KT": "통신", "NH": "금융"}.get) if c["broader"]]

    assert wide(SKT_PM) == [("0.wider", "SKT", "통신", [{"type": "participation", "negate": False, "role": texts("PM"), "domain": texts("통신")}])]
    either = {"type": "participation", "client": texts("SKT", "KT", "NH")}
    assert wide(either) == [("0.wider", "SKT 또는 KT 또는 NH", "통신 또는 금융", [{"type": "participation", "domain": texts("통신", "금융")}])]
    for block in ({**SKT_PM, "domain": texts("금융")}, {**SKT_PM, "project": {"text": "KEPLA"}}, {**SKT_PM, "client": texts("SKT", "KT", match="all")},
                  {**SKT_PM, "client": texts("모르는 회사")}, {**SKT_PM, "negate": True}, {**SKT_PM, "client": None}):
        assert wide({k: v for k, v in block.items() if v is not None}) == []


def test_softer_conditions_go_first():
    """기간 → 횟수 → 고객사 넓히기 → 이름 조건 차례로 풀어 본다 (#222)."""
    block = {**SKT_PM, "min_count": 3, "period": {"kind": "recent_years", "value": 3}}
    found = removals([block, {"type": "hire_period", "min_years": 5}], lambda _: "통신")
    assert [c["key"] for c in sorted(found, key=lambda c: c["step"])] == ["0.period", "0.count", "1", "0.wider", "0.client", "0.role"]


def test_or_group_and_negated_block_go_whole():
    """"또는"의 한쪽이나 부정 조건의 일부만 빼면 사람이 오히려 줄어든다."""
    either = [{"type": "participation", "or_group": 1, "role": texts("PM")}, {"type": "has_skill", "or_group": 1, "tech": texts("자바")}]
    without = {"type": "participation", "negate": True, "client": texts("KT"), "role": texts("PL")}
    assert labels(SKT_PM, *either, without) == [
        ("0.client", "SKT"), ("0.role", "PM"), ("or1", "PM 또는 자바"), ("3", "KT · PL 제외")]
    assert {c["key"]: c["blocks"] for c in removals([SKT_PM, *either, without])}["or1"] == [SKT_PM, without]


def test_year_leaves_with_its_program():
    """"22년 KEPLA"의 연도는 사업 범위와 기간 두 곳에 있어서 같이 빠져야 한다."""
    block = {"type": "participation", "project": {"text": "KEPLA", "conditions": "22년"}, "role": texts("PM"),
             "period": {"kind": "range", "from": "2022-01-01", "to": "2022-12-31"}}
    assert labels(block) == [("0.project", "KEPLA 22년"), ("0.role", "PM")]
    assert removals([block])[0]["blocks"] == [{"type": "participation", "role": texts("PM")}]


@pytest.mark.parametrize("scope, period, together", [
    ("22년", {"kind": "range", "from": "2022-01-01", "to": "2022-12-31"}, True),
    ("2022년", {"kind": "range", "from": "2022-01-01"}, True),
    ("20년부터 22년", {"kind": "range", "from": "2020-01-01", "to": "2022-12-31"}, True),
    ("5년차 유지보수", {"kind": "recent_years", "value": 5}, False),
    ("22년", {"kind": "range", "from": "2024-01-01", "to": "2024-12-31"}, False),
])
def test_only_the_same_year_goes_together(scope, period, together):
    block = {"type": "participation", "project": {"text": "KEPLA", "conditions": scope}, "role": texts("PM"), "period": period}
    changes = {c["key"]: c["blocks"][0] for c in removals([block])}
    assert ("period" in changes["0.project"]) != together and ("0.period" in changes) != together


def test_same_words_tell_which_one():
    twice = [{"type": "participation", "client": texts("SKT"), "role": texts("DBA")}, {"type": "participation", "client": texts("SKT"), "tech": texts("Java")}]
    assert labels(*twice) == [("0.client", "SKT (SKT · DBA)"), ("0.role", "DBA"), ("1.client", "SKT (SKT · Java)"), ("1.tech", "Java")]


def test_number_alone_is_not_a_group():
    assert labels({"type": "participation", "or_group": 1, "role": texts("PM")}) == [("0", "PM")]


def test_partner_goes_with_the_whole_block():
    met = {"type": "worked_with", "person": "박서준", "client": texts("SKT"), "min_shared_projects": 2}
    assert labels(met) == [("0.client", "SKT"), ("0.shared_projects", "2번 이상"), ("0", "박서준님과 같이 일함 · SKT · 2번 이상")]


@pytest.mark.parametrize("block, label", [
    ({"type": "participation", "period": {"kind": "current"}}, "지금 참여 중"),
    ({"type": "participation", "negate": True}, "프로젝트 이력 제외"),
    ({"type": "participation", "negate": True, "period": {"kind": "current"}}, "지금 투입 가능"),
    ({"type": "participation", "negate": True, "client": texts("SKT"), "period": {"kind": "current"}}, "SKT · 지금 참여 중 제외"),
    ({"type": "participation", "project": {"text": "KEPLA 2차", "conditions": "2차"}}, "KEPLA 2차"),
    ({"type": "participation", "project": {"text": "KEPLA", "conditions": "22년"},
      "period": {"kind": "range", "from": "2022-01-01", "to": "2022-12-31"}}, "KEPLA 22년"),
    ({"type": "participation", "tech": texts("A", "B", "C", "D", "E")}, "A 또는 B 또는 C 등 5개"),
    ({"type": "program_all_stages", "project": {"text": "MIRAK"}}, "MIRAK 모든 단계"),
    ({"type": "pre_hire"}, "입사 전 이력"),
    ({"type": "pre_hire", "client": texts("LG화학")}, "입사 전 LG화학"),
    ({"type": "person", "person": "이서연"}, "이서연"),
    ({"type": "hire_period", "basis": "career", "min_years": 10}, "경력 10년 이상"),
    ({"type": "hire_period", "min_years": 3, "max_years": 5}, "입사 3~5년"),
    ({"type": "hire_period", "basis": "hire", "max_years": 3}, "입사 3년 이하"),
    ({"type": "hire_period", "basis": "hire", "period": {"kind": "range", "from": "2020-01-01"}}, "2020년 이후 입사"),
    ({"type": "compare", "metric": "days", "left": {"tech": texts("파이썬")}, "right": {"tech": texts("자바")}}, "파이썬, 자바 비교"),
])
def test_whole_block_labels(block, label):
    assert labels(block) == [("0", label)]


@pytest.mark.parametrize("limit, label", [
    ({"period": {"kind": "recent_years", "value": 3}}, "최근 3년"),
    ({"period": {"kind": "recent_years", "value": 0.5}}, "최근 6개월"),
    ({"period": {"kind": "range", "from": "2020-01-01", "to": "2022-12-31"}}, "2020년~2022년"),
    ({"period": {"kind": "range", "from": "2025-01-01", "to": "2025-12-31"}}, "2025년"),
    ({"period": {"kind": "range", "from": "2020-03-01"}}, "2020-03-01 이후"),
    ({"period": {"kind": "range", "to": "2020-12-31"}}, "2020년까지"),
    ({"min_count": 3}, "3번 이상"),
    ({"min_years": 1.5}, "1.5년 이상"),
    ({"min_project_count": 2, "max_project_count": 2}, "프로젝트 2개"),
    ({"min_proficiency": "중"}, "숙련도 중 이상"),
    ({"min_proficiency": "상"}, "숙련도 상"),
    ({"min_proficiency": "하"}, "숙련도 하 이상"),
    ({"min_proficiency": "하", "max_proficiency": "중"}, "숙련도 중 이하"),
    ({"max_proficiency": "하"}, "숙련도 하"),
])
def test_limit_labels(limit, label):
    assert labels({"type": "has_skill", "tech": texts("Redis"), **limit})[0][1] == label
