"""프로젝트 임베딩 적재(graph_load.embed)와 벡터 색인 후보 읽기(projects.ranked) (#135). DB, OpenAI 없이 돈다."""
import pytest
from neo4j.exceptions import ClientError, Neo4jError

import cypher_conversion.run
from graph_load import embed, load
from query_normalization import pipeline, projects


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


def test_ranked_without_index_raises(index):
    """색인을 못 읽으면 못 찾음이 아니라 오류. 못 찾음이면 질문 전체가 "찾지 못해 검색할 수 없어요"로 끝나 이름이 틀린 줄 안다."""
    index(error=ClientError("There is no such vector schema index"))
    with pytest.raises(ClientError):
        projects.ranked("NOVA 1차")


def test_resolve_does_not_call_j1_without_index(index, monkeypatch):
    """색인을 못 읽으면 고객사 사업만 남은 보기로 J1을 부르지 않고 오류로 올라간다."""
    index(error=ClientError("There is no such vector schema index"))
    monkeypatch.setattr(projects, "masters", lambda: ({}, {}, {"C0001": "에스케이텔레콤"}, {}))
    monkeypatch.setattr(projects.jev, "ask", lambda *a: pytest.fail("J1을 부르면 안 됨"))
    block = {"type": "participation", "project": {"text": "NOVA 1차", "codes": [], "status": "not_found"},
             "client": {"match": "any", "values": [{"text": "SKT", "codes": ["C0001"], "status": "confirmed"}]}}
    with pytest.raises(ClientError):
        projects.resolve("SKT NOVA 1차 참여자", block)


def test_index_failures_become_upstream_failed():
    """색인 오류와 빈 색인은 에이전트가 502 UPSTREAM_FAILED로 알리는 예외다 (200 end로 끝나지 않게)."""
    from agent import server
    assert issubclass(ClientError, server.UPSTREAM) and issubclass(RuntimeError, server.UPSTREAM)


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


def test_ranked_empty_index_raises(index):
    """색인이 비었으면(첫 채우기 실패) 색인을 못 읽을 때처럼 오류. 고객사 사업만 남은 보기로 J1을 부르지 않게."""
    index([])
    with pytest.raises(RuntimeError):
        projects.ranked("카카오엔터 정산 시스템 배치")
    index(["P9999"])  # 목록에 없는 ID만 와도 같다
    with pytest.raises(RuntimeError):
        projects.ranked("카카오엔터 정산 시스템 배치")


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


# ---------------------------------------------------------------- 사업 전 단계, 고객사 없이 다시 시도 (#154)
MASTERS = ({"P0001": {"id": "P0001", "name": "A 1차", "client_id": "C0001", "start_date": "20220101", "end_date": "20221231"},
            "P0002": {"id": "P0002", "name": "B 구축", "client_id": "C0002", "start_date": "20230101", "end_date": "20231231"}},
           {"B0001": {"id": "B0001", "name": "A 사업", "client_id": "C0001", "project_ids": ["P0001"]}},
           {"C0001": "SK텔레콤", "C0002": "SK하이닉스"}, {"P0001": "B0001"})


def stub_jev(monkeypatch, *labels, prob=0.9):
    """J1 보기를 asked에 모으고, n번째 J1에서 labels[n](마지막을 반복)로 시작하는 보기를 prob로 고른다.
    끝 보기(해당 없음, 판단 불가)는 이름 그대로 준다. 고른 코드는 실제 jev.chosen이 기준과 끝 보기로 거른다. J2, J3(noul)을 부르면 실패."""
    asked = []

    def ask(state, questions):
        assert list(questions) == ["target"], "J2, J3을 부르면 안 됨"
        options = list(questions["target"]["criteria"])
        want = labels[min(len(asked), len(labels) - 1)]
        asked.append((state, options))
        label = next((k for k in options if k.startswith(want)), want)
        return {"target": {"choice": label, "probabilities": {label: prob}}}

    monkeypatch.setattr(projects.jev, "ask", ask)
    return asked


