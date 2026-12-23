"""Text2Cypher 실행 안전장치 (이슈 #23).

- Neo4j 없이: 막아야 할 쿼리는 막고, 통과해야 할 쿼리는 통과하는지 본다.
  통과 예시에는 블록 변환(#6)이 만드는 쿼리 전부와 #16 평가 질문을 푸는 모양의 쿼리가 들어간다.
- Neo4j가 있으면: 결과 수 상한에서 잘리는지 본다.
"""
import pytest

from cypher_conversion.build import build_cypher
from tests.test_cypher import CASES
from text2cypher.guard import CypherRejected, check_cypher, run_checked

# #16 평가 질문을 LLM이 풀었을 때 나올 법한 쿼리. 코드는 모두 파라미터로 받는다
GOOD = {
    "두 다리 건너 같이 일한 사람 (PATH)": (
        "MATCH (x:Person) WHERE x.id IN $people "
        "MATCH (x)-[:WORKED_WITH]-(:Person)-[:WORKED_WITH]-(o:Person) WHERE o <> x RETURN DISTINCT o.id AS id",
        {"people": ["V0152"]}),
    "끝나고 바로 넘어간 사람 (ORDER)": (
        "MATCH (p:Person)-[a:PARTICIPATED_IN]->(:Project)-[:IN_PROGRAM]->(g:Program) "
        "WHERE g.id IN $first AND a.end IS NOT NULL "
        "CALL (p, a) { MATCH (p)-[b:PARTICIPATED_IN]->(:Project) WHERE b.start > a.end "
        "RETURN min(b.start) AS next } "
        "MATCH (p)-[c:PARTICIPATED_IN]->(:Project)-[:IN_PROGRAM]->(h:Program) WHERE h.id IN $second AND c.start = next "
        "RETURN DISTINCT p.id AS id",
        {"first": ["B0011"], "second": ["B0012"]}),
    "기간 비교 (COMPARE)": (
        "MATCH (p:Person) "
        "WITH p, COUNT { (p)-[r:PARTICIPATED_IN]->() WHERE any(t IN r.role_ids WHERE t IN $more) } AS a, "
        "COUNT { (p)-[r:PARTICIPATED_IN]->() WHERE any(t IN r.role_ids WHERE t IN $less) } AS b "
        "WHERE a > b AND b >= 1 RETURN p.id AS id",
        {"more": ["R0001"], "less": ["R0003"]}),
    "중앙값 (AGG)": (
        "MATCH (:Person)-[r:PARTICIPATED_IN]->(:Project)-[:FOR_CLIENT]->(c:Client) WHERE r.start IS NOT NULL "
        "WITH c, percentileCont(duration.inDays(r.start, coalesce(r.end, $today)).days + 1, 0.5) AS m "
        "RETURN c.id AS id ORDER BY m DESC LIMIT 1",
        {"today": "2026-12-01"}),
    "문자열 값과 날짜 리터럴은 허용": (
        "MATCH (p:Person)-[r:PARTICIPATED_IN]->() WHERE r.period_end_type = 'planned' "
        "AND r.end > date('2026-12-01') RETURN DISTINCT p.id AS id",
        {}),
    "속성 이름과 이름 일부에 키워드가 들어가도 허용": (
        "MATCH (p:Person)-[r:HAS_SKILL]->(s:Skill) WHERE s.name STARTS WITH 'Data' "
        "WITH p, s, r.project_count AS created_count RETURN p.id AS id, created_count, s.category AS settings",
        {}),
    "문자열 안의 키워드는 허용": (
        "MATCH (s:Skill) WHERE s.name = 'DELETE SET MERGE' RETURN s.id AS id",
        {}),
    "주석 안의 키워드는 허용": (
        "// 결과를 바꾸지 않는다: CREATE, DELETE\nMATCH (p:Person) RETURN p.id AS id",
        {}),
    "명령과 같은 단어를 별칭으로": (
        "MATCH (p:Person)-[r:PARTICIPATED_IN]->() WITH p, min(r.start) AS start, max(r.end) AS stop "
        "RETURN p.id AS id, start, stop, count(*) AS show, count(*) AS load",
        {}),
    "명령과 같은 단어를 맵 키로": ("RETURN {start: 1, use: 2, show: 3} AS m", {}),
    "공백 없는 CALL 서브쿼리": ("MATCH (p:Person) CALL{ WITH p RETURN p.id AS x } RETURN x", {}),
    "공백 여러 칸 CALL 서브쿼리": ("MATCH (p:Person) CALL  { WITH p RETURN p.id AS x } RETURN x", {}),
    "줄바꿈 들여쓴 CALL 서브쿼리": ("MATCH (p:Person)\nCALL\n    { WITH p RETURN p.id AS x }\nRETURN x", {}),
    "공백 여러 칸 CALL (p) 서브쿼리": ("MATCH (p:Person) CALL  (p) { RETURN p.id AS x } RETURN x", {}),
    "문자열 안의 // 와 /* 는 주석이 아님": (
        "MATCH (c:Client) WHERE c.homepage = 'http://x.com/*a' OR c.name = \"a//b\" RETURN c.id AS id",
        {}),
    "백틱 별칭과 속성 이름은 허용": (
        "MATCH (`p`:Person) RETURN `p`.name AS `이름`, `p`.`apoc` AS x",
        {}),
    "문자열 안의 apoc 문구는 허용": (
        "MATCH (s:Skill) WHERE s.name = 'apoc.cypher.runFirstColumnSingle()' RETURN s.id AS id",
        {}),
    "변수명이 db 또는 gds인 속성 조회는 허용": (
        "MATCH (db:Person) WITH db AS gds RETURN gds.id AS person_id, gds.name AS person_name",
        {}),
    "변수명이 db인 속성 조회는 허용": (
        "MATCH (db:Person) RETURN db.id AS person_id, db.name AS person_name",
        {}),
}

