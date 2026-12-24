"""Text2Cypher 결과 모양 (이슈 #28). Neo4j 없이 돈다."""
import pytest

from text2cypher.result import SHOW_ROWS, BadShape, asked_order, in_order, no_answer, shaped

FIND = {"type": "find"}


def people(n):
    return [{"person_id": f"V{i:04d}", "person_name": f"이름{i}", "days": i} for i in range(n)]


def test_table_shape():
    out = shaped(people(3), FIND, total=3)
    assert out["shape"] == {"type": "table", "kind": "person"}
    assert out["columns"] == ["person_id", "person_name", "days"]
    assert len(out["rows"]) == 3 and out["total"] == 3


def test_client_table():
    out = shaped([{"client_id": "C0019", "client_name": "SK", "project_count": 4}], FIND, total=1)
    assert out["shape"]["kind"] == "client"


def test_rows_cut_for_screen():
    out = shaped(people(SHOW_ROWS + 20), FIND, total=SHOW_ROWS + 20)
    assert len(out["rows"]) == SHOW_ROWS and out["total"] == SHOW_ROWS + 20


FOUND = "MATCH (p:Person) RETURN p.id AS person_id, p.name AS person_name"


@pytest.mark.parametrize("cypher, asked", [
    (FOUND, False),
    (f"{FOUND} ORDER BY person_id", False),
    (f"{FOUND}\nORDER BY p.id ASC LIMIT 5;", False),
    (f"{FOUND}, 1 AS days order by days DESC, person_id", True),
    (f"{FOUND} ORDER BY person_id DESC", True),
    # 가운데 정렬이나 서브쿼리 안의 정렬은 결과 순서가 아니다
    ("MATCH (p)-[r]->() WITH p, r ORDER BY r.start RETURN p.id AS person_id, p.name AS person_name ORDER BY person_id", False),
    ("MATCH (p) RETURN p.id AS person_id, p.name AS person_name, COLLECT { MATCH (p)-[r]->(j) RETURN j.name ORDER BY r.start } AS projects", False),
])
def test_asked_order(cypher, asked):
    assert asked_order(cypher) == asked


def test_people_in_name_order_unless_asked():
    """질문에 순서가 없으면 사람 코드순 대신 이름순 (#215). 사람 표가 아니면 그대로."""
    rows = [{"person_id": "V1", "person_name": "하늘"}, {"person_id": "V2", "person_name": "가람"}, {"person_id": "V3", "person_name": None}]
    assert [r["person_id"] for r in in_order(rows, f"{FOUND} ORDER BY person_id")] == ["V3", "V2", "V1"]
    assert in_order(rows, f"{FOUND} ORDER BY person_name DESC") == rows
    clients = [{"client_id": "C2", "client_name": "나"}, {"client_id": "C1", "client_name": "가"}]
    assert in_order(clients, "RETURN c.id AS client_id") == clients and in_order([], FOUND) == []


def test_count_value():
    out = shaped([{"count": 12}], {"type": "count"}, total=1)
    assert out["shape"] == {"type": "value"} and out["rows"] == [{"count": 12}]


@pytest.mark.parametrize("rows", [
    [{"id": "V0001", "name": "a"}],                      # 예전 칸 이름
    [{"person_name": "a", "person_id": "V0001"}],        # 순서 바뀜
    [{"person_id": "V0001", "client_name": "a"}],        # 종류가 다름
    [{"team_id": "T1", "team_name": "a"}],               # 없는 종류
    [{"person_id": "V0001"}],                            # 이름 칸 없음
    [{"person_id": "V0001", "person_name": "a"}, {"person_id": None, "person_name": None}],  # 빈 id 섞임
    [{"person_id": "V0001", "person_name": "a"}, {"person_id": " ", "person_name": "b"}],
])
def test_bad_table_shape(rows):
    with pytest.raises(BadShape):
        shaped(rows, FIND, total=1)


@pytest.mark.parametrize("rows, expected", [
    ([{"person_id": None, "person_name": None}], True),
    ([{"person_id": None, "person_name": None}, {"person_id": "", "person_name": None}], True),
    ([{"person_id": "V0001", "person_name": "a"}, {"person_id": None, "person_name": None}], False),
    ([{"count": None}], False),  # count는 빈 답이 아니라 모양 오류
])
def test_no_answer(rows, expected):
    assert no_answer(rows) is expected


def test_zero_count_is_answer():
    assert shaped([{"count": 0}], {"type": "count"}, total=1)["rows"] == [{"count": 0}]