def all_stages(text="A 사업"):
    return {"type": "program_all_stages", "program": {"text": text, "codes": [], "status": "pending"}}


def test_program_all_stages_gets_programs_only_and_confirms_the_program(index, monkeypatch):
    monkeypatch.setattr(projects, "masters", lambda: MASTERS)
    index(["B0001", "P0001", "P0002"])
    asked = stub_jev(monkeypatch, "B0001")
    block = all_stages()
    projects.resolve("A 사업 처음부터 끝까지 다 한 사람", block)
    assert block["program"] == {"text": "A 사업", "codes": ["B0001"], "status": "confirmed", "method": "jev"}
    labels = asked[0][1]
    assert all(label.startswith("B") or label in projects.J1_END for label in labels)  # 프로젝트는 보기에 없음


def test_program_all_stages_without_a_program_stays_unresolved(index, monkeypatch):
    monkeypatch.setattr(projects, "masters", lambda: MASTERS)
    index(["P0002", "B0001"])
    stub_jev(monkeypatch, "해당 없음의 라벨이 아님")  # 아무것도 못 고름
    block = all_stages("B 구축")
    projects.resolve("B 구축 처음부터 끝까지 다 한 사람", block)
    assert block["program"] == {"text": "B 구축", "codes": [], "status": "pending"}


def test_resolve_projects_sends_program_all_stages_to_vector_without_reuse(monkeypatch):
    called = []
    monkeypatch.setattr(projects, "resolve", lambda question, block: called.append(block["type"]))
    result = {"blocks": [all_stages()], "names": []}
    key = pipeline.decision_key("program", result["blocks"][0]["program"], [])
    known = {key: {"to": "project", "value": {"codes": ["P0001"], "status": "confirmed"}}}  # 이어 묻기에서 프로젝트로 좁혔던 판정
    pipeline.resolve_projects("A 사업 처음부터 끝까지", result, known, {})
    assert called == ["program_all_stages"]
    assert "project" not in result["blocks"][0]  # 앞에서 프로젝트로 좁힌 판정을 재사용하지 않음


def single_project_block(client_code="C0001"):
    return {"type": "participation", "project": {"text": "B 구축", "codes": [], "status": "pending"},
            "client": {"match": "any", "values": [{"text": "고객사", "codes": [client_code], "status": "confirmed"}]}}


def test_retry_without_client_when_first_try_finds_nothing(monkeypatch):
    """고객사를 붙인 첫 시도가 해당 없음이면 한 번만 고객사 없이 다시. 두 번째 후보에서 정답(사업 밖 프로젝트 P0002)을 찾는다."""
    monkeypatch.setattr(projects, "masters", lambda: MASTERS)
    calls = []
    monkeypatch.setattr(projects, "ranked", lambda text, client=None, whole_only=False: calls.append(client) or (["B0001"] if client else ["P0002", "B0001"]))
    asked = stub_jev(monkeypatch, projects.jev.NONE_LABEL, "P0002")
    block = single_project_block("C0001")  # 질의 고객사는 SK텔레콤인데 정답 프로젝트는 SK하이닉스 소속
    projects.resolve("SK텔레콤 B 구축 참여자", block)
    assert calls == ["SK텔레콤", None]
    assert "client" in asked[0][0] and "client" not in asked[1][0]  # 두 번째 질문에는 고객사를 안 넘김
    assert block["project"]["codes"] == ["P0002"] and block["project"]["status"] == "confirmed"


def test_no_retry_when_first_try_succeeds_or_no_client(monkeypatch):
    monkeypatch.setattr(projects, "masters", lambda: MASTERS)
    calls = []
    monkeypatch.setattr(projects, "ranked", lambda text, client=None, whole_only=False: calls.append(client) or ["P0002", "B0001"])
    stub_jev(monkeypatch, "P0002")
    block = single_project_block("C0002")
    projects.resolve("SK하이닉스 B 구축", block)  # 첫 시도가 맞음
    assert calls == ["SK하이닉스"] and block["project"]["codes"] == ["P0002"]
    calls.clear()
    stub_jev(monkeypatch, projects.jev.NONE_LABEL)
    no_client = {"type": "participation", "project": {"text": "B 구축", "codes": [], "status": "pending"}}
    projects.resolve("B 구축", no_client)  # 고객사가 없으면 다시 뽑을 이유가 없음
    assert calls == [None]


