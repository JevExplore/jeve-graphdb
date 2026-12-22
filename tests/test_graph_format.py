"""노드, 선을 화면 모양으로 바꾸기 (이슈 #97)."""
from datetime import date

import pytest

from cypher_conversion import graph_format
from cypher_conversion.graph_format import career_years, edges, nodes, subgraph, ym

NAMES = {"R0001": "PM", "R0003": "PL", "S0001": "Java", "S0002": "Spring", "D0001": "통신", "D0002": "제조",
         "P0001": "프로젝트1", "P0002": "프로젝트2"}


def fake_run(rows_by_label=None, calls=None, co=None):
    """노드 쿼리는 라벨로, 이름 쿼리는 NAMES로, 같은 기간 참여자 수는 co({(사람, 프로젝트): 수})로 답한다."""
    def run(cypher, params):
        if calls is not None:
            calls.append(cypher)
        if cypher == graph_format.CO_PARTICIPANTS:
            return [{"person": a, "project": b, "n": (co or {})[a, b]} for a, b in params["pairs"] if (a, b) in (co or {})]
        if cypher == graph_format.NAMES:
            return [{"id": c, "name": NAMES[c]} for c in params["ids"] if c in NAMES]
        label = cypher.split("MATCH (n:", 1)[1].split(")", 1)[0]
        return [r for r in (rows_by_label or {}).get(label, []) if r["id"] in params["ids"]]
    return run


def rel(kind, source, target, **props):
    return {"type": kind, "source": source, "target": target, "props": props}


@pytest.mark.parametrize("value, got", [(None, None), (date(2021, 2, 3), "2021-02"), ("2021-02-03", "2021-02"),
                                        ("20240102", "2024-01")])
def test_ym(value, got):
    assert ym(value) == got