BAD = {
    "CREATE": ("CREATE (:Person {id: $id})", {"id": "x"}),
    "INSERT": ("INSERT (:Person {id: $id})", {"id": "x"}),
    "MATCH 뒤 INSERT": ("MATCH (p:Person) WHERE p.id IN $ids INSERT (p)-[:KNOWS]->(:Person)", {"ids": ["V0001"]}),
    "MERGE": ("MERGE (p:Person {id: $id}) RETURN p", {"id": "x"}),
    "SET": ("MATCH (p:Person) WHERE p.id IN $ids SET p.name = 'x'", {"ids": ["V0001"]}),
    "소문자 set": ("match (p:Person) where p.id in $ids set p.flag = true", {"ids": ["V0001"]}),
    "DELETE": ("MATCH (p:Person) WHERE p.id IN $ids DETACH DELETE p", {"ids": ["V0001"]}),
    "REMOVE": ("MATCH (p:Person) WHERE p.id IN $ids REMOVE p.name", {"ids": ["V0001"]}),
    "FOREACH": ("MATCH (p:Person) FOREACH (x IN [1] | SET p.n = x)", {}),
    "LOAD CSV": ("LOAD CSV FROM 'file:///x.csv' AS row RETURN row", {}),
    # Neo4j는 CR에서도 한 줄 주석을 끝낸다. LF만 보면 CR 뒤 절이 주석으로 보여 검사에서 빠짐
    "CR 뒤 LOAD CSV": ("MATCH (p:Person) RETURN p.id AS person_id // x\rLOAD CSV FROM 'https://x/y.csv' AS r RETURN r", {}),
    "CR 뒤 apoc 함수": ("RETURN 1 AS x // x\rRETURN apoc.cypher.runFirstColumnSingle('MATCH (n) RETURN n', {}) AS y", {}),
    "DROP": ("DROP INDEX person_id", {}),
    "프로시저 호출": ("CALL db.labels() YIELD label RETURN label", {}),
    "줄바꿈 뒤 프로시저 호출": ("CALL\n    db.labels() YIELD label RETURN label", {}),
    "apoc 호출": ("CALL apoc.periodic.iterate('MATCH (n) RETURN n', 'DETACH DELETE n', {})", {}),
    "RETURN apoc 함수 호출": ("RETURN apoc.cypher.runFirstColumnSingle('MATCH (n) RETURN n', {}) AS x", {}),
    "백틱 apoc 네임스페이스 우회": ("RETURN `apoc`.cypher.runFirstColumnSingle('MATCH (n) RETURN n', {}) AS x", {}),
    "백틱 다중 세그먼트 apoc 우회": ("RETURN `apoc`.`cypher`.`runFirstColumnSingle`('MATCH (n) RETURN n', {}) AS x", {}),
    "백틱 전체 이름 apoc 우회": ("RETURN `apoc.cypher.runFirstColumnSingle`('MATCH (n) RETURN n', {}) AS x", {}),
    "백틱과 주석 사이 apoc 우회": ("RETURN `apoc` /* c */ .cypher.runFirstColumnSingle('MATCH (n) RETURN n', {}) AS x", {}),
    "백틱 db 네임스페이스 우회": ("RETURN `db`.labels() AS x", {}),
    "백틱 dbms 네임스페이스 우회": ("RETURN `dbms`.info() AS x", {}),
    "백틱 gds 네임스페이스 우회": ("RETURN `gds`.version() AS x", {}),
    "관리 명령": ("SHOW USERS", {}),
    "다른 DB로 바꾸기": ("USE system MATCH (n) RETURN n", {}),
    "트랜잭션 나눠 실행": ("MATCH (p:Person) CALL (p) { RETURN p.id AS x } IN TRANSACTIONS RETURN x", {}),
    "쿼리 두 개": ("MATCH (p:Person) RETURN p.id; MATCH (n) DETACH DELETE n", {}),
    "코드를 문장에 직접 씀": ("MATCH (p:Person) WHERE p.id = 'V0152' RETURN p.id", {}),
    "코드 목록을 문장에 직접 씀": ("MATCH (s:Skill) WHERE s.id IN ['S0036', 'S0037'] RETURN s.id", {}),
    "넘겨받지 않은 파라미터": ("MATCH (p:Person) WHERE p.id IN $people RETURN p.id", {}),
    "빈 쿼리": ("  ", {}),
    "DB 끄기": ("STOP DATABASE neo4j", {}),
    "주석 뒤 맨 앞의 명령": ("// 사용자 목록\n  show users", {}),
    "소문자 코드": ("MATCH (p:Person) WHERE p.id = 'v0152' RETURN p.id", {}),
    "공백 붙인 코드": ("MATCH (p:Person) WHERE p.id = ' V0152 ' RETURN p.id", {}),
    "문자열 안 // 뒤에 숨긴 SET": ("MATCH (n) WHERE n.u = 'http://x' SET n.a = 1 RETURN n", {}),
    "문자열 안 // 뒤에 숨긴 코드": ("MATCH (n) WHERE n.u = 'http://x' AND n.id = 'V0152' RETURN n", {}),
    "문자열 안 /* 뒤에 숨긴 DELETE": ("MATCH (n) WHERE n.u = '/*' DETACH DELETE n RETURN '*/'", {}),
}


