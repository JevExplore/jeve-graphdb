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


def test_load_only_to_this_computer(tmp_path):
    """적재는 그래프를 지우고 다시 만들어서, 다른 서버 주소는 접속하기 전에 막는다."""
    with pytest.raises(SystemExit, match="이 컴퓨터"):
        synthetic.load_graph(tmp_path, "bolt://graph.example.com:7687")
