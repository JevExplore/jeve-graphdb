"""검색 결과의 근거 경로 (이슈 #42)."""
import pytest

from cypher_conversion.build import build_cypher
from cypher_conversion.evidence import cut, empty, evidence_queries, graph
from tests.test_cypher import CASES, all_of, any_of, block, grouped, part, query, v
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


def rel(source, target, kind="PARTICIPATED_IN"):
    return {"type": kind, "source": source, "target": target, "props": {}}


def test_cut_before_formatting():
    """포매터 전에 남길 노드를 정한다. 결과 인물이 먼저, 그다음 선이 나온 순서. 양 끝이 다 남은 선만."""
    rels = [rel("V1", "P1"), rel("V2", "P2"), rel("P2", "C1", "FOR_CLIENT")]
    assert cut(["V1", "V2"], rels, limit=5) == (["V1", "V2", "P1", "P2", "C1"], rels, False)
    kept, kept_rels, truncated = cut(["V1", "V2"], rels, limit=3)
    assert kept == ["V1", "V2", "P1"] and kept_rels == [rels[0]] and truncated is True


def test_participation_shows_project_surroundings():
    cyphers, _ = evidence_queries(query(part(client=any_of(v(SKT)))), ["V0001"])
    assert len(cyphers) == 1 and "FOR_CLIENT|IN_DOMAIN|IN_PROGRAM" in cyphers[0]


JAVA, PYTHON = "S0036", "S0037"
# (Java, Python 둘 다 보유) 또는 SKT 3번 이상. 한쪽으로만 답이 된 사람은 다른 쪽에 일부만 맞는 이력이 있을 수 있다
EITHER = query(grouped(1, block("has_skill", tech=all_of(v(JAVA), v(PYTHON)))),
               grouped(1, part(client=any_of(v(SKT)), min_count=3)))


def test_or_group_paths_check_whole_block():
    """"또는" 묶음 블록의 근거는 그 블록 전체 조건에 맞는 사람만 찾는다 (#142). 묶음 밖 블록은 답인 사람이 이미 다 맞는다."""
    cyphers, _ = evidence_queries(query(part(role=any_of(v("R0001"))), *EITHER["blocks"]), ["V0001"])
    assert not cyphers[0].startswith("MATCH (p:Person) WHERE")
    assert all(c.startswith("MATCH (p:Person) WHERE p.id IN $ids AND (") for c in cyphers[1:])


def test_counted_participation_adds_pre_hire():
    """기간, 횟수를 셀 때는 입사 전 이력도 세므로 근거에 넣는다."""
    cyphers, _ = evidence_queries(query(part(client=any_of(v(SKT)), min_years=3)), ["V0001"])
    assert len(cyphers) == 2 and "PRE_HIRE_SERVED" in cyphers[1]


def test_compare_shows_both_sides():
    """비교 블록은 left, right 쪽마다 사내 이력과 입사 전 이력을 그린다 (둘 다 비교에 들어가서)."""
    cyphers, _ = evidence_queries(CASES["비교: PM 프로젝트가 PL보다 많은 (T08)"], ["V0001"])
    assert len(cyphers) == 4 and ["PRE_HIRE_SERVED" in c for c in cyphers] == [False, True, False, True]
    sides = [c for c in cyphers if "PARTICIPATED_IN" in c]
    assert "R0001" not in str(sides)  # 코드는 파라미터로
    assert not any("r.start <= date($today)" in c for c in cyphers)  # count는 예정 이력도 센다
    cyphers, _ = evidence_queries(CASES["비교: 사업끼리 (입사 전 없음)"], ["V0001"])
    assert len(cyphers) == 2 and not any("PRE_HIRE_SERVED" in c for c in cyphers)  # 사업 조건은 입사 전 이력에 없다
    cyphers, _ = evidence_queries(CASES["비교: 통신 기간이 금융보다 긴 (T23, 입사 전 포함)"], ["V0001"])
    assert len(cyphers) == 4 and all("r.start <= date($today)" in c for c in cyphers)  # days는 기간 합에 든 줄만


def lines_only(cyphers):
    """이력 선 경로만. 기술 조건이면 붙는 보유 선 쿼리(#179)는 뺀다."""
    return [c for c in cyphers if "HAS_SKILL" not in c]


def test_ranking_anchor_shows_pre_hire_history():
    """순위의 기준 참여 블록은 입사 전 이력도 재고 그것만으로 후보가 되니 근거에 넣는다 (#150). 일반 검색은 사내 이력만."""
    cyphers = lines_only(evidence_queries(CASES["입사 전에만 쓴 기술도 순위 후보"], ["V0001"])[0])
    assert len(cyphers) == 2 and "PRE_HIRE_SERVED" in cyphers[1]
    cyphers = lines_only(evidence_queries(CASES["일반 검색은 사내 이력만"], ["V0001"])[0])
    assert len(cyphers) == 1
    cyphers, _ = evidence_queries(CASES["협업 횟수 순위의 참여 블록은 사내 이력만"], ["V0001"])
    assert not any("PRE_HIRE_SERVED" in c for c in cyphers)