@pytest.mark.parametrize("rows", [
    [{"n": 3}],             # 칸 이름이 다름
    [{"count": None}],
    [{"count": -1}],
    [{"count": "3"}],
    [{"count": 2.5}],
    [{"count": True}],
])
def test_bad_count_shape(rows):
    assert not no_answer(rows)
    with pytest.raises(BadShape):
        shaped(rows, {"type": "count"}, total=1)


AVG = {"type": "aggregate", "func": "avg", "field": "days"}


@pytest.mark.parametrize("rows", [[{"value": 365.5, "people": 12}], [{"value": 400, "people": 3}], [{"value": None, "people": 0}]])
def test_aggregate_value(rows):
    """"또는" 묶음 평균, 합계는 Text2Cypher로 온다 (#142). 블록 변환과 같은 value, people 한 줄이고 shape는 답 모양 그대로."""
    out = shaped(rows, AVG, total=1)
    assert out["shape"] == AVG and out["columns"] == ["value", "people"] and out["rows"] == rows


@pytest.mark.parametrize("rows", [
    [{"avg_days": 365.5, "people": 12}],                              # 칸 이름이 다름
    [{"value": 365.5}],                                               # people 없음
    [{"value": 1, "people": 1}, {"value": 2, "people": 1}],           # 두 줄
    [{"value": "365", "people": 1}],
    [{"value": float("nan"), "people": 1}],
    [{"value": True, "people": 1}],
    [{"value": 1.0, "people": -1}],
    [{"value": 1.0, "people": 1.5}],
    [{"person_id": "V0001", "person_name": "이름", "value": 1.0}],     # 사람 표로 답함
])
def test_bad_aggregate_shape(rows):
    with pytest.raises(BadShape):
        shaped(rows, AVG, total=1)


@pytest.mark.parametrize("rows", [
    [{"role_id": "R0001", "role_name": "PM", "avg_days": 700.5}],
    [{"domain_id": "D0001", "domain_name": "통신", "median_days": 365, "people": 4}],
])
def test_aggregate_legacy_group_table(rows):
    """#142 전에 저장된 Text2Cypher 평균·합계(항목별 계산 표)는 다시 열 때만 전처럼 표로 받는다 (#145). 새 검색은 value, people."""
    out = shaped(rows, AVG, total=1, saved=True)
    assert out["shape"] == {"type": "table", "kind": next(iter(rows[0]))[:-3]} and out["rows"] == rows
    with pytest.raises(BadShape):
        shaped(rows, AVG, total=1)


@pytest.mark.parametrize("rows", [
    [{"role_id": "R0001", "role_name": "PM"}],                                   # 계산값 칸 없음
    [{"role_id": "R0001", "role_name": "PM", "description": "설명"}],             # 뒤 칸이 수가 아님
    [{"role_id": "R0001", "role_name": "PM", "people": 3}],                       # 인원수만 있음
    [{"person_id": "V0001", "person_name": "이름", "avg_days": 1.0}],             # 사람 표는 예전 모양이 아님
])
def test_aggregate_legacy_needs_group_and_value(rows):
    with pytest.raises(BadShape):
        shaped(rows, AVG, total=1, saved=True)


BY_ROLE = {"type": "group_count", "by": "role"}


@pytest.mark.parametrize("rows", [
    [{"group_id": "R0001", "group_name": "PM", "count": 12}, {"group_id": "R0003", "group_name": "PL", "count": 3}],
    [{"group_id": "R0099", "group_name": None, "count": 1}],  # 그래프에 이름이 없는 코드
])
def test_group_count_value(rows):
    """"또는" 묶음 항목별 세기는 Text2Cypher로 온다 (#142). 블록 변환과 같은 group_id, group_name, count이고 shape는 답 모양 그대로."""
    out = shaped(rows, BY_ROLE, total=len(rows))
    assert out["shape"] == BY_ROLE and out["columns"] == ["group_id", "group_name", "count"]


@pytest.mark.parametrize("rows", [
    [{"person_id": "V0001", "person_name": "이름"}],                        # 사람 표로 답함
    [{"group": "R0001", "name": "PM", "count": 3}],                          # 칸 이름이 다름
    [{"group_id": "R0001", "group_name": "PM"}],                             # count 없음
    [{"group_id": "R0001", "group_name": "PM", "count": 3},
     {"group_id": None, "group_name": None, "count": 1}],                   # 코드 빈 줄
    [{"group_id": "R0001", "group_name": "PM", "count": "3"}],
    [{"group_id": "R0001", "group_name": "PM", "count": -1}],
    [{"group_id": "R0001", "group_name": "PM", "count": True}],
])
def test_bad_group_count_shape(rows):
    with pytest.raises(BadShape):
        shaped(rows, BY_ROLE, total=1)


