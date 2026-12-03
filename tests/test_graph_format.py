"""노드, 선을 화면 모양으로 바꾸기 (이슈 #97)."""
from datetime import date

import pytest

from cypher_conversion.graph_format import career_years, nodes, ym

def fake_run(rows_by_label=None):
    """노드 쿼리에 라벨로 답한다."""
    def run(cypher, params):
        label = cypher.split("MATCH (n:", 1)[1].split(")", 1)[0]
        return [r for r in (rows_by_label or {}).get(label, []) if r["id"] in params["ids"]]
    return run


@pytest.mark.parametrize("value, got", [(None, None), (date(2021, 2, 3), "2021-02"), ("2021-02-03", "2021-02")])
def test_ym(value, got):
    assert ym(value) == got


@pytest.mark.parametrize("start, today, years", [
    (date(2015, 12, 1), "2026-12-01", 11),
    (date(2015, 12, 2), "2026-12-01", 10),
    (date(2015, 1, 1), date(2026, 12, 1), 11),
    (None, "2026-12-01", None),
])
def test_career_years_counts_full_years_to_base_date(start, today, years):
    assert career_years(start, today) == years


def test_nodes_keep_order_and_drop_unknown_codes():
    """역할(R), 그래프에 없는 코드는 빠지고 같은 코드는 한 번만 나온다."""
    run = fake_run({"Domain": [{"id": "D0001", "name": "통신"}],
                    "Skill": [{"id": "S0001", "name": "Java", "category": "언어"}]})
    got = nodes(["S0001", "R0001", "D0001", "S0001", "D0009"], run=run)
    assert got == [{"id": "S0001", "kind": "skill", "name": "Java", "attrs": {"category": "언어"}},
                   {"id": "D0001", "kind": "domain", "name": "통신", "attrs": {}}]


def test_person_and_project_attrs():
    person = {"id": "V0001", "name": "이름", "start": date(2015, 3, 2), "hire": date(2019, 1, 7), "project_count": 2,
              "colleague_count": 3, "top_skills": [{"id": "S0001", "name": "Java"}]}
    project = {"id": "P0001", "name": "프로젝트1", "start": date(2022, 1, 1), "end": date(2022, 12, 31),
               "client": [{"id": "C0001", "name": "SK텔레콤"}], "domain": [{"id": "D0001", "name": "통신"}],
               "program": [{"id": "B0001", "name": "사업", "phase": 2}], "headcount": 5}
    loose = {**project, "id": "P0002", "program": []}
    got = nodes(["V0001", "P0001", "P0002"], "2026-12-01", fake_run({"Person": [person], "Project": [project, loose]}))
    assert got[0]["attrs"] == {"start_ym": "2015-03", "hire_ym": "2019-01", "career_years": 11, "project_count": 2,
                               "colleague_count": 3, "top_skills": [{"id": "S0001", "name": "Java"}]}
    assert got[1]["attrs"] == {"start": "2022-01", "end": "2022-12", "client": {"id": "C0001", "name": "SK텔레콤"},
                               "domain": {"id": "D0001", "name": "통신"}, "program": {"id": "B0001", "name": "사업"},
                               "phase": 2, "headcount": 5}
    assert got[2]["attrs"]["program"] is None and got[2]["attrs"]["phase"] is None


# ---------------------------------------------------------------- Neo4j에서 실행

ATTR_KEYS = {
    "person": {"start_ym", "hire_ym", "career_years", "project_count", "colleague_count", "top_skills"},
    "project": {"start", "end", "client", "domain", "program", "phase", "headcount"},
    "program": {"type", "client", "phase_count", "start", "end"},
    "client": {"display_name", "abbr", "domain"},
    "domain": set(),
    "skill": {"category"},
}


@pytest.fixture(scope="module")
def run_cypher():
    try:
        from cypher_conversion import run
        run.run_cypher("RETURN 1", {})
    except Exception as e:  # 접속 정보 없음, 서버 꺼짐
        pytest.skip(f"Neo4j에 접속할 수 없어 건너뜀: {type(e).__name__}")
    return run.run_cypher


def test_node_queries_run_on_graph(run_cypher):
    """종류마다 노드 하나씩 골라 실제 그래프에서 attrs 칸이 다 나오는지."""
    picks = run_cypher("""MATCH (n) WHERE n:Person OR n:Project OR n:Program OR n:Client OR n:Domain OR n:Skill
                          WITH labels(n)[0] AS label, min(n.id) AS id RETURN id""", {})
    got = nodes([r["id"] for r in picks], "2026-12-01")
    assert {n["kind"] for n in got} == set(ATTR_KEYS)
    for n in got:
        assert set(n["attrs"]) == ATTR_KEYS[n["kind"]] and n["name"]