def test_no_second_j1_when_retry_gives_same_candidates(monkeypatch):
    monkeypatch.setattr(projects, "masters", lambda: MASTERS)
    monkeypatch.setattr(projects, "ranked", lambda text, client=None, whole_only=False: ["P0002"])
    asked = stub_jev(monkeypatch, projects.jev.NONE_LABEL)
    block = single_project_block("C0002")
    projects.resolve("SK하이닉스 B 구축", block)
    assert len(asked) == 1  # 같은 후보로 같은 질문을 두 번 하지 않음


def test_compare_sides_without_type_are_resolved(monkeypatch):
    """비교 블록 양쪽에는 type이 없다. 사업 전 단계 확인이 KeyError 없이 지나가고 양쪽 다 정한다 (#146과 합칠 때)."""
    called = []
    monkeypatch.setattr(projects, "resolve", lambda question, block: called.append(block["project"]["text"]))
    compare = {"type": "compare", "left": {"project": {"text": "A 사업", "codes": [], "status": "not_found"}},
               "right": {"project": {"text": "B 구축", "codes": [], "status": "not_found"}}}
    pipeline.resolve_projects("A 사업이랑 B 구축 비교", {"blocks": [compare], "names": []}, {}, {})
    assert called == ["A 사업", "B 구축"]
    monkeypatch.undo()
    side = {"project": {"text": "A 1차", "codes": ["P0001"], "status": "confirmed"}}
    projects.resolve("A 1차", side)  # 이미 정한 쪽은 그대로 (type이 없어도)
    assert side["project"]["codes"] == ["P0001"]


@pytest.mark.parametrize("first, prob", [(projects.jev.UNSURE_LABEL, 0.96), ("B0001", 0.54), (projects.jev.NONE_LABEL, 0.40)])
def test_no_retry_when_first_try_is_unsure_or_below_threshold(monkeypatch, first, prob):
    """판단 불가, 기준 미달은 해당 없음이 아니다. 고객사 사업 중에 후보가 있었으니 고객사 없이 다시 뽑아
    다른 고객사 프로젝트로 확정하지 않는다 (fit_client가 고객사 조건을 빼 버린다)."""
    monkeypatch.setattr(projects, "masters", lambda: MASTERS)
    calls = []
    monkeypatch.setattr(projects, "ranked", lambda text, client=None, whole_only=False: calls.append(client) or (["B0001"] if client else ["P0002", "B0001"]))
    asked = stub_jev(monkeypatch, first, "P0002", prob=prob)
    block = single_project_block("C0001")
    projects.resolve("SK텔레콤 B 구축 참여자", block)
    assert calls == ["SK텔레콤"] and len(asked) == 1
    assert block["project"]["status"] == "pending"



def test_program_all_stages_keeps_program_behind_many_single_projects(index, monkeypatch):
    """사업 전 단계는 사업 밖 프로젝트가 위 TOP_K개를 다 차지해도 그 뒤의 사업을 보기에 넣는다.
    프로젝트 보기를 빼고 나면 끝 보기만 남아 200 end로 끝나지 않게."""
    projects_, programs, clients, program_of = MASTERS
    singles = {f"P1{i:03}": {"id": f"P1{i:03}", "name": f"단독 {i}", "client_id": "C0002",
                             "start_date": "20230101", "end_date": "20231231"} for i in range(projects.TOP_K + 1)}
    monkeypatch.setattr(projects, "masters", lambda: ({**projects_, **singles}, programs, clients, program_of))
    index([*singles, "B0001"])
    asked = stub_jev(monkeypatch, "B0001")
    block = all_stages()
    projects.resolve("A 사업 처음부터 끝까지 다 한 사람", block)
    assert [label for label in asked[0][1] if label not in projects.J1_END] == ["B0001 A 사업"]
    assert block["program"]["codes"] == ["B0001"] and block["program"]["status"] == "confirmed"



