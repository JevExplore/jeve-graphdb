"""검색 결과의 근거 경로 (이슈 #42)."""
import pytest

from cypher_conversion.build import build_cypher
from cypher_conversion.evidence import cut, empty, evidence_queries, graph
from tests.test_cypher import CASES, any_of, block, part, query, v
from text2cypher.guard import check_cypher
from text2cypher.result import SHOW_ROWS

SKT = "C0001"


@pytest.mark.parametrize("name", CASES)
def test_queries_are_read_only_with_params(name):
    """근거 쿼리도 안전장치를 통과한다 (읽기만, 코드는 파라미터로)."""
    cyphers, params = evidence_queries(CASES[name], ["V0001"])
    for cypher in cyphers:
        assert "$ids" in cypher
        check_cypher(cypher, params)


def test_person_and_hire_blocks_have_no_path():
    cyphers, _ = evidence_queries(query(block("person", person=v("V0001")), block("hire_period", min_years=3)), ["V0001"])
    assert cyphers == []


def test_negate_block_has_no_path():
    """"SKT는 안 해 본 사람"은 없다는 게 근거라 그릴 경로가 없다."""
    cyphers, _ = evidence_queries(query({**part(client=any_of(v(SKT))), "negate": True}), ["V0001"])
    assert cyphers == []


@pytest.mark.parametrize("shape, extra", [("count", {}), ("group_count", {"by": "role"}),
                                          ("aggregate", {"func": "avg", "field": "days"})])
def test_number_answers_have_no_graph(shape, extra):
    """숫자로 답하면 그릴 사람이 없어 빈 그래프 (서버 명세 2-3절)."""
    assert graph(query(part(client=any_of(v(SKT))), shape=shape, **extra), ["V0001"]) == empty()


def edge(source, target, kind="IN_DOMAIN"):
    return {"id": f"{source}-{kind}-{target}", "type": kind, "source": source, "target": target, "attrs": {}}


def test_cut_keeps_result_people_and_whole_edges():
    """노드가 넘치면 앞(결과 인물)부터 남기고, 양 끝이 남은 선과 그 선의 경로만 둔다."""
    got = {"nodes": [{"id": i} for i in ("V1", "V2", "P1", "P2")],
           "edges": [edge("V1", "P1", "PARTICIPATED_IN"), edge("V2", "P2", "PARTICIPATED_IN")],
           "paths": {"V1": ["V1-PARTICIPATED_IN-P1"], "V2": ["V2-PARTICIPATED_IN-P2"]}}
    assert cut(got, limit=4)["truncated"] is False
    small = cut(got, limit=3)
    assert [n["id"] for n in small["nodes"]] == ["V1", "V2", "P1"] and small["truncated"] is True
    assert [e["id"] for e in small["edges"]] == ["V1-PARTICIPATED_IN-P1"]
    assert small["paths"] == {"V1": ["V1-PARTICIPATED_IN-P1"], "V2": []}


def test_participation_shows_project_surroundings():
    cyphers, _ = evidence_queries(query(part(client=any_of(v(SKT)))), ["V0001"])
    assert len(cyphers) == 1 and "FOR_CLIENT|IN_DOMAIN|IN_PROGRAM" in cyphers[0]


def test_counted_participation_adds_pre_hire():
    """기간, 횟수를 셀 때는 입사 전 이력도 세므로 근거에 넣는다."""
    cyphers, _ = evidence_queries(query(part(client=any_of(v(SKT)), min_years=3)), ["V0001"])
    assert len(cyphers) == 2 and "PRE_HIRE_SERVED" in cyphers[1]


# ---------------------------------------------------------------- Neo4j에서 실행

@pytest.fixture(scope="module")
def run_cypher():
    try:
        from cypher_conversion import run
        run.run_cypher("RETURN 1", {})
    except Exception as e:  # 접속 정보 없음, 서버 꺼짐
        pytest.skip(f"Neo4j에 접속할 수 없어 건너뜀: {type(e).__name__}")
    return run.run_cypher


@pytest.mark.parametrize("name", [n for n in CASES if CASES[n]["answer_shape"]["type"] in ("find", "top_n")])
def test_queries_run_for_answers(run_cypher, name):
    ids = answer_ids(run_cypher, name)
    cyphers, params = evidence_queries(CASES[name], ids)
    for cypher in cyphers:
        run_cypher(cypher, params)


def answer_ids(run_cypher, name, q=None):
    return [r["person_id"] for r in run_cypher(*build_cypher(q or CASES[name]))][:100]


