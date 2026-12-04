"""프로젝트 임베딩 적재(graph_load.embed)와 벡터 색인 후보 읽기(projects.ranked) (#135). DB, OpenAI 없이 돈다."""
import pytest
from neo4j.exceptions import ClientError, Neo4jError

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
                          {"project_id": "P0003", "name": "사내 과제", "client_id": ""}],
              "program": [{"program_id": "B0001", "name": "NOVA", "client_id": "C0002"}]}
    # n_master/client.json의 name과 같은 정식 이름. 에이전트가 질의 앞에 붙이는 이름도 이것. 사업도 같은 글자 규칙
    assert embed.table_texts(tables) == {"P0001": "에스케이브로드밴드 IPTV 고도화", "P0002": "KT NOVA 1차", "P0003": "사내 과제",
                                         "B0001": "KT NOVA"}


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


def test_changes_write_only_new_keys_and_remove_gone():
    stored = {"P0001": ("k1", [0.1]), "P0002": ("k2", [0.2]), "P0009": ("k9", [0.9])}
    found = {"P0001": ("k1", [0.1]), "P0002": ("k2b", [0.3]), "P0003": ("k3", [0.4])}
    rows, gone = embed.changes(found, stored)
    assert [r["id"] for r in rows] == ["P0002", "P0003"] and gone == ["P0009"]


def test_wrong_size_stops_before_write():
    with pytest.raises(RuntimeError):
        embed.vectors({"P0001": "A"}, {}, fake_embed([], size=2))


def test_schema_has_vector_index_off_project():
    """벡터는 Project가 아니라 선 없는 ProjectEmbedding에 둔다. 근거 경로, Text2Cypher 결과에 벡터가 안 실리게."""
    stmt = load.SCHEMA[-1]
    assert stmt.startswith(f"CREATE VECTOR INDEX {projects.INDEX} IF NOT EXISTS FOR (e:ProjectEmbedding) ON (e.embedding)")
    assert f"`vector.dimensions`: {projects.DIMENSIONS}" in stmt and "'cosine'" in stmt
    assert embed.LABEL not in load.rules.LABELS  # 전체 적재가 지우는 라벨이 아니라 다시 적재해도 남는다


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
            return [{"id": pid} for pid in rows][:params["k"]]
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
    assert projects.ranked("NOVA 1차") is None


def test_resolve_skips_j1_without_index(index, monkeypatch):
    """색인을 못 읽으면 고객사 사업만 남은 보기로 J1을 부르지 않고 못 찾음으로 둔다."""
    index(error=ClientError("There is no such vector schema index"))
    monkeypatch.setattr(projects, "masters", lambda: ({}, {}, {"C0001": "에스케이텔레콤"}, {}))
    monkeypatch.setattr(projects.jev, "ask", lambda *a: pytest.fail("J1을 부르면 안 됨"))
    block = {"type": "participation", "project": {"text": "NOVA 1차", "codes": [], "status": "not_found"},
             "client": {"match": "any", "values": [{"text": "SKT", "codes": ["C0001"], "status": "confirmed"}]}}
    projects.resolve("SKT NOVA 1차 참여자", block)
    assert block["project"] == {"text": "NOVA 1차", "codes": [], "status": "not_found"}


def test_project_text_same_for_csv_and_graph():
    assert embed.project_text("A 구축", "") == embed.project_text("A 구축", None) == "A 구축"
    assert embed.project_text("", "SKT") == embed.project_text(None, "SKT") == "SKT"
    assert embed.project_text(" A 구축 ", " SKT ") == "SKT A 구축" and embed.project_text(None, None) == ""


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


def test_ranked_asks_more_when_unknown_ids_push_singles_out(index, monkeypatch):
    """사업 소속과 n_master에 없는 ID(그래프에만 있는 새 프로젝트)가 위를 채우면 더 받아서 단일 보기 TOP_K개를 채운다."""
    members = [f"P{i:04d}" for i in range(1, 151)]
    unknown = [f"N{i:04d}" for i in range(1, 60)]
    singles = [f"P{i:04d}" for i in range(151, 401)]
    known = {pid: {} for pid in members + singles}
    monkeypatch.setattr(projects, "masters", lambda: (known, {}, {}, {pid: "B0001" for pid in members}))
    asked = index(members + unknown + singles)
    order = projects.ranked("주문 고도화")
    assert len(asked) == 2 and asked[1][1]["k"] == 2 * asked[0][1]["k"]
    assert len([pid for pid in order if pid not in members]) >= projects.TOP_K and not any(p.startswith("N") for p in order)