def test_no_second_j1_when_retry_only_reorders_candidates(monkeypatch):
    """다시 뽑은 후보가 순서만 달라 J1 보기가 같으면 다시 묻지 않는다."""
    monkeypatch.setattr(projects, "masters", lambda: MASTERS)
    monkeypatch.setattr(projects, "ranked", lambda text, client=None, whole_only=False: ["P0002", "B0001"] if client else ["B0001", "P0002"])
    asked = stub_jev(monkeypatch, projects.jev.NONE_LABEL)
    projects.resolve("SK하이닉스 B 구축", single_project_block("C0002"))
    assert len(asked) == 1


def test_retry_program_asks_j2_without_client(monkeypatch):
    """고객사 없이 다시 뽑아 사업을 골랐으면 J2(전체인지)도 고객사 없이 묻는다. 고객사 조건은 블록에 남는다."""
    monkeypatch.setattr(projects, "masters", lambda: MASTERS)
    monkeypatch.setattr(projects, "ranked", lambda text, client=None, whole_only=False: ["P0002"] if client else ["B0001"])
    states = []

    def ask(state, questions):
        states.append((list(questions), state))
        if list(questions) != ["target"]:
            return {"whole": {"noul": 0.9}}  # J2: 사업 전체
        label = projects.jev.NONE_LABEL if len(states) == 1 else next(k for k in questions["target"]["criteria"] if k.startswith("B0001"))
        return {"target": {"choice": label, "probabilities": {label: 0.9}}}

    monkeypatch.setattr(projects.jev, "ask", ask)
    block = single_project_block("C0002")
    projects.resolve("SK하이닉스 A 사업 참여자", block)
    assert [q for q, _ in states] == [["target"], ["target"], ["whole"]]
    assert "client" not in states[2][1]
    assert block["program"]["codes"] == ["B0001"] and block["client"]["values"][0]["codes"] == ["C0002"]


def test_program_all_stages_hands_program_to_same_name(monkeypatch):
    """사업 전 단계 블록이 벡터로 정한 사업은 같은 표현의 Text2Cypher names에도 그대로 쓴다 (names를 따로 정하지 않음)."""
    def resolve(question, block):
        assert block.get("type") == "program_all_stages", "names는 따로 정하면 안 됨"
        block["program"] = {"text": "A 사업", "codes": ["B0001"], "status": "confirmed", "method": "jev"}
    monkeypatch.setattr(projects, "resolve", resolve)
    name = {"project": {"text": "A 사업", "codes": [], "status": "not_found"}}
    result = {"blocks": [all_stages()], "names": [name]}
    pipeline.resolve_projects("A 사업 전 단계를 다 하고 끝나자마자 다른 프로젝트에 투입된 사람", result, {}, {})
    assert name == {"program": {"text": "A 사업", "codes": ["B0001"], "status": "confirmed", "method": "jev"}}


def test_ranked_for_all_stages_reads_until_programs(index, monkeypatch):
    """사업 전 단계는 첫 조회 범위가 단독 프로젝트로 차서 사업이 하나도 없으면 더 받는다 (보기가 사업뿐이라 끝 보기만 남지 않게)."""
    singles = [f"P1{i:03}" for i in range(60)]
    monkeypatch.setattr(projects, "masters", lambda: ({**{p: {} for p in singles}, "P0001": {}}, {"B0001": {}}, {}, {"P0001": "B0001"}))
    asked = index([*singles, "B0001"])
    assert "B0001" not in projects.ranked("A 사업")  # 일반 참여는 단일 보기 TOP_K개면 멈춘다
    assert "B0001" in projects.ranked("A 사업", whole_only=True) and asked[-1][1]["k"] > asked[0][1]["k"]