@pytest.mark.parametrize("name", GOOD)
def test_good_query_passes(name):
    check_cypher(*GOOD[name])


@pytest.mark.parametrize("name", CASES)
def test_block_conversion_queries_pass(name):
    """블록 변환이 만드는 쿼리는 모두 통과한다 (CALL 서브쿼리, COLLECT, COUNT, EXISTS 포함)."""
    check_cypher(*build_cypher(CASES[name]))


@pytest.mark.parametrize("name", BAD)
def test_bad_query_rejected(name):
    with pytest.raises(CypherRejected):
        check_cypher(*BAD[name])


def test_rejected_is_value_error():
    """블록 변환의 입력 검사와 같이 ValueError로 잡을 수 있다."""
    assert issubclass(CypherRejected, ValueError)


# ---------------------------------------------------------------- Neo4j에서 실행

@pytest.fixture(scope="module")
def neo4j():
    try:
        from cypher_conversion import run
        run.run_cypher("RETURN 1", {})
    except Exception as e:  # 접속 정보 없음, 서버 꺼짐
        pytest.skip(f"Neo4j에 접속할 수 없어 건너뜀: {type(e).__name__}")


def test_rows_cut_at_limit(neo4j):
    rows, cut = run_checked("MATCH (p:Person) RETURN p.id AS id ORDER BY id", {}, max_rows=5)
    assert len(rows) == 5 and cut


def test_rows_not_cut_under_limit(neo4j):
    rows, cut = run_checked("MATCH (p:Person) WHERE p.id IN $ids RETURN p.id AS id", {"ids": ["V0001", "V0002"]})
    assert len(rows) == 2 and not cut


def test_rejected_before_sending(neo4j):
    with pytest.raises(CypherRejected):
        run_checked("MATCH (p:Person) SET p.flag = true", {})


def test_heavy_query_stops_at_timeout(neo4j):
    """같이 일한 사람을 네 다리 건너는 무거운 쿼리는 시간 제한에 걸려 멈춘다. 세 다리는 가상 데이터에서 제시간에 끝날 수 있다."""
    from neo4j.exceptions import ClientError
    heavy = ("MATCH (a:Person)-[:WORKED_WITH]-(b)-[:WORKED_WITH]-(c)-[:WORKED_WITH]-(d)-[:WORKED_WITH]-(e) "
             "RETURN count(DISTINCT [a.id, e.id]) AS n")
    with pytest.raises(ClientError):
        run_checked(heavy, {})