@pytest.mark.parametrize("by, rows, kind", [
    ("role", [{"role_id": "R0001", "role_name": "PM", "count": 12}], "role"),
    ("tech", [{"skill_id": "S0036", "skill_name": "Java", "count": 5}], "skill"),
    ("client", [{"client_id": "C0001", "client_name": "SK텔레콤", "count": 7, "share": 0.4}], "client"),
    ("role", [{"role_id": "R0001", "role_name": "PM", "person_count": 12}], "role"),  # 전 프롬프트는 칸 이름이 자유였다
])
def test_group_count_legacy_columns(by, rows, kind):
    """#142 전에 저장된 Text2Cypher 항목별 세기(by에 맞는 칸 이름)는 전처럼 표로 받아 다시 열 수 있다."""
    out = shaped(rows, {"type": "group_count", "by": by}, total=1)
    assert out["shape"] == {"type": "table", "kind": kind}


@pytest.mark.parametrize("by, rows", [
    ("role", [{"client_id": "C0001", "client_name": "SKT", "count": 3}]),  # by와 다른 항목
    ("role", [{"role_id": "R0001", "role_name": "PM"}]),                    # 인원수 없음
])
def test_group_count_legacy_needs_matching_kind_and_count(by, rows):
    with pytest.raises(BadShape):
        shaped(rows, {"type": "group_count", "by": by}, total=1)


@pytest.mark.parametrize("by", [["role"], {"role": 1}, None, 3, "season"])
@pytest.mark.parametrize("rows", [
    [{"role_id": "R0001", "role_name": "PM", "count": 3}],                       # 예전 칸
    [{"group_id": "R0001", "group_name": "PM", "count": 3}],                     # 지금 칸
])
def test_group_count_broken_by_is_bad_shape(by, rows):
    """손상된 기록의 by가 목록, dict, 모르는 기준이면 칸 모양과 상관없이 TypeError(500) 대신 BadShape(409) (#145)."""
    with pytest.raises(BadShape):
        shaped(rows, {"type": "group_count", "by": by}, total=1)


TOP = {"type": "top_n", "n": 3, "by": "days"}


@pytest.mark.parametrize("rows", [
    [{"person_id": "V0001", "person_name": "이름", "value": 1200}, {"person_id": "V0002", "person_name": "이름", "value": 800.5}],
    [{"person_id": "V0001", "person_name": "이름", "client": "SKT", "value": 7}],            # value가 셋째 칸이 아니어도 됨
])
def test_top_n_ranked(rows):
    """"또는" 순위 질문의 Text2Cypher 응답은 순위값 value(수) 칸이 있어야 한다 (#145)."""
    assert shaped(rows, TOP, total=len(rows))["shape"] == {"type": "table", "kind": "person"}


@pytest.mark.parametrize("rows", [
    [{"person_id": "V0001", "person_name": "이름"}],                                          # 사람 목록만
    [{"person_id": "V0001", "person_name": "이름", "value": "1200"}],                         # 수가 아님
    [{"person_id": "V0001", "person_name": "이름", "value": True}],
    [{"person_id": "V0001", "person_name": "이름", "value": 3}, {"person_id": "V0002", "person_name": "이름", "value": None}],
    [{"person_id": "V0001", "person_name": "이름", "value": None, "project_count": 7}],     # 다른 수 칸이 빈 순위값을 가리지 않음
    [{"person_id": "V0001", "person_name": "이름", "days": 1200}],                          # 새 검색은 value 칸
])
def test_top_n_without_rank_value(rows):
    with pytest.raises(BadShape):
        shaped(rows, TOP, total=len(rows))


@pytest.mark.parametrize("rows", [
    [{"person_id": "V0001", "person_name": "이름"}],
    [{"person_id": "V0001", "person_name": "이름", "days": 1200}],                          # 프롬프트 전 기록의 칸 이름
])
def test_saved_top_n_opens_without_rank_value(rows):
    """순위값 검사(#145) 전에 저장된 순위 기록은 다시 열 수 있다. 저장할 때 통과한 모양이라서."""
    assert shaped(rows, TOP, total=1, saved=True)["shape"] == {"type": "table", "kind": "person"}


def test_group_kinds_follow_block_conversion():
    """항목별 세기 by → 노드 종류는 build.py의 GROUP_KEYS에서 읽는다 (#145)."""
    from cypher_conversion.build import GROUP_KEYS
    from text2cypher.result import GROUP_KINDS, KINDS
    assert GROUP_KINDS == {"role": "role", "tech": "skill", "client": "client", "domain": "domain", "program": "program"}
    assert set(GROUP_KINDS) == set(GROUP_KEYS) and set(GROUP_KINDS.values()) <= KINDS