@pytest.mark.parametrize("name", ["고객사", "보유 기술 둘 다 중 이상", "함께 일함", "사업 전 단계 (프로젝트 3개)", "입사 전 고객사"])
def test_graph_nodes_and_edges(run_cypher, name):
    ids = answer_ids(run_cypher, name)
    got = graph(CASES[name], ids)
    by_id = {n["id"]: n for n in got["nodes"]}
    assert set(ids) <= set(by_id)  # 답인 사람은 모두 노드에 있다
    assert all(e["source"] in by_id and e["target"] in by_id for e in got["edges"])
    edge_ids = [e["id"] for e in got["edges"]]
    assert len(set(edge_ids)) == len(edge_ids)
    assert set(got["paths"]) == set(ids[:SHOW_ROWS])  # 경로는 결과 인물마다
    assert all(i in set(edge_ids) for found in got["paths"].values() for i in found)
    assert all({"id", "kind", "name", "attrs"} <= set(n) for n in got["nodes"])


def test_client_block_reaches_client(run_cypher):
    """SKT 참여 블록이면 참여 선은 SKT 프로젝트로만 가고, 답인 사람 모두 SKT 고객사까지 이어진다."""
    ids = answer_ids(run_cypher, "고객사")
    got = graph(CASES["고객사"], ids)
    skt_projects = {e["source"] for e in got["edges"] if e["type"] == "FOR_CLIENT" and e["target"] == SKT}
    joined = [e for e in got["edges"] if e["type"] == "PARTICIPATED_IN"]
    assert all(e["target"] in skt_projects for e in joined)
    assert {e["source"] for e in joined} == set(ids)
    for person in ids:  # 사람마다 자기 참여 선이 경로에 있다
        assert any(i.startswith(f"{person}-PARTICIPATED_IN-") for i in got["paths"][person])


def test_person_only_block_gives_person_nodes(run_cypher):
    got = graph(query(block("person", person=v("V0001"))), ["V0001"])
    assert [n["id"] for n in got["nodes"]] == ["V0001"] and got["nodes"][0]["kind"] == "person"
    assert got["edges"] == [] and got["paths"] == {"V0001": []} and got["truncated"] is False


def test_only_shown_people(run_cypher):
    """화면에 넘기는 100명까지만 그린다."""
    everyone = [r["id"] for r in run_cypher("MATCH (p:Person) RETURN p.id AS id ORDER BY id", {})]
    assert len(everyone) > SHOW_ROWS
    got = graph(query(part(client=any_of(v(SKT)))), everyone)
    people = {n["id"] for n in got["nodes"] if n["kind"] == "person"}
    assert people == set(everyone[:SHOW_ROWS])


def test_program_paths_only_fully_done(run_cypher):
    """사업 코드가 여럿이면 그 사람이 전 단계를 다 한 사업만 근거로 그린다."""
    from cypher_conversion.run import driver
    programs = [r["id"] for r in run_cypher("MATCH (g:Program) RETURN g.id AS id ORDER BY id", {})]
    q = query(block("program_all_stages", program=v(*programs)))
    cyphers, params = evidence_queries(q, answer_ids(run_cypher, None, q))
    # 그래프로 합치기 전 경로 하나하나에서 (사람, 사업)을 읽는다. 합친 뒤에는 프로젝트를 같이 쓰는 사업끼리 섞일 수 있다
    with driver().session(default_access_mode="READ") as session:
        records = list(session.run(cyphers[0], params))
    drawn = {(path.nodes[0]["id"], path.nodes[-1]["id"]) for record in records for path in record["paths"]}
    assert drawn
    undone = run_cypher("""UNWIND $pairs AS pair
        MATCH (stage:Project)-[:IN_PROGRAM]->(:Program {id: pair[1]})
        WHERE NOT (:Person {id: pair[0]})-[:PARTICIPATED_IN]->(stage)
        RETURN count(*) AS n""", {"pairs": [list(x) for x in drawn]})
    assert undone[0]["n"] == 0


def test_worked_with_paths_use_formatted_edge_ids(run_cypher):
    """함께 일함 선은 저장 방향과 상관없이 코드 작은 사람이 앞인 id로 경로에 들어간다."""
    ids = answer_ids(run_cypher, "함께 일함")
    got = graph(CASES["함께 일함"], ids)
    worked = [i for found in got["paths"].values() for i in found if "-WORKED_WITH-" in i]
    assert worked and all(i.split("-WORKED_WITH-")[0] < i.split("-WORKED_WITH-")[1] for i in worked)
