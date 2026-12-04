"""프로젝트 임베딩 적재(graph_load.embed)와 벡터 색인 후보 읽기(projects.ranked) (#135). DB, OpenAI 없이 돈다."""
import pytest
from neo4j.exceptions import ClientError

import cypher_conversion.run
from graph_load import embed, load
from query_normalization import projects


def fake_embed(calls, size=projects.DIMENSIONS):
    def run(texts):
        calls.append(list(texts))
        return [[float(i)] * size for i in range(len(texts))]
    return run


def test_key_follows_model_and_text(monkeypatch):
    before = embed.key("SK하이닉스 KEPLA 1차")
    assert before == embed.key("SK하이닉스 KEPLA 1차") != embed.key("SK하이닉스 KEPLA 2차")
    monkeypatch.setattr(embed, "EMBED_MODEL", "text-embedding-3-small")
    assert embed.key("SK하이닉스 KEPLA 1차") != before


def test_table_texts_use_formal_client_name():
    tables = {"client": [{"client_id": "C0001", "name": "에스케이브로드밴드", "display_name": "SK브로드밴드"},
                         {"client_id": "C0002", "name": "KT", "display_name": ""}],
              "project": [{"project_id": "P0001", "name": "IPTV 고도화 ", "client_id": "C0001"},
                          {"project_id": "P0002", "name": "NOVA 1차", "client_id": "C0002"},
                          {"project_id": "P0003", "name": "사내 과제", "client_id": ""}]}
    # n_master/client.json의 name과 같은 정식 이름. 에이전트가 질의 앞에 붙이는 이름도 이것
    assert embed.table_texts(tables) == {"P0001": "에스케이브로드밴드 IPTV 고도화", "P0002": "KT NOVA 1차", "P0003": "사내 과제"}


def test_only_changed_texts_are_embedded():
    texts = {"P0001": "A 사업", "P0002": "B 사업", "P0003": "B 사업"}
    calls = []
    found, made = embed.vectors(texts, {}, fake_embed(calls))
    assert made == 2 and calls == [["A 사업", "B 사업"]]  # 같은 글자는 한 번만
    old = {k: v for k, v in found.values()}

    calls.clear()
    again, made = embed.vectors({**texts, "P0002": "B 사업 2차"}, old, fake_embed(calls))
    assert made == 1 and calls == [["B 사업 2차"]]
    assert again["P0001"] == found["P0001"] and again["P0003"] == found["P0003"]


def test_wrong_size_stops_before_write():
    with pytest.raises(RuntimeError):
        embed.vectors({"P0001": "A"}, {}, fake_embed([], size=2))


def test_attach_puts_vector_on_project_only():
    graph = {"nodes": [{"label": "Project", "props": {"id": "P0001"}}, {"label": "Client", "props": {"id": "C0001"}}]}
    embed.attach(graph, {"P0001": ("k1", [0.5]), "C0001": ("k2", [0.1])})
    assert graph["nodes"][0]["props"] == {"id": "P0001", "embedding_key": "k1", "embedding": [0.5]}
    assert graph["nodes"][1]["props"] == {"id": "C0001"}


def test_schema_has_vector_index():
    stmt = load.SCHEMA[-1]
    assert stmt.startswith(f"CREATE VECTOR INDEX {projects.INDEX} IF NOT EXISTS FOR (p:Project) ON (p.embedding)")
    assert f"`vector.dimensions`: {projects.DIMENSIONS}" in stmt and "'cosine'" in stmt


@pytest.fixture
def index(monkeypatch):
    """질의 임베딩, n_master, 색인 조회를 가짜로. 받은 조회는 asked에."""
    asked = []
    monkeypatch.setattr(projects, "embed", lambda texts: [[0.1] * projects.DIMENSIONS for _ in texts])
    monkeypatch.setattr(projects, "masters", lambda: ({"P0001": {}, "P0002": {}}, {}, {}, {}))

    def use(rows=(), error=None):
        def run(cypher, params):
            asked.append((cypher, params))
            if error:
                raise error
            return [{"id": pid} for pid in rows]
        monkeypatch.setattr(cypher_conversion.run, "run_cypher", run)
        return asked
    return use


def test_ranked_reads_index_and_drops_unknown(index):
    asked = index(["P0002", "P9999", "P0001"])
    assert projects.ranked("NOVA 1차", "SKT") == ["P0002", "P0001"]
    cypher, params = asked[0]
    assert f"'{projects.INDEX}'" in cypher
    assert len(params["vector"]) == projects.DIMENSIONS


def test_ranked_without_index_finds_nothing(index):
    index(error=ClientError("There is no such vector schema index"))
    assert projects.ranked("NOVA 1차") == []


def test_ranked_keeps_single_projects_when_programs_rank_first(index, monkeypatch):
    """사업 소속이 전부 위에 와도 사업 밖 단일 프로젝트 TOP_K개가 보기에 남는다 (k를 사업 소속 수만큼 늘림)."""
    members = [f"P{i:04d}" for i in range(1, 151)]
    singles = [f"P{i:04d}" for i in range(151, 401)]
    known = {pid: {} for pid in members + singles}
    monkeypatch.setattr(projects, "masters", lambda: (known, {}, {}, {pid: "B0001" for pid in members}))
    asked = index(members + singles)
    order = projects.ranked("주문 고도화")
    assert asked[0][1]["k"] == len(members) + projects.TOP_K + projects.SPARE
    ranked_singles = [pid for pid in order[:asked[0][1]["k"]] if pid not in members]
    assert len(ranked_singles) >= projects.TOP_K


def test_compare_ignores_embedding():
    from graph_load.compare import keyed
    plain = {"nodes": [{"label": "Project", "props": {"id": "P0001", "name": "A"}}], "edges": []}
    loaded = {"nodes": [{"label": "Project", "props": {"id": "P0001", "name": "A", "embedding": [0.1], "embedding_key": "k"}}],
              "edges": []}
    assert keyed(plain)[0] == keyed(loaded)[0]
