"""가상 데이터 생성기 (#196). 만든 표가 실제 적재 규칙에 맞는지 Neo4j 없이 본다."""
from collections import Counter

import pytest

from graph_load import load, rules
from graph_load.rds import read_csv_dir
from query_normalization import data
from tests import reference
from tests.fixtures import synthetic
from tests.test_cypher import AS_OF, CASES


@pytest.fixture(scope="module")
def tables(tmp_path_factory):
    return read_csv_dir(synthetic.build(tmp_path_factory.mktemp("synthetic")) / "rds")  # 칸, 헤더가 TABLES와 다르면 여기서 멈춘다


def test_same_seed_same_data(tables, tmp_path):
    again = read_csv_dir(synthetic.build(tmp_path) / "rds")
    assert load.meta(again, "2026-12-01") == load.meta(tables, "2026-12-01")


@pytest.mark.parametrize("original", ["n_data/n_nor/V0001.json", "rds/person.csv"])
def test_build_keeps_files_it_did_not_make(tmp_path, original):
    """원본이 든 폴더면 아무것도 쓰지 않고 멈춘다."""
    kept = tmp_path / original
    kept.parent.mkdir(parents=True)
    kept.write_text("원본", encoding="utf-8")
    with pytest.raises(SystemExit, match="가상 데이터가 아닌 파일"):
        synthetic.build(tmp_path)
    assert [f for f in tmp_path.rglob("*") if f.is_file()] == [kept] and kept.read_text(encoding="utf-8") == "원본"


def test_build_can_be_repeated(tmp_path):
    synthetic.build(tmp_path)
    changed = tmp_path / "n_data/n_nor/V0001.json"
    before = changed.read_text(encoding="utf-8")
    changed.write_text("", encoding="utf-8")
    synthetic.build(tmp_path)
    assert changed.read_text(encoding="utf-8") == before


def test_graph_can_be_loaded(tables):
    graph = rules.build(tables)
    assert rules.missing_ends(graph) == []
    kinds = Counter(e["type"] for e in graph["edges"])
    assert set(kinds) == set(rules.RELS)
    # Neo4j 테스트가 요구하는 크기 (화면 100명, 결과 500줄에서 자르는지 본다)
    assert len(tables["person"]) > 100 and kinds["PARTICIPATED_IN"] > 500


def test_has_irregular_lines(tables):
    """날짜 없는 참여, 종료일 없는 참여, 예정 종료, 고객사 없는 입사 전 이력, 구간이 나뉜 참여가 들어 있다."""
    lines = tables["participation"]
    assert any(not p["period_start"] and p["duration_months"] for p in lines)
    assert any(p["period_start"] and not p["period_end"] for p in lines)
    assert any(p["period_end_type"] == "planned" for p in lines)
    assert any(p["pre_hire"] == "t" and not p["client_id"] for p in lines)
    assert any(s["segment_no"] == "2" for s in tables["participation_segment"])


def test_every_case_has_an_answer(tmp_path, monkeypatch):
    """test_same_as_reference가 빈 결과끼리 비교하지 않게, 모든 조건에 맞는 사람이 있다."""
    folder = synthetic.build(tmp_path) / "n_data"
    monkeypatch.setattr(data, "data_dir", lambda: folder)
    monkeypatch.setattr(reference, "data_dir", lambda: folder)
    caches = (reference.data, reference.coworkers)
    for cached in caches:
        cached.cache_clear()
    try:
        empty = [name for name, query in CASES.items()
                 if not (rows := reference.answer(query, today=AS_OF)) or not rows[0].get("people", rows[0].get("count", 1))]
    finally:
        for cached in caches:
            cached.cache_clear()
    assert empty == []


class FakeSession:
    """Meta.source 목록과 노드가 있는지만 답한다. 쓰기까지 왔는지는 test가 load.write를 바꿔서 본다."""

    def __init__(self, sources, filled=True):
        self.row = {"sources": sources, "filled": filled}

    def run(self, *_):
        return self

    def single(self):
        return self.row

    def session(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass


@pytest.mark.parametrize("session, written", [
    (FakeSession([], filled=False), True),
    (FakeSession(["synthetic"]), True),
    (FakeSession(["RDS final.*, master.*, identity.person"]), False),
    (FakeSession(["출처 없음"]), False),  # source를 안 적던 때의 그래프
    (FakeSession([]), False),  # Meta 없이 노드만 있는 그래프 (팀 실험 등)
    (FakeSession(["synthetic", "출처 없음"]), False),
])
def test_load_keeps_other_graphs(tmp_path, monkeypatch, session, written):
    """공용 Neo4j에 포트포워딩으로 붙으면 주소가 127.0.0.1이다. 가상 데이터가 아닌 그래프면 쓰기 전에 멈춘다 (#196)."""
    calls = []
    monkeypatch.setenv("NEO4J_PASSWORD", "x")
    monkeypatch.setattr("neo4j.GraphDatabase.driver", lambda *_, **__: session)
    monkeypatch.setattr(load, "write", lambda *_, **__: calls.append(1))
    folder = synthetic.build(tmp_path)
    if written:
        synthetic.load_graph(folder, "bolt://127.0.0.1:27687")
    else:
        with pytest.raises(SystemExit, match="가상 데이터가 아닌 그래프"):
            synthetic.load_graph(folder, "bolt://127.0.0.1:27687")
    assert bool(calls) == written


def test_refuse_other_graph_on_neo4j():
    """실제 Neo4j에서도 같은 판단을 한다. Meta를 바꿔 보는 건 롤백해서 그래프는 그대로다."""
    try:
        from cypher_conversion.run import driver, run_cypher
        run_cypher("RETURN 1", {})
    except Exception as e:  # noqa: BLE001  접속 정보 없음, 서버 꺼짐
        pytest.skip(f"Neo4j에 접속할 수 없어 건너뜀: {type(e).__name__}")
    if [m["s"] for m in run_cypher("MATCH (m:Meta) RETURN m.source AS s", {})] != ["synthetic"]:
        pytest.skip("가상 데이터를 적재한 그래프가 아니라 건너뜀")
    with driver().session() as session, session.begin_transaction() as tx:
        synthetic.refuse_other_graph(tx)
        for change in ("SET m.source = 'RDS'", "REMOVE m.source", "DELETE m"):
            tx.run(f"MATCH (m:Meta) {change}").consume()
            with pytest.raises(SystemExit):
                synthetic.refuse_other_graph(tx)
        tx.rollback()


def test_load_only_to_this_computer(tmp_path):
    """적재는 그래프를 지우고 다시 만들어서, 다른 서버 주소는 접속하기 전에 막는다."""
    with pytest.raises(SystemExit, match="이 컴퓨터"):
        synthetic.load_graph(tmp_path, "bolt://graph.example.com:7687")