def test_days_ranking_shows_only_started_pre_hire():
    """기간 순위 근거의 입사 전 이력은 기간 합에 든 줄만. 사내 이력은 지금처럼 다 그린다. 횟수 순위는 다 센다."""
    started = "r.start <= date($today)"
    cyphers, values = evidence_queries(CASES["입사 전에만 쓴 기술도 순위 후보"], ["V0001"])
    cyphers = lines_only(cyphers)
    assert started not in cyphers[0] and started in cyphers[1] and "today" in values
    cyphers = lines_only(evidence_queries(query(part(tech=all_of(v("S0096"))), shape="top_n", n=3), ["V0001"])[0])
    assert len(cyphers) == 2 and not any(started in c for c in cyphers)
    # 최소 횟수가 있으면 시작 안 한 입사 전 이력도 횟수에 들어가 근거에 다 그린다
    q = query(part(tech=all_of(v("S0096")), min_count=3), shape="top_n", n=3, by="days")
    cyphers = lines_only(evidence_queries(q, ["V0001"])[0])
    assert len(cyphers) == 2 and not any(started in c for c in cyphers)


def test_worked_with_place_adds_shared_project_paths():
    """같이 일한 곳이 있으면(#144) 함께 일함 선에 더해 그 곳에서 같이 한 프로젝트로 가는 두 사람의 참여 선을 그린다."""
    cyphers, _ = evidence_queries(CASES["함께 일함"], ["V0002"])
    assert len(cyphers) == 1
    cyphers, _ = evidence_queries(CASES["함께 일함 + 고객사 (하이닉스에서 같이)"], ["V0002"])
    assert len(cyphers) == 2 and "pj.id IN w.project_ids" in cyphers[1]
    assert "(p)-[r:PARTICIPATED_IN]->(pj:Project)<-[r2:PARTICIPATED_IN]-(o)" in cyphers[1]
    assert "r.start <= r.end AND r2.start <= r2.end AND r.start <= r2.end AND r2.start <= r.end" in cyphers[1]  # 기간이 겹친 선끼리만 (#161)


SPRING_BOOT = "S0042"


def skill_queries(q):
    cyphers, params = evidence_queries(q, ["V0001"])
    return [c for c in cyphers if "HAS_SKILL" in c], params


def test_tech_history_adds_used_skill():
    """"Spring Boot 해본"은 참여 선에 더해 그 선에서 쓴 기술의 보유 선을 그린다 (#179). 코드는 파라미터로."""
    found, params = skill_queries(query(part(tech=any_of(v(SPRING_BOOT)))))
    assert len(found) == 1 and "PARTICIPATED_IN" in found[0] and "UNWIND r.tech_ids" in found[0]
    assert SPRING_BOOT not in found[0] and [SPRING_BOOT] in params.values()
    assert skill_queries(query(part(client=any_of(v(SKT)))))[0] == []  # 기술 조건이 없으면 안 그린다
    assert skill_queries(query({**part(tech=any_of(v(SPRING_BOOT))), "negate": True}))[0] == []  # 안 해본 기술도 안 그린다


def test_tech_on_other_history_blocks_adds_used_skill():
    """입사 전 이력, 비교 양쪽, 같이 일한 곳의 기술도 그 이력 선에서 쓴 기술의 보유 선을 그린다."""
    found, _ = skill_queries(CASES["입사 전 기술 + 기간"])
    assert len(found) == 1 and "PRE_HIRE_SERVED" in found[0] and "r.start <= date(" in found[0]  # 기간 조건도 그대로
    found, _ = skill_queries(CASES["비교: Python 프로젝트가 Java보다 많은 (T09)"])
    assert len(found) == 4 and ["PRE_HIRE_SERVED" in c for c in found] == [False, True, False, True]
    found, _ = skill_queries(query(block("worked_with", person=v("V0001"), tech=any_of(v(JAVA)))))
    assert len(found) == 1 and "pj.id IN w.project_ids" in found[0] and "r2.start <= r.end" in found[0]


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


def test_or_branch_paths_only_from_met_block(run_cypher):
    """한쪽 블록으로만 답이 된 사람에게 다른 쪽 블록의 일부만 맞는 이력(기술 하나, 횟수 미달)을 근거로 그리지 않는다."""
    ids = answer_ids(run_cypher, None, EITHER)
    skill_ok, skt_ok = ({r["person_id"] for r in run_cypher(*build_cypher(query(b)))} for b in EITHER["blocks"])
    assert set(ids) - skill_ok and set(ids) - skt_ok  # 양쪽 모두 한쪽으로만 답이 된 사람이 있어야 확인이 된다
    got = graph(EITHER, ids)
    types = {e["id"]: e["type"] for e in got["edges"]}
    for person, found in got["paths"].items():
        kinds = {types[i] for i in found}
        assert "HAS_SKILL" not in kinds or person in skill_ok
        assert not kinds & {"PARTICIPATED_IN", "PRE_HIRE_SERVED"} or person in skt_ok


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