def test_ranked_keeps_programs_and_options_add_program_by_name(index, monkeypatch):
    """사업도 색인에서 같이 온다. 사업 이름으로 위에 온 사업은 소속 프로젝트가 상위에 없어도 J1 보기에 들어간다."""
    members = [f"P{i:04d}" for i in range(1, 4)]
    singles = [f"P{i:04d}" for i in range(4, 40)]
    known = {pid: {"id": pid, "name": pid, "client_id": "C0001", "start_date": "20240101", "end_date": "20241231"}
             for pid in members + singles}
    programs = {"B0001": {"id": "B0001", "name": "NOVA", "client_id": "C0001", "project_ids": members}}
    monkeypatch.setattr(projects, "masters", lambda: (known, programs, {"C0001": "KT"}, {pid: "B0001" for pid in members}))
    asked = index(["B0001", *singles, *members])
    order = projects.ranked("NOVA")
    assert asked[0][1]["k"] == len(programs) + len(members) + projects.TOP_K + projects.SPARE
    assert order[0] == "B0001"
    codes = [label.split(" ", 1)[0] for label in projects.j1_options(order, [])]
    assert "B0001" in codes and [c for c in codes if c.startswith("P")] == singles[:projects.TOP_K]


def test_ranked_empty_index_finds_nothing(index):
    """색인이 비었으면(첫 채우기 실패) 색인이 없을 때처럼 None. 고객사 사업만 남은 보기로 J1을 부르지 않게."""
    index([])
    assert projects.ranked("카카오엔터 정산 시스템 배치") is None
    index(["P9999"])  # 목록에 없는 ID만 와도 같다
    assert projects.ranked("카카오엔터 정산 시스템 배치") is None


def test_ranked_timeout_is_raised(index):
    """시간 초과는 못 찾음이 아니라 오류로 올린다. 못 찾음으로 안내하면 이름이 틀린 줄 안다."""
    index(error=Neo4jError._hydrate_neo4j(code="Neo.ClientError.Transaction.TransactionTimedOutClientConfiguration",
                                          message="timed out"))
    with pytest.raises(ClientError):
        projects.ranked("카드 승인 플랫폼")


class FakeTx:
    """ProjectEmbedding만 흉내 내는 쓰기 트랜잭션."""
    def __init__(self, stored):
        self.stored = dict(stored)

    def run(self, cypher, **params):
        if cypher.startswith("MATCH (e:ProjectEmbedding) RETURN"):
            return [{"id": pid, "key": k} for pid, k in self.stored.items()]
        if "MERGE" in cypher:
            self.stored.update({r["id"]: r["key"] for r in params["rows"]})
        elif "DELETE" in cypher:
            for pid in params["gone"]:
                self.stored.pop(pid, None)
        return type("Done", (), {"consume": lambda self: None})()


def test_apply_follows_index_at_write_time():
    """두 적재가 같은 옛 색인으로 준비해도, 나중에 쓰는 쪽은 그때 색인과 비교해 자기 그래프에 맞춘다."""
    first = {"P0001": ("kB", [0.2]), "P0002": ("k2", [0.3])}  # 먼저 커밋: P0001 이름 B, P0002 추가
    second = {"P0001": ("kA", [0.1])}  # 나중 커밋: 옛 그래프(P0001 이름 A)
    tx = FakeTx({"P0001": "kA"})
    assert embed.apply(tx, first) == (2, 0)
    assert embed.apply(tx, second) == (1, 1)
    assert tx.stored == {"P0001": "kA"}


def test_fill_stops_when_graph_changed(monkeypatch):
    """채우기가 임베딩을 만드는 사이 그래프가 다시 적재되면 쓰지 않고 멈춘다."""
    names = iter([{"P0001": "SKT A"}, {"P0001": "SKT B"}])
    monkeypatch.setattr(embed, "graph_texts", lambda _: next(names))
    monkeypatch.setattr(embed, "prepare", lambda session, texts: ({"P0001": (embed.key(texts["P0001"]), [0.1])}, 1))

    class Session:
        def run(self, *a, **k):
            return type("Done", (), {"consume": lambda self: None})()

        def execute_write(self, work):
            return work(FakeTx({}))

    with pytest.raises(RuntimeError, match="다시 실행"):
        embed.fill(Session())