@pytest.mark.parametrize("start, today, years", [
    (date(2015, 12, 1), "2026-12-01", 11),
    (date(2015, 12, 2), "2026-12-01", 10),
    (date(2015, 1, 1), date(2026, 12, 1), 11),
    ("20151202", "2026-12-01", 10),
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


def test_participation_with_segments():
    got = edges([rel("PARTICIPATED_IN", "V0001", "P0001", role_ids=["R0001"], tech_ids=["S0001"],
                     start=date(2021, 2, 1), end=date(2022, 3, 31), days=424, period_end_type="recorded",
                     seg_starts=[date(2021, 2, 1), date(2022, 1, 1)], seg_ends=[date(2021, 12, 31), date(2022, 3, 31)])],
                fake_run(co={("V0001", "P0001"): 3}))
    assert got == [{"id": "V0001-PARTICIPATED_IN-P0001", "type": "PARTICIPATED_IN", "source": "V0001", "target": "P0001",
                    "attrs": {"roles": [{"id": "R0001", "name": "PM"}], "techs": [{"id": "S0001", "name": "Java"}],
                              "start": "2021-02", "end": "2022-03",
                              "periods": [{"start": "2021-02", "end": "2021-12"}, {"start": "2022-01", "end": "2022-03"}],
                              "days": 424, "duration_months": None, "planned": False, "co_participant_count": 3}}]


@pytest.mark.parametrize("props, periods", [
    ({"duration_months": 6}, []),
    ({"start": date(2026, 1, 1), "end": date(2027, 6, 30)}, [{"start": "2026-01", "end": "2027-06"}]),
])
def test_participation_without_segments(props, periods):
    """날짜 없는 이력은 구간 []. 구간 배열 없이 시작, 종료만 있으면 한 구간."""
    attrs = edges([rel("PARTICIPATED_IN", "V0001", "P0001", role_ids=[], tech_ids=[], period_end_type="planned", **props)],
                  fake_run())[0]["attrs"]
    assert attrs["periods"] == periods and attrs["planned"] is True
    assert attrs["duration_months"] == props.get("duration_months")
    assert attrs["co_participant_count"] == (None if "start" not in props else 0)


def test_pre_hire_rows_merge_into_one_edge():
    """사람-고객사 한 쌍의 여러 줄을 선 하나로. 역할, 기술은 모으고 구간은 시간순, 일수는 더하고 도메인은 최근 줄 것."""
    later = rel("PRE_HIRE_SERVED", "V0001", "C0001", role_ids=["R0001", "R0003"], tech_ids=["S0002"], domain_id="D0002",
                days=100, start=date(2019, 1, 1), end=date(2019, 4, 10), seg_starts=[date(2019, 1, 1)], seg_ends=[date(2019, 4, 10)])
    earlier = rel("PRE_HIRE_SERVED", "V0001", "C0001", role_ids=["R0001"], tech_ids=["S0001"], domain_id="D0001",
                  days=200, start=date(2016, 1, 1), end=date(2016, 7, 19), seg_starts=[date(2016, 1, 1)], seg_ends=[date(2016, 7, 19)])
    got = edges([later, earlier], fake_run())
    assert len(got) == 1 and got[0]["id"] == "V0001-PRE_HIRE_SERVED-C0001"
    assert got[0]["attrs"] == {"roles": [{"id": "R0001", "name": "PM"}, {"id": "R0003", "name": "PL"}],
                               "techs": [{"id": "S0002", "name": "Spring"}, {"id": "S0001", "name": "Java"}],
                               "periods": [{"start": "2016-01", "end": "2016-07"}, {"start": "2019-01", "end": "2019-04"}],
                               "days": 300, "domain": {"id": "D0002", "name": "제조"}}


def test_same_month_compares_full_dates():
    """같은 달 안에서도 날짜로 비교한다. 1월 31일에 끝난 줄이 최근이고, 1월 3일에 시작한 구간이 앞."""
    def row(start, end, domain):
        return rel("PRE_HIRE_SERVED", "V0001", "C0001", role_ids=[], tech_ids=[], domain_id=domain, days=1,
                   seg_starts=[start], seg_ends=[end])
    got = edges([row(date(2016, 1, 20), date(2016, 2, 5), "D0001"), row(date(2016, 1, 3), date(2016, 3, 31), "D0002")],
                fake_run())[0]["attrs"]
    assert got["periods"] == [{"start": "2016-01", "end": "2016-03"}, {"start": "2016-01", "end": "2016-02"}]
    got = edges([row(date(2015, 1, 1), date(2016, 1, 5), "D0001"), row(date(2015, 6, 1), date(2016, 1, 31), "D0002")],
                fake_run())[0]["attrs"]
    assert got["domain"] == {"id": "D0002", "name": "제조"}


def test_latest_pre_hire_row_without_end_uses_start():
    """2018년에 끝난 줄보다 2019년에 시작하고 종료일이 빈 줄이 최근이다."""
    ended = rel("PRE_HIRE_SERVED", "V0001", "C0001", role_ids=[], tech_ids=[], domain_id="D0001", days=1,
                start=date(2017, 1, 1), end=date(2018, 6, 30))
    open_end = rel("PRE_HIRE_SERVED", "V0001", "C0001", role_ids=[], tech_ids=[], domain_id="D0002", days=1,
                   start=date(2019, 3, 1))
    assert edges([ended, open_end], fake_run())[0]["attrs"]["domain"] == {"id": "D0002", "name": "제조"}


def test_pre_hire_rows_without_dates():
    """날짜가 하나도 없는 줄만 있으면 구간 []. 날짜 있는 줄이 섞이면 그 줄이 최근이다."""
    undated = rel("PRE_HIRE_SERVED", "V0001", "C0001", role_ids=[], tech_ids=[], domain_id="D0001")
    dated = rel("PRE_HIRE_SERVED", "V0001", "C0001", role_ids=[], tech_ids=[], domain_id="D0002",
                start=date(2019, 1, 1), end=date(2019, 6, 30))
    alone = edges([undated], fake_run())[0]["attrs"]
    assert alone["periods"] == [] and alone["domain"] == {"id": "D0001", "name": "통신"}
    assert edges([dated, undated], fake_run())[0]["attrs"]["domain"] == {"id": "D0002", "name": "제조"}


def test_latest_pre_hire_row_does_not_depend_on_order():
    """종료일이 같으면 늦게 시작한 줄, 그것도 같으면 도메인 코드 순. 넣는 순서를 바꿔도 같은 도메인."""
    def row(start, domain):
        return rel("PRE_HIRE_SERVED", "V0001", "C0001", role_ids=[], tech_ids=[], domain_id=domain, days=1,
                   start=start, end=date(2020, 12, 31))
    early, late = row(date(2018, 1, 1), "D0002"), row(date(2020, 1, 1), "D0001")
    same_a, same_b = row(date(2020, 1, 1), "D0001"), row(date(2020, 1, 1), "D0002")
    for rows, domain in [([early, late], "D0001"), ([late, early], "D0001"), ([same_a, same_b], "D0002"), ([same_b, same_a], "D0002")]:
        assert edges(rows, fake_run())[0]["attrs"]["domain"]["id"] == domain


def test_empty_segment_is_skipped():
    """시작, 종료가 다 빈 구간은 빼고, 남은 구간이 없으면 줄의 시작, 종료를 쓴다."""
    attrs = edges([rel("PRE_HIRE_SERVED", "V0001", "C0001", role_ids=[], tech_ids=[], seg_starts=[None], seg_ends=[None],
                       start=date(2019, 3, 1), end=date(2019, 5, 31))], fake_run())[0]["attrs"]
    assert attrs["periods"] == [{"start": "2019-03", "end": "2019-05"}]


def test_latest_pre_hire_row_checks_row_end_too():
    """종료 배열이 비어도 줄 종료일(2024년)이 있으면 그 줄이 2023년에 끝난 줄보다 최근이다."""
    long_row = rel("PRE_HIRE_SERVED", "V0001", "C0001", role_ids=[], tech_ids=[], domain_id="D0002", days=1,
                   start=date(2019, 1, 1), end=date(2024, 6, 30), seg_starts=[date(2019, 1, 1)], seg_ends=[])
    ended = rel("PRE_HIRE_SERVED", "V0001", "C0001", role_ids=[], tech_ids=[], domain_id="D0001", days=1,
                start=date(2020, 1, 1), end=date(2023, 6, 30))
    attrs = edges([ended, long_row], fake_run())[0]["attrs"]
    assert attrs["domain"] == {"id": "D0002", "name": "제조"}
    assert {"start": "2019-01", "end": None} in attrs["periods"]


def test_same_relationship_counts_once():
    """조건 블록 두 개가 같은 선을 찾아도 일수, 구간은 한 번만. element_id가 다른 줄은 계속 합친다."""
    row = {"role_ids": [], "tech_ids": [], "days": 20, "seg_starts": [date(2016, 1, 1)], "seg_ends": [date(2016, 1, 20)]}
    other = {**row, "seg_starts": [date(2017, 1, 1)], "seg_ends": [date(2017, 1, 20)]}
    same = {"type": "PRE_HIRE_SERVED", "source": "V0001", "target": "C0001", "props": row, "element_id": "5:x:1"}
    got = edges([same, same, {**same, "props": other, "element_id": "5:x:2"}], fake_run())
    assert got[0]["attrs"]["days"] == 40 and len(got[0]["attrs"]["periods"]) == 2


@pytest.mark.parametrize("props, got", [
    ({"seg_starts": [date(2019, 3, 1)], "seg_ends": []}, [{"start": "2019-03", "end": None}]),
    ({"seg_starts": [], "seg_ends": [], "start": date(2019, 3, 1), "end": date(2019, 5, 31)},
     [{"start": "2019-03", "end": "2019-05"}]),
])
def test_uneven_or_empty_segment_arrays(props, got):
    """종료 배열이 짧으면 그 구간 종료는 None. 두 배열이 다 비면 시작, 종료로 한 구간."""
    attrs = edges([rel("PRE_HIRE_SERVED", "V0001", "C0001", role_ids=[], tech_ids=[], **props)], fake_run())[0]["attrs"]
    assert attrs["periods"] == got


def test_unknown_edge_props_are_not_looked_up():
    """처음 보는 선 종류의 속성은 이름 조회에 안 넣어서, 숫자 코드가 섞여도 전체가 실패하지 않는다."""
    lookup, asked = fake_run(), []

    def run(cypher, params):
        asked.extend(params.get("ids", []))
        return lookup(cypher, params)

    got = edges([rel("SOMETHING_NEW", "P0001", "X0001", project_ids=[101]),
                 rel("PARTICIPATED_IN", "V0001", "P0001", role_ids=["R0001"], tech_ids=[])], run)
    assert asked == ["R0001"]
    assert got[0]["attrs"] == {} and got[1]["attrs"]["roles"] == [{"id": "R0001", "name": "PM"}]


def test_co_participants_with_segment_dates_only():
    """줄 시작일 없이 구간 시작일만 있어도 날짜 있는 참여로 보고 센다."""
    got = edges([rel("PARTICIPATED_IN", "V0001", "P0001", role_ids=[], tech_ids=[],
                     seg_starts=[date(2021, 2, 1)], seg_ends=[date(2021, 6, 30)])], fake_run(co={("V0001", "P0001"): 2}))
    assert got[0]["attrs"]["co_participant_count"] == 2
    got = edges([rel("PARTICIPATED_IN", "V0001", "P0001", role_ids=[], tech_ids=[],
                     start=date(2024, 1, 1), seg_ends=[date(2024, 3, 1)])], fake_run(co={("V0001", "P0001"): 4}))
    assert got[0]["attrs"]["co_participant_count"] == 4  # 줄 시작일만 있고 구간은 종료일뿐이어도 센다


def test_edge_without_end_codes_is_error():
    with pytest.raises(ValueError):
        edges([rel("WORKED_WITH", None, "V0001")], fake_run())


def test_worked_with_puts_smaller_code_first():
    """한 방향으로만 저장돼 있어서, 어느 쪽에서 찾아도 같은 선 하나가 된다."""
    props = {"shared_project_count": 2, "project_ids": ["P0002", "P0001"], "overlap_days": 30}
    got = edges([rel("WORKED_WITH", "V0145", "V0048", **props), rel("WORKED_WITH", "V0048", "V0145", **props)], fake_run())
    assert got == [{"id": "V0048-WORKED_WITH-V0145", "type": "WORKED_WITH", "source": "V0048", "target": "V0145",
                    "attrs": {"shared_project_count": 2, "overlap_days": 30,
                              "shared_projects": [{"id": "P0002", "name": "프로젝트2"}, {"id": "P0001", "name": "프로젝트1"}]}}]


def test_simple_edges_and_unknown_names():
    """이름을 못 찾은 코드는 name None. 속성 없는 선은 attrs {}. 코드가 없으면 이름 쿼리를 안 돌린다."""
    calls = []
    got = edges([rel("HAS_SKILL", "V0001", "S0001", proficiency="상", proficiency_rank=3, project_count=4, declared=True),
                 rel("IN_PROGRAM", "P0001", "B0001", order=2), rel("FOR_CLIENT", "P0001", "C0001"),
                 rel("SOMETHING_NEW", "P0001", "X0001", foo=1)], fake_run(calls=calls))
    assert [e["attrs"] for e in got] == [{"proficiency": "상", "project_count": 4, "declared": True}, {"phase": 2}, {}, {}]
    assert calls == []
    got = edges([rel("PARTICIPATED_IN", "V0001", "P0001", role_ids=["R0999"], tech_ids=[])], fake_run())
    assert got[0]["attrs"]["roles"] == [{"id": "R0999", "name": None}]


def test_subgraph_keeps_edges_with_both_ends():
    run = fake_run({"Domain": [{"id": "D0001", "name": "통신"}],
                    "Client": [{"id": "C0001", "name": "SK텔레콤", "abbr": "SKT", "domain": [{"id": "D0001", "name": "통신"}]}]})
    got = subgraph([rel("IN_DOMAIN", "C0001", "D0001"), rel("IN_DOMAIN", "C0404", "D0001")], run=run)
    assert [n["id"] for n in got["nodes"]] == ["C0001", "D0001"]
    assert [e["id"] for e in got["edges"]] == ["C0001-IN_DOMAIN-D0001"]
    assert got["nodes"][0]["attrs"] == {"display_name": "SK텔레콤", "abbr": "SKT", "domain": {"id": "D0001", "name": "통신"}}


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


def test_same_neo4j_relationship_counts_once(run_cypher):
    """근거 경로처럼 Relationship 객체로 같은 선이 두 번 와도 일수는 한 번만."""
    from cypher_conversion.run import driver
    with driver().session() as session:
        record = session.run("MATCH (p:Person)-[r:PARTICIPATED_IN]->(j:Project) WHERE r.days IS NOT NULL "
                             "WITH p, r, j ORDER BY elementId(r) LIMIT 1 RETURN p, r, j, r.days AS days").single()
        bare = session.run("MATCH ()-[r:PARTICIPATED_IN]->() WITH r LIMIT 1 RETURN r").single()
    got = edges([record["r"], record["r"]])
    assert len(got) == 1 and got[0]["attrs"]["days"] == record["days"]
    assert (got[0]["source"], got[0]["target"]) == (record["p"]["id"], record["j"]["id"])
    with pytest.raises(ValueError):  # 선만 돌려받으면 양 끝 코드가 비어 있다
        edges([bare["r"]])


def test_pre_hire_edges_on_graph(run_cypher):
    """입사 전 이력은 사람-고객사 쌍 수만큼 선이 나온다."""
    rels = run_cypher("MATCH (p:Person)-[r:PRE_HIRE_SERVED]->(c:Client) "
                      "RETURN {type: type(r), source: p.id, target: c.id, props: properties(r), element_id: elementId(r)} AS e", {})
    days = {}
    for r in rels:  # 일수가 빈 줄은 빼고 더한다. 쌍의 모든 줄이 비면 None
        found = days.setdefault((r["e"]["source"], r["e"]["target"]), [])
        if r["e"]["props"].get("days") is not None:
            found.append(r["e"]["props"]["days"])
    got = edges([r["e"] for r in rels])
    assert len(got) == len(days)
    for e in got:
        found = days[e["source"], e["target"]]
        assert e["attrs"]["days"] == (sum(found) if found else None)


def test_project_count_includes_pre_hire_on_graph(run_cypher):
    """사람 project_count는 검색의 프로젝트 수처럼 사내 프로젝트 수 + 입사 전 이력 줄 수."""
    row = run_cypher("""MATCH (p:Person) WHERE (p)-[:PRE_HIRE_SERVED]->() WITH p ORDER BY p.id LIMIT 1
                        RETURN p.id AS id, COUNT { MATCH (p)-[:PARTICIPATED_IN]->(j:Project) RETURN DISTINCT j } AS in_house,
                               COUNT { (p)-[:PRE_HIRE_SERVED]->() } AS pre""", {})[0]
    assert nodes([row["id"]])[0]["attrs"]["project_count"] == row["in_house"] + row["pre"]


def test_co_participants_on_graph(run_cypher):
    """참여 선 co_participant_count = 그 프로젝트가 project_ids에 든 WORKED_WITH 상대 수. 날짜 없는 참여는 None.
    기간 겹침을 어떻게 볼지는 WORKED_WITH를 만드는 적재 쪽 기준을 따른다."""
    rows = run_cypher("""MATCH (p:Person)-[r:PARTICIPATED_IN]->(j:Project) WITH p, r, j ORDER BY p.id, j.id LIMIT 40
        RETURN {type: type(r), source: p.id, target: j.id, props: properties(r), element_id: elementId(r)} AS e,
               CASE WHEN r.start IS NULL AND size(coalesce(r.seg_starts, [])) = 0 THEN null
                    ELSE COUNT { MATCH (p)-[w:WORKED_WITH]-(o:Person) WHERE j.id IN w.project_ids RETURN DISTINCT o } END
               AS expected""", {})
    got = {e["id"]: e["attrs"]["co_participant_count"] for e in edges([r["e"] for r in rows])}
    expected = {}
    for r in rows:  # 같은 프로젝트에 두 번 참여했으면 선 하나로 합쳐진다. 날짜 있는 줄이 하나라도 있으면 센다
        key = f"{r['e']['source']}-PARTICIPATED_IN-{r['e']['target']}"
        if expected.get(key) is None:
            expected[key] = r["expected"]
    assert got == expected