def test_one_base_date_per_call(run_cypher, monkeypatch):
    """today를 안 넘겨도 기간 조건과 경력 연수가 같은 날을 본다 (호출 중에 날짜가 바뀌어도)."""
    from cypher_conversion import evidence
    seen = []
    real = evidence.evidence_queries
    monkeypatch.setattr(evidence, "evidence_queries", lambda q, i, today=None: seen.append(today) or real(q, i, today))
    monkeypatch.setattr(evidence, "subgraph", lambda rels, ids, today=None, run=None: seen.append(today) or
                        {"nodes": [], "edges": []})
    graph(query(part(client=any_of(v(SKT)), period={"kind": "recent_years", "value": 3})), ["V0001"])
    assert len(seen) == 2 and seen[0] is not None and seen[0] == seen[1]


def test_compare_paths_from_both_sides(run_cypher):
    """PL 기간이 개발자보다 긴 사람: 모두 PL 이력이 근거에 있고, 개발자 이력이 있는 사람은 그것도 같이 나온다."""
    name = "비교: PL 기간이 개발자보다 긴 (T10)"
    ids = answer_ids(run_cypher, name)[:10]  # 많으면 노드 500개에서 잘려 뒷사람 경로가 빈다
    got = graph(CASES[name], ids)
    assert not got["truncated"]
    roles = {e["id"]: {r["id"] for r in e["attrs"].get("roles", [])} for e in got["edges"]}
    found = {person: set().union(*(roles[i] for i in edges)) for person, edges in got["paths"].items()}
    assert all("R0003" in codes for codes in found.values())
    assert any("R0013" in codes for codes in found.values())


def test_worked_with_place_paths_only_there(run_cypher):
    """하이닉스에서 같이 일한 사람: 근거의 프로젝트는 모두 하이닉스 프로젝트이고, 사람마다 그 프로젝트 참여 선이 있다."""
    name = "함께 일함 + 고객사 (하이닉스에서 같이)"
    ids = answer_ids(run_cypher, name)[:10]
    assert ids
    got = graph(CASES[name], ids)
    hynix = {e["source"] for e in got["edges"] if e["type"] == "FOR_CLIENT" and e["target"] == "C0007"}
    joined = [e for e in got["edges"] if e["type"] == "PARTICIPATED_IN"]
    assert joined and all(e["target"] in hynix for e in joined)
    assert all(any(i.startswith(f"{p}-PARTICIPATED_IN-") for i in got["paths"][p]) for p in ids)


def drawn_skills(got):
    """사람마다 경로에 든 보유 선의 기술 코드."""
    types = {e["id"]: e for e in got["edges"]}
    return {person: {types[i]["target"] for i in found if types[i]["type"] == "HAS_SKILL"}
            for person, found in got["paths"].items()}


def test_tech_history_paths_reach_skill(run_cypher):
    """Spring Boot 해본 사람: 보유 선이 있는 사람은 모두 Spring Boot 노드까지 이어지고, 다른 기술은 안 그린다 (#179)."""
    q = query(part(tech=any_of(v(SPRING_BOOT))))
    ids = answer_ids(run_cypher, None, q)
    owners = {r["id"] for r in run_cypher(
        "MATCH (p:Person)-[:HAS_SKILL]->(:Skill {id: $s}) WHERE p.id IN $ids RETURN p.id AS id", {"s": SPRING_BOOT, "ids": ids})}
    assert owners
    got = graph(q, ids)
    assert drawn_skills(got) == {p: {SPRING_BOOT} if p in owners else set() for p in ids}


def test_any_tech_draws_only_used_skill(run_cypher):
    """"Java나 Python 해본": 그려진 보유 선의 기술은 그 사람의 근거 참여 선에서 쓴 기술이다 (보유만 한 쪽은 안 그림)."""
    q = query(part(tech=any_of(v(JAVA), v(PYTHON))))
    ids = answer_ids(run_cypher, None, q)[:30]
    got = graph(q, ids)
    edges = {e["id"]: e for e in got["edges"]}
    skills = drawn_skills(got)
    assert any(skills.values())
    for person, found in got["paths"].items():
        used = {t["id"] for i in found if edges[i]["type"] == "PARTICIPATED_IN" for t in edges[i]["attrs"]["techs"]}
        assert skills[person] <= used & {JAVA, PYTHON}
