"""그래프 조회 API 3종 단위 테스트 (#107, #77)."""
import asyncio
import json
import os
import time

import pytest
from fastapi import BackgroundTasks
from fastapi.responses import JSONResponse
from neo4j.exceptions import ClientError, ServiceUnavailable
from neo4j.time import Date
from pydantic import ValidationError

from agent import graph, history, server
from agent import result as result_mod
from cypher_conversion import evidence as evidence_mod
from tests.test_agent import SKT, TTL, FakeRedis, output


def call_result(got):
    return (got.status_code, json.loads(got.body)) if isinstance(got, JSONResponse) else (200, got)


def post_graph(body, token=None):
    bg = BackgroundTasks()
    status, got = call_result(server.post_graph_query(body, bg, x_internal_token=token))
    return status, got, bg


@pytest.fixture
def env(monkeypatch):
    redis = FakeRedis()
    for key in server.REQUIRED:
        monkeypatch.setenv(key, os.environ.get(key) or "test")
    monkeypatch.delenv("INTERNAL_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "store", lambda: redis)
    monkeypatch.setattr(server, "base_date", lambda **_: "2026-12-01")
    return redis


# ---------------------------------------------------------------- 1. GET /graph/nodes/{id}/neighbors

def fake_neighbor_run(exists=True, total=0, kept_ids=(), rel_rows=(), node_rows_by_label=None, names=None, co_counts=None, seen=None):
    node_rows_by_label = node_rows_by_label or {}
    names = names or {}
    co_counts = co_counts or {}

    def run(cypher, params):
        if seen is not None:
            seen.append((cypher, params))
        if "RETURN n.id AS id LIMIT 1" in cypher:
            return [{"id": params["id"]}] if exists else []
        if "RETURN size(ids) AS total" in cypher:
            return [{"total": total, "kept_ids": list(kept_ids)[:params["limit"]]}]
        if "elementId(r) AS element_id" in cypher:
            kept = set(params["kept_ids"])
            return [r for r in rel_rows if r["source"] in kept or r["target"] in kept]
        if "UNION ALL" in cypher:
            return [{"id": code, "name": names[code]} for code in params["ids"] if code in names]
        if "WORKED_WITH" in cypher and "UNWIND $pairs" in cypher:
            return [{"person": p, "project": j, "n": co_counts[(p, j)]}
                    for p, j in map(tuple, params["pairs"]) if (p, j) in co_counts]
        for label, rows in node_rows_by_label.items():
            if f"MATCH (n:{label}) WHERE n.id IN $ids" in cypher:
                wanted = set(params["ids"])
                return [r for r in rows if r["id"] in wanted]
        return []

    return run


def test_neighbors_sort_truncate_and_undirected():
    """이웃 정렬·limit 절단은 Neo4j에서 수행하고 7종 관계·WORKED_WITH 방향을 정규화한다."""
    rel_rows = [
        {"type": "WORKED_WITH", "source": "V0067", "target": "V0001",
         "props": {"shared_project_count": 2, "project_ids": ["P0001"], "overlap_days": 90}, "element_id": "e1"},
        {"type": "PARTICIPATED_IN", "source": "V0067", "target": "P0001",
         "props": {"role_ids": ["R0001"], "tech_ids": ["S0010"], "start": Date(2025, 1, 1), "end": Date(2025, 11, 1),
                   "days": 305}, "element_id": "e2"},
        {"type": "PARTICIPATED_IN", "source": "V0067", "target": "P0002",
         "props": {"role_ids": [], "tech_ids": [], "start": Date(2025, 2, 1), "end": Date(2025, 11, 28)},
         "element_id": "e3"},
    ]
    node_rows = {
        "Person": [
            {"id": "V0067", "name": "김민수", "start": Date(2016, 1, 1), "hire": Date(2020, 3, 1),
             "project_count": 5, "colleague_count": 3, "top_skills": []},
            {"id": "V0001", "name": "이성진", "start": Date(2018, 1, 1), "hire": Date(2021, 1, 1),
             "project_count": 4, "colleague_count": 2, "top_skills": []},
        ],
        "Project": [
            {"id": "P0001", "name": "프로젝트1", "start": Date(2025, 1, 1), "end": Date(2025, 11, 1),
             "client": [], "domain": [], "program": [], "headcount": 4},
            {"id": "P0002", "name": "프로젝트2", "start": Date(2025, 2, 1), "end": Date(2025, 11, 28),
             "client": [], "domain": [], "program": [], "headcount": 3},
        ],
    }
    seen = []
    run = fake_neighbor_run(
        total=6,
        kept_ids=["V0001", "P0001"],
        rel_rows=rel_rows,
        node_rows_by_label=node_rows,
        names={"R0001": "PM", "S0010": "React", "P0001": "프로젝트1"},
        co_counts={("V0067", "P0001"): 3},
        seen=seen,
    )

    got = graph.neighbors("V0067", limit=2, today="2026-12-01", run=run)
    assert got["total"] == 6
    assert got["truncated"] is True
    assert [n["id"] for n in got["nodes"]] == ["V0067", "V0001", "P0001"]
    assert got["nodes"][0]["attrs"]["career_years"] == 10
    worked = next(e for e in got["edges"] if e["type"] == "WORKED_WITH")
    assert (worked["id"], worked["source"], worked["target"]) == ("V0001-WORKED_WITH-V0067", "V0001", "V0067")
    joined = next(e for e in got["edges"] if e["type"] == "PARTICIPATED_IN")
    assert joined["attrs"]["co_participant_count"] == 3
    neighbor_cypher, neighbor_params = next((c, p) for c, p in seen if "RETURN size(ids) AS total" in c)
    rel_cypher, _ = next((c, p) for c, p in seen if "elementId(r) AS element_id" in c)
    assert f"[:{graph.EDGE_PATTERN}]" in neighbor_cypher
    assert "ORDER BY ref_month IS NULL, ref_month DESC, id" in neighbor_cypher
    assert "ids[..$limit] AS kept_ids" in neighbor_cypher
    assert neighbor_params == {"id": "V0067", "limit": 2}
    assert f"[r:{graph.EDGE_PATTERN}]" in rel_cypher


def test_neighbors_empty_neighbors():
    """이웃이 없으면 중심 노드만 반환하고 선 조회 쿼리는 생략한다."""
    seen = []
    run = fake_neighbor_run(
        total=0,
        kept_ids=[],
        node_rows_by_label={
            "Person": [{"id": "V0067", "name": "김민수", "start": None, "hire": None,
                        "project_count": 0, "colleague_count": 0, "top_skills": []}],
        },
        seen=seen,
    )
    got = graph.neighbors("V0067", limit=50, today="2026-12-01", run=run)
    assert [n["id"] for n in got["nodes"]] == ["V0067"]
    assert got["edges"] == [] and got["total"] == 0 and got["truncated"] is False
    assert not any("elementId(r) AS element_id" in c for c, _ in seen)


@pytest.mark.parametrize("bad_id", ["R0001", "X9999", ""])
def test_neighbors_rejects_unsupported_prefix(bad_id):
    called = []
    with pytest.raises(graph.NotFound):
        graph.neighbors(bad_id, run=lambda *a: called.append(a))
    assert called == []


def test_neighbors_endpoint_status_and_auth(env, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.delenv("JEV_API_KEY")
    monkeypatch.setattr(graph, "neighbors", lambda nid, limit, today: {"nodes": [], "edges": [], "total": 0, "truncated": False})
    assert call_result(server.get_neighbors("V0067", user_id="u1", limit=10, x_internal_token=None)) == (
        200, {"nodes": [], "edges": [], "total": 0, "truncated": False},
    )

    monkeypatch.setenv("INTERNAL_API_TOKEN", "secret")
    assert call_result(server.get_neighbors("V0067", user_id="u1", limit=10, x_internal_token="wrong")) == (
        401, {"error": "UNAUTHORIZED"},
    )

    monkeypatch.delenv("INTERNAL_API_TOKEN")
    monkeypatch.setattr(graph, "neighbors", lambda *a, **kw: (_ for _ in ()).throw(graph.NotFound("V9999")))
    assert call_result(server.get_neighbors("V9999", user_id="u1", limit=10, x_internal_token=None)) == (
        404, {"error": "NOT_FOUND"},
    )

    monkeypatch.setattr(graph, "neighbors", lambda *a, **kw: (_ for _ in ()).throw(ServiceUnavailable("down")))
    assert call_result(server.get_neighbors("V0067", user_id="u1", limit=10, x_internal_token=None)) == (
        502, {"error": "UPSTREAM_FAILED"},
    )

    monkeypatch.delenv("NEO4J_URI")
    assert call_result(server.get_neighbors("V0067", user_id="u1", limit=10, x_internal_token=None)) == (
        500, {"error": "CONFIG_MISSING"},
    )


def test_neighbors_openapi_limit_bounds():
    schema = server.app.openapi()
    params = {p["name"]: p["schema"] for p in schema["paths"]["/graph/nodes/{node_id}/neighbors"]["get"]["parameters"]}
    assert params["limit"]["minimum"] == 1
    assert params["limit"]["maximum"] == 200
    assert params["limit"]["default"] == 50


# ---------------------------------------------------------------- 2. POST /graph/query

def seed_session(redis, sid="s-1", user="u1", q="SKT 프로젝트 한 사람"):
    redis.set(
        server.SESSION_KEY.format(sid),
        json.dumps({"question": q, "decomposed": output(SKT), "previous_id": None, "decided": [], "user_id": user}),
        TTL,
    )


def test_graph_query_result_scope_and_background_touch(env, monkeypatch):
    redis = env
    seed_session(redis, "s-1", "u1")
    redis.ttl[server.SESSION_KEY.format("s-1")] = 60

    def fake_ask(q, prev, sessions, today):
        assert (prev, today) == ("s-1", "2026-12-01")
        sessions["scratch-new"] = {"question": q, "decomposed": output(SKT)}
        return {
            "status": "ready",
            "session": "scratch-new",
            "notes": [],
            "result": {
                "query_id": "scratch-new",
                "mode": "continue",
                "blocks": [{"type": "has_skill"}],
                "answer_shape": {"type": "find"},
                "fallback": None,
            },
        }

    captured = []
    seen_excluded = []

    def fake_run(result, today):
        captured.append(result)
        return [
            {"person_id": "V0071", "person_name": "이성진"},
            {"person_id": "V0090", "person_name": "숨김인물"},
            {"person_id": "V0999", "person_name": "결과밖인물"},
        ]

    def fake_related(result, ids, today, excluded=()):
        seen_excluded.append(set(excluded))
        return ({
            "nodes": [
                {"id": "V0071", "kind": "person", "name": "이성진", "attrs": {}},
                {"id": "S0120", "kind": "skill", "name": "React", "attrs": {}},
            ],
            "edges": [
                {"id": "V0071-HAS_SKILL-S0120", "type": "HAS_SKILL", "source": "V0071", "target": "S0120", "attrs": {}},
            ],
            "paths": {"V0071": ["V0071-HAS_SKILL-S0120"]},
            "truncated": False,
        }, [])

    monkeypatch.setattr(server.pipeline, "ask", fake_ask)
    monkeypatch.setattr(server, "run", fake_run)
    monkeypatch.setattr(server, "related", fake_related)

    body = server.GraphQuery(
        session_id="s-1",
        question="이 중 React를 써 본 사람",
        result_people=["V0067", "V0071", "V0090"],
        excluded=["V0090"],
        user_id="u1",
    )
    status, got, bg = post_graph(body)
    assert status == 200
    assert got["scope"] == "result"
    assert got["notes"] == []
    assert got["items"] == [{
        "person_id": "V0071",
        "label": "이성진 — React 보유",
        "in_result": True,
        "edge_ids": ["V0071-HAS_SKILL-S0120"],
    }]
    assert [n["id"] for n in got["evidence"]["nodes"]] == ["V0071", "S0120"]
    assert captured[0]["blocks"][-1] == {
        "type": "person",
        "negate": False,
        "person": {"status": "confirmed", "codes": ["V0067", "V0071"]},
    }
    assert seen_excluded == [{"V0090"}]
    # BackgroundTasks 실행 전에는 아직 TTL 60, 실행 후 EXPIRE로 TTL 갱신
    assert redis.ttl[server.SESSION_KEY.format("s-1")] == 60
    asyncio.run(bg())
    assert set(redis.data) == {server.SESSION_KEY.format("s-1")}
    assert redis.session("s-1")["question"] == "SKT 프로젝트 한 사람"
    assert redis.ttl[server.SESSION_KEY.format("s-1")] == TTL


def test_graph_query_touch_does_not_resurrect_or_fail_on_redis_error(env, monkeypatch):
    """요청 실행 중 만료·삭제된 세션은 되살아나지 않고, touch 실패는 응답을 깨지 않는다."""
    redis = env
    seed_session(redis, "s-1", "u1")

    def expire_mid_flight(q, prev, sessions, today):
        redis.delete(server.SESSION_KEY.format("s-1"))
        return {"status": "end", "message": "없음"}

    monkeypatch.setattr(server.pipeline, "ask", expire_mid_flight)
    body = server.GraphQuery(session_id="s-1", question="이 중 React", user_id="u1")
    status, _, bg = post_graph(body)
    assert status == 200
    asyncio.run(bg())
    assert server.SESSION_KEY.format("s-1") not in redis.data

    # touch 중 Redis 오류가 나도 예외를 삼키고 로그만 남김
    monkeypatch.setattr(redis, "expire", lambda *a: (_ for _ in ()).throw(server.redis.ConnectionError("down")))
    server.touch("s-1")


def test_evidence_graph_drops_excluded_before_cut(monkeypatch):
    """제외 인물은 500노드 cut() 전에 빠져 정상 노드 자리를 차지하지 않는다."""
    class FakeRel:
        def __init__(self, src, dst, eid):
            self.type = "WORKED_WITH"
            self.start_node = {"id": src}
            self.end_node = {"id": dst}
            self.element_id = eid

        def __iter__(self):
            return iter(())

    class FakePath:
        def __init__(self, src, dst, eid):
            self.start_node = {"id": src}
            self.relationships = [FakeRel(src, dst, eid)]

    # V0001(결과 1명) + V9999(제외 1명) + 정상 동료 499명 = 제외 빼면 정확히 500노드 (잘림 없음)
    records = [{"paths": [FakePath("V0001", "V9999", "e-excl")]}] + [
        {"paths": [FakePath("V0001", f"V{i:04d}", f"e-{i}")]} for i in range(2, 501)
    ]

    class FakeTx:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def run(self, cypher, params):
            return records

    class FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def begin_transaction(self, timeout=None):
            return FakeTx()

    class FakeDriver:
        def session(self, default_access_mode=None):
            return FakeSession()

    captured = {}

    def fake_subgraph(rels, kept, today, run=None):
        captured["kept"] = kept
        return {
            "nodes": [{"id": nid, "kind": "person", "name": nid, "attrs": {}} for nid in kept],
            "edges": [{"id": evidence_mod.edge_id(r), "type": "WORKED_WITH",
                       "source": min(r.start_node["id"], r.end_node["id"]),
                       "target": max(r.start_node["id"], r.end_node["id"]), "attrs": {}} for r in rels],
        }

    monkeypatch.setattr(evidence_mod, "driver", lambda: FakeDriver())
    monkeypatch.setattr(evidence_mod, "evidence_queries", lambda q, ids, today: (["MATCH ()"], {}))
    monkeypatch.setattr(evidence_mod, "subgraph", fake_subgraph)

    got = evidence_mod.graph({"answer_shape": {"type": "find"}, "blocks": []}, ["V0001"], "2026-12-01", excluded={"V9999"})
    assert got["truncated"] is False
    assert len(captured["kept"]) == 500
    assert "V9999" not in captured["kept"]


def test_graph_query_narrows_before_top_n_and_other_people_excludes_result():
    """top_n은 조회 전 person 블록으로 좁히고, '이 사람들 빼고/말고'는 기존 결과 인물을 제외 조건에 넣는다."""
    prior = {"question": "Java 경험자", "decomposed": output(SKT)}
    seen_queries = []

    def fake_ask_top_n(q, prev, sessions):
        return {
            "status": "ready", "session": "tmp", "notes": [],
            "result": {
                "mode": "continue",
                "blocks": [{"type": "participation"}],
                "answer_shape": {"type": "top_n", "n": 3, "by": "days"},
                "fallback": None,
            },
        }

    def fake_run(q, today):
        seen_queries.append(q)
        allowed = set(q["blocks"][-1]["person"]["codes"])
        assert allowed == {"V0010", "V0011", "V0012"}
        return [{"person_id": pid, "person_name": f"이름{pid}"} for pid in sorted(allowed)]

    got = graph.query_graph(
        "s-1", "이 중 Java 제일 오래 쓴 3명", prior,
        result_people=["V0010", "V0011", "V0012", "V0099"], excluded=["V0099"],
        today="2026-12-01",
        ask=fake_ask_top_n,
        run_query=fake_run,
        build_evidence=lambda q, ids, today, excluded=(): ({
            "nodes": [{"id": pid, "kind": "person", "name": f"이름{pid}", "attrs": {}} for pid in ids],
            "edges": [], "paths": {pid: [] for pid in ids}, "truncated": False,
        }, []),
    )
    assert [i["person_id"] for i in got["items"]] == ["V0010", "V0011", "V0012"]
    assert seen_queries[0]["blocks"][0]["type"] == "participation"
    assert seen_queries[0]["blocks"][-1] == {
        "type": "person", "negate": False, "person": {"status": "confirmed", "codes": ["V0010", "V0011", "V0012"]},
    }

    # '이 사람들 빼고 React 경험자' → scope='all' + 기존 result_people을 negate=True 제외 조건에 포함
    seen_other = []
    other_got = graph.query_graph(
        "s-1", "이 사람들 빼고 React 경험자", prior,
        result_people=["V0010", "V0011"], excluded=["V0090"],
        today="2026-12-01",
        ask=lambda *_: {
            "status": "ready", "session": "tmp", "notes": [],
            "result": {"mode": "continue", "blocks": [{"type": "participation"}], "answer_shape": {"type": "find"}, "fallback": None},
        },
        run_query=lambda q, today: seen_other.append(q) or [
            {"person_id": "V0010", "person_name": "기존인물"},
            {"person_id": "V0200", "person_name": "새인물"},
        ],
        build_evidence=lambda q, ids, today, excluded=(): ({
            "nodes": [{"id": pid, "kind": "person", "name": "새인물", "attrs": {}} for pid in ids],
            "edges": [], "paths": {pid: [] for pid in ids}, "truncated": False,
        }, []),
    )
    assert other_got["scope"] == "all"
    assert seen_other[0]["blocks"][-1] == {
        "type": "person", "negate": True, "person": {"status": "confirmed", "codes": ["V0010", "V0011", "V0090"]},
    }
    assert [i["person_id"] for i in other_got["items"]] == ["V0200"]
    assert other_got["items"][0]["in_result"] is False


def test_graph_query_over_show_rows_adds_truncation_note():
    """결과 인원이 SHOW_ROWS(100명)를 넘으면 몇 명 중 100명만 보여 주는지 notes에 남긴다."""
    prior = {"question": "PL 해 본 사람", "decomposed": output(SKT)}
    got = graph.query_graph(
        "s-1", "PL 해 본 사람", prior,
        result_people=[], excluded=[],
        today="2026-12-01",
        ask=lambda *_: {
            "status": "ready", "session": "tmp", "notes": [],
            "result": {"mode": "new", "blocks": [{"type": "participation"}], "answer_shape": {"type": "find"}, "fallback": None},
        },
        run_query=lambda *_: [{"person_id": f"V{i:04d}", "person_name": f"이름{i}"} for i in range(1, 124)],
        build_evidence=lambda q, ids, today: ({
            "nodes": [{"id": pid, "kind": "person", "name": pid, "attrs": {}} for pid in ids],
            "edges": [], "paths": {pid: [] for pid in ids}, "truncated": False,
        }, []),
    )
    assert len(got["items"]) == 100
    assert "123명 중 100명만 보여 드려요." in got["notes"]


def test_graph_query_fallback_narrowed_truncation_shape_and_name_validation():
    """fallback은 narrowed로 실행하되 100건 절단·빈 결과면 안내, 표 모양과 Neo4j 실존 인물/문자열 이름을 검증한다."""
    prior = {"question": "Java 경험자", "decomposed": output(SKT)}

    # 1. scope='result' fallback이 절단 없이 결과 인물을 반환하면 정상 응답 + Neo4j 노드 이름으로 안전하게 label 생성
    seen_fb = []
    ok_fb = graph.query_graph(
        "s-1", "이 중 최근에 투입된 사람 1명", prior,
        result_people=["V0010", "V0011"], excluded=[],
        today="2026-12-01",
        ask=lambda *_: {"status": "ready", "session": "t", "notes": [],
                        "result": {"mode": "continue", "blocks": [], "answer_shape": {"type": "find"}, "fallback": {"reason": "ORDER"}}},
        fallback_answer=lambda q, today: seen_fb.append(q) or {
            "status": "ok",
            "shape": {"type": "table", "kind": "person"},
            "rows": [
                {"person_id": "V0010", "person_name": {"unexpected": "obj"}},  # 객체 이름 → Neo4j 노드 이름으로 대체
                {"person_id": "V0011", "person_name": "없는사람"},               # Neo4j 미존재 → 제외
            ],
            "total": 2,
        },
        run=lambda c, p: [{"id": "V0010", "name": "김민수", "start": None, "hire": None,
                           "project_count": 1, "colleague_count": 0, "top_skills": []}],
    )
    assert seen_fb[0]["blocks"][-1] == {
        "type": "person", "negate": False, "person": {"status": "confirmed", "codes": ["V0010", "V0011"]},
    }
    assert ok_fb["items"] == [{"person_id": "V0010", "label": "김민수", "in_result": True, "edge_ids": []}]
    assert [n["id"] for n in ok_fb["evidence"]["nodes"]] == ["V0010"]

    # 2. scope='result' fallback이 100건에서 잘림(total > len(rows) 또는 total is None) → 안내 반환
    for truncated_total in (120, None):
        cut_fb = graph.query_graph(
            "s-1", "이 중 PM 하다가 PL 한 사람", prior,
            result_people=["V0010"], excluded=[],
            ask=lambda *_: {"status": "ready", "session": "t", "notes": [],
                            "result": {"mode": "continue", "blocks": [], "answer_shape": {"type": "find"}, "fallback": {"reason": "ORDER"}}},
            fallback_answer=lambda *_, total=truncated_total: {
                "status": "ok",
                "shape": {"type": "table", "kind": "person"},
                "rows": [{"person_id": "V0010", "person_name": "김민수"}],
                "total": total,
            },
        )
        assert cut_fb["items"] == [] and cut_fb["notes"] == [graph.SCOPED_FALLBACK_NOTE]

    # 3. fallback이 범위 밖 사람만 돌려줘 filtered가 비면 안내 반환
    miss_fb = graph.query_graph(
        "s-1", "이 중 최근 투입자 1명", prior,
        result_people=["V0010"], excluded=[],
        ask=lambda *_: {"status": "ready", "session": "t", "notes": [],
                        "result": {"mode": "continue", "blocks": [], "answer_shape": {"type": "find"}, "fallback": {"reason": "ORDER"}}},
        fallback_answer=lambda *_: {
            "status": "ok",
            "shape": {"type": "table", "kind": "person"},
            "rows": [{"person_id": "V0999", "person_name": "결과밖"}],
            "total": 1,
        },
    )
    assert miss_fb["items"] == [] and miss_fb["notes"] == [graph.SCOPED_FALLBACK_NOTE]

    # 4. project 표에 부가 person_id 열이 있어도 인물 결과로 바꾸지 않음
    proj_table = graph.query_graph(
        "s-1", "최근 프로젝트 목록", prior,
        result_people=["V0010"], excluded=[],
        ask=lambda *_: {"status": "ready", "session": "t", "notes": [],
                        "result": {"mode": "new", "blocks": [], "answer_shape": {"type": "find"}, "fallback": {"reason": "OTHER"}}},
        fallback_answer=lambda *_: {
            "status": "ok",
            "shape": {"type": "table", "kind": "project"},
            "rows": [{"project_id": "P0001", "project_name": "사업1", "person_id": "V0010", "person_name": "김민수"}],
            "total": 1,
        },
    )
    assert proj_table["items"] == [] and proj_table["notes"] == [graph.NO_PEOPLE_NOTE]


def test_graph_query_all_scope_excludes_hidden_from_items_and_evidence():
    prior = {"question": "SOFA 사업 PM", "decomposed": output(SKT)}

    def fake_ask(q, prev, sessions):
        return {
            "status": "ready",
            "session": "tmp",
            "notes": [],
            "result": {"mode": "new", "blocks": [{"type": "worked_with"}], "answer_shape": {"type": "find"}, "fallback": None},
        }

    def fake_ev(result, ids, today, excluded=()):
        assert ids == ["V0200", "V0071"]  # 이력이 없으면 이름순
        assert set(excluded) == {"V0090"}
        return ({
            "nodes": [
                {"id": "V0071", "kind": "person", "name": "이성진", "attrs": {}},
                {"id": "V0200", "kind": "person", "name": "박지성", "attrs": {}},
                {"id": "V0090", "kind": "person", "name": "숨김인물", "attrs": {}},
                {"id": "V0067", "kind": "person", "name": "김민수", "attrs": {}},
            ],
            "edges": [
                {"id": "V0067-WORKED_WITH-V0071", "type": "WORKED_WITH", "source": "V0067", "target": "V0071", "attrs": {}},
                {"id": "V0067-WORKED_WITH-V0200", "type": "WORKED_WITH", "source": "V0067", "target": "V0200", "attrs": {}},
                {"id": "V0071-WORKED_WITH-V0090", "type": "WORKED_WITH", "source": "V0071", "target": "V0090", "attrs": {}},
            ],
            "paths": {
                "V0071": ["V0067-WORKED_WITH-V0071", "V0071-WORKED_WITH-V0090"],
                "V0200": ["V0067-WORKED_WITH-V0200"],
            },
            "truncated": True,
        }, [result_mod.TRUNCATED])

    got = graph.query_graph(
        "s-1",
        "SOFA를 함께 한 사람",
        prior,
        result_people=["V0067", "V0071"],
        excluded=["V0090"],
        today="2026-12-01",
        ask=fake_ask,
        run_query=lambda *_: [
            {"person_id": "V0071", "person_name": "이성진"},
            {"person_id": "V0090", "person_name": "숨김인물"},
            {"person_id": "V0200", "person_name": "박지성"},
        ],
        build_evidence=fake_ev,
    )
    assert got["scope"] == "all"
    assert [i["person_id"] for i in got["items"]] == ["V0200", "V0071"]
    assert [i["in_result"] for i in got["items"]] == [False, True]
    assert got["items"][1]["label"] == "이성진 — 김민수와 협업"
    assert got["items"][1]["edge_ids"] == ["V0067-WORKED_WITH-V0071"]
    assert "V0090" not in {n["id"] for n in got["evidence"]["nodes"]}
    assert all("V0090" not in (e["source"], e["target"]) for e in got["evidence"]["edges"])
    assert result_mod.TRUNCATED in got["notes"]


def test_graph_query_evidence_timeout_falls_back_to_person_nodes(monkeypatch):
    """근거 그래프가 시간 초과되면 502 대신 사람 노드와 TIMED_OUT 안내를 돌려준다."""
    prior = {"question": "SKT 프로젝트 한 사람", "decomposed": output(SKT)}

    def slow_graph(*_, **__):
        err = ClientError("timeout")
        err._neo4j_code = "Neo.ClientError.Transaction.TransactionTimedOut"
        raise err

    monkeypatch.setattr(result_mod, "graph", slow_graph)
    monkeypatch.setattr(result_mod, "nodes", lambda ids, today: [
        {"id": i, "kind": "person", "name": "이성진", "attrs": {}} for i in ids
    ])

    got = graph.query_graph(
        "s-1", "이 중 React 써 본 사람", prior, result_people=["V0071"], today="2026-12-01",
        ask=lambda *_: {"status": "ready", "session": "t", "notes": [],
                        "result": {"mode": "continue", "blocks": [], "answer_shape": {"type": "find"}, "fallback": None}},
        run_query=lambda *_: [{"person_id": "V0071", "person_name": "이성진"}],
        build_evidence=result_mod.related,
    )
    assert [i["person_id"] for i in got["items"]] == ["V0071"]
    assert [n["id"] for n in got["evidence"]["nodes"]] == ["V0071"]
    assert got["evidence"]["edges"] == []
    assert result_mod.TIMED_OUT in got["notes"]


def test_graph_query_end_count_and_fallback_empty():
    prior = {"question": "SKT 프로젝트 한 사람", "decomposed": output(SKT)}

    end_got = graph.query_graph(
        "s-1", "이 중 없는기술", prior, result_people=["V0071"],
        ask=lambda *_: {"status": "end", "message": "목록에 없어요."},
    )
    assert end_got == {"scope": "result", "notes": ["목록에 없어요."], "items": [], "evidence": {"nodes": [], "edges": []}}

    count_got = graph.query_graph(
        "s-1", "이 중 React 써 본 사람 몇 명", prior, result_people=["V0071", "V0072"],
        ask=lambda *_: {"status": "ready", "session": "t", "notes": [],
                        "result": {"mode": "continue", "blocks": [], "answer_shape": {"type": "count"}, "fallback": None}},
        run_query=lambda q, _: [{"person_id": "V0071", "person_name": "이성진"}] if q["answer_shape"]["type"] == "find" else [],
        build_evidence=lambda q, ids, _: ({"nodes": [{"id": "V0071", "kind": "person", "name": "이성진", "attrs": {}}],
                                           "edges": [], "paths": {"V0071": []}, "truncated": False}, []),
    )
    assert [i["person_id"] for i in count_got["items"]] == ["V0071"]
    assert any("1명" in n for n in count_got["notes"])

    for excluded in ([], ["V0072"]):  # 숨긴 사람이 있어도 모든 사람을 그리지 않는다
        everyone = graph.query_graph(
            "s-1", "전체 몇 명", prior, result_people=["V0071"], excluded=excluded,
            ask=lambda *_: {"status": "ready", "session": "t", "notes": [],
                            "result": {"mode": "new", "blocks": [], "answer_shape": {"type": "count"}, "fallback": None}},
            run_query=lambda q, _: [{"count": 200}] if q["answer_shape"]["type"] == "count" else pytest.fail("모든 사람을 조회하면 안 된다"),
        )
        assert everyone["items"] == [] and everyone["notes"] == ["조건에 맞는 인원은 200명이에요."]

    fb_empty = graph.query_graph(
        "s-1", "가장 최근 투입자", prior, result_people=["V0071"],
        ask=lambda *_: {"status": "ready", "session": "t", "notes": [],
                        "result": {"mode": "new", "blocks": [], "answer_shape": {"type": "find"}, "fallback": {"reason": "ORDER"}}},
        fallback_answer=lambda *_: {"status": "empty", "message": "결과가 없어요."},
    )
    assert fb_empty["items"] == [] and fb_empty["notes"] == ["결과가 없어요."]

    fb_value = graph.query_graph(
        "s-1", "평균 경력", prior, result_people=["V0071"],
        ask=lambda *_: {"status": "ready", "session": "t", "notes": [],
                        "result": {"mode": "new", "blocks": [], "answer_shape": {"type": "find"}, "fallback": {"reason": "AGG"}}},
        fallback_answer=lambda *_: {"status": "ok", "shape": {"type": "value"}, "rows": [{"value": 5.2}], "total": 1},
    )
    assert fb_value["items"] == [] and fb_value["notes"] == [graph.NO_PEOPLE_NOTE]


def test_graph_query_session_not_found_deadline_and_validation(env, monkeypatch):
    redis = env
    seed_session(redis, "s-1", "u1")

    for sid, uid in [("없는-세션", "u1"), ("s-1", "u2")]:
        body = server.GraphQuery(session_id=sid, question="이 중 React", user_id=uid)
        status, got, bg = post_graph(body)
        assert (status, got) == (404, {"error": "SESSION_NOT_FOUND"})
        assert bg.tasks == []

    redis.set(server.SESSION_KEY.format("legacy"), json.dumps({"decomposed": output(SKT), "user_id": "u1"}), TTL)
    legacy_body = server.GraphQuery(session_id="legacy", question="이 중 React", user_id="u1")
    status, got, bg = post_graph(legacy_body)
    assert (status, got) == (404, {"error": "SESSION_NOT_FOUND"})
    assert bg.tasks == []

    with pytest.raises(ValidationError):
        server.GraphQuery(session_id="s-1", question="a" * 501, user_id="u1")
    with pytest.raises(ValidationError):
        server.GraphQuery(session_id="s-1", question="q", result_people=[f"V{i:04d}" for i in range(501)], user_id="u1")
    for bad_list in ([""], [" "], ["C0001"], ["V/1"]):
        with pytest.raises(ValidationError):
            server.GraphQuery(session_id="s-1", question="q", result_people=bad_list, user_id="u1")
        with pytest.raises(ValidationError):
            server.GraphQuery(session_id="s-1", question="q", excluded=bad_list, user_id="u1")

    # 제한 시간 초과 시 502, BackgroundTasks에 touch 미등록
    monkeypatch.setattr(server, "DEADLINE_SECONDS", 0.05)
    monkeypatch.setattr(server.pipeline, "ask", lambda *a: time.sleep(0.25) or {"status": "end", "message": "x"})
    body = server.GraphQuery(session_id="s-1", question="이 중 React", user_id="u1")
    status, got, bg = post_graph(body)
    assert (status, got) == (502, {"error": "UPSTREAM_FAILED"})
    assert bg.tasks == []
    time.sleep(0.3)


def test_decide_scope_rules():
    assert graph.decide_scope("이 중 React를 써 본 사람", "new") == "result"
    assert graph.decide_scope("이중 React 써 본 사람", "new") == "result"
    assert graph.decide_scope("이들 중 AWS 경험자", "new") == "result"
    assert graph.decide_scope("결과에서 PM만", "new") == "result"
    assert graph.decide_scope("React도 해 본 사람", "continue") == "result"
    # 기술·역할 조건만 바꾸는 이어 묻기 및 전체 범위 부정은 result 유지
    assert graph.decide_scope("React 말고 Vue 써 본 사람", "continue") == "result"
    assert graph.decide_scope("이 중 PM을 한 사람 말고 PL을 한 사람", "continue") == "result"
    assert graph.decide_scope("회사 전체 말고 이 중 React 경험자", "new") == "result"
    # 오탐 방지 ('이중화', '이분법', '이분 탐색', '상위 사람')
    assert graph.decide_scope("DB 이중화 경험 있는 사람", "new") == "all"
    assert graph.decide_scope("이중화 경험자", "new") == "all"
    assert graph.decide_scope("이분 탐색 알고리즘 경험자", "new") == "all"
    assert graph.decide_scope("이분법 사고", "new") == "all"
    assert graph.decide_scope("상위 사람 10명", "new") == "all"
    # 인물 집합 제외 표현('말고', '대신', '빼고', '제외하고') 및 전체 범위는 all
    assert graph.decide_scope("이 사람들 말고 다른 사람", "continue") == "all"
    assert graph.decide_scope("이 사람들 빼고 React 경험자", "continue") == "all"
    assert graph.decide_scope("이 인원을 제외하고 Java 경험자", "new") == "all"
    assert graph.decide_scope("전체에서 React 써 본 사람", "continue") == "all"
    assert graph.decide_scope("SOFA를 함께 한 사람", "new") == "all"


# ---------------------------------------------------------------- 3. GET /graph/people/{person_id}/projects

def fake_person_run(exists=True, skills=(), in_house=(), pre_hire=(), names=None):
    names = names or {}

    def run(cypher, params):
        if cypher == graph.PERSON_EXISTS:
            return [{"id": params["id"]}] if exists else []
        if cypher == graph.PERSON_SKILLS:
            return [{"name": s} for s in skills]
        if cypher == graph.PERSON_IN_HOUSE:
            return list(in_house)
        if cypher == graph.PERSON_PRE_HIRE:
            return list(pre_hire)
        if cypher == graph.ROLE_SKILL_NAMES:
            return [{"id": cid, "name": names[cid]} for cid in params["ids"] if cid in names]
        return []

    return run


def test_person_projects_full_history_program_and_pre_hire():
    """진행 중 → 종료일 최근 순 → 기간 없음 순 정렬, 중복 고객사 제거, 사업 필터, 입사 전 code=None·in_house=False."""
    assert "COUNT { (:Project)-[:IN_PROGRAM]->(g) } > 1" in graph.PERSON_IN_HOUSE

    run = fake_person_run(
        skills=["프로젝트 계획 수립", "Java", "Oracle"],
        in_house=[
            {
                "code": "P0768", "name": "KEPLA 1차",
                "props": {"start": Date(2022, 1, 1), "end": Date(2022, 12, 31),
                          "role_ids": ["R0001"], "tech_ids": ["S0001"],
                          "source_name": "22년 KEPLA 1차 구축 PJT"},
                "program": [{"id": "B0012", "order": 1}],
                "client": [{"code": "C0002", "name": "SK하이닉스"}],
            },
            {
                "code": "P0768", "name": "KEPLA 1차",
                "props": {"start": Date(2023, 1, 1), "end": Date(2023, 3, 31),
                          "role_ids": ["R0002"], "tech_ids": ["S0002"]},
                "program": [{"id": "B0012", "order": 1}],
                "client": [{"code": "C0002", "name": "SK하이닉스"}],
            },
            {
                "code": "P0900", "name": "KEPLA 2차",
                "props": {"start": Date(2025, 6, 1), "end": None,
                          "role_ids": ["R0001"], "tech_ids": ["S0001"]},
                "program": [{"id": "B0012", "order": 2}],
                "client": [{"code": "C0002", "name": "SK하이닉스"}],
            },
            {
                "code": "P1007", "name": "기간 미상 프로젝트",
                "props": {"role_ids": ["R0003"], "tech_ids": []},
                "program": [{"id": "B0099", "order": None}],
                "client": [{"code": "C0001", "name": "SK텔레콤"}],
            },
        ],
        pre_hire=[
            {
                "client_code": "C0045", "client_name": "삼성전자",
                "props": {"start": Date(2019, 1, 1), "end": Date(2020, 12, 31),
                          "role_ids": ["R0002"], "tech_ids": ["S0001"]},
            },
            {
                "client_code": "C0045", "client_name": "삼성전자",
                "props": {"start": Date(2017, 1, 1), "end": Date(2018, 6, 30),
                          "role_ids": ["R0001"], "tech_ids": ["S0002"]},
            },
        ],
        names={"R0001": "PM", "R0002": "PL", "R0003": "PMO", "S0001": "Java", "S0002": "Oracle"},
    )

    got = graph.person_projects("V0067", program_code="B0012", run=run)
    assert got["person_id"] == "V0067"
    assert got["reason"] is None
    assert got["skills"] == ["프로젝트 계획 수립", "Java", "Oracle"]
    assert [(h["code"], h["in_house"]) for h in got["history"]] == [
        ("P0900", True),
        ("P0768", True),
        (None, False),
        (None, False),
        ("P1007", True),
    ]
    assert [p["code"] for p in got["program_projects"]] == ["P0900", "P0768"]
    assert got["clients"] == [
        {"code": "C0002", "name": "SK하이닉스"},
        {"code": "C0045", "name": "삼성전자"},
        {"code": "C0001", "name": "SK텔레콤"},
    ]
    p0768 = got["history"][1]
    assert p0768 == {
        "code": "P0768",
        "in_house": True,
        "name": "KEPLA 1차",
        "phase": "1차",
        "period": {"from": "2022-01", "to": "2023-03"},
        "role": "PM, PL",
        "skills": ["Java", "Oracle"],
        "source_name": "22년 KEPLA 1차 구축 PJT",
    }
    assert got["history"][0]["period"] == {"from": "2025-06", "to": None}
    assert got["history"][2]["name"] == "삼성전자 (입사 전)" and got["history"][2]["phase"] is None
    assert got["history"][2]["code"] is None and got["history"][2]["in_house"] is False
    assert got["history"][4]["phase"] is None and got["history"][4]["period"] is None
    for hr_field in ("employeeNo", "employee_no", "team", "job", "grade", "joined", "joinType", "certificates"):
        assert hr_field not in got

    no_prog = graph.person_projects("V0067", program_code=None, run=run)
    assert no_prog["program_projects"] == []


@pytest.mark.parametrize("bad_id", ["C0001", "V9999"])
def test_person_projects_not_found(bad_id):
    with pytest.raises(graph.NotFound):
        graph.person_projects(bad_id, run=fake_person_run(exists=False))


def test_person_projects_endpoint_session_and_errors(env, monkeypatch):
    redis = env
    seed_session(redis, "s-1", "u1")
    monkeypatch.setattr(
        graph, "person_projects",
        lambda pid, program_code=None: {
            "person_id": pid, "clients": [], "skills": [], "reason": None, "program_projects": [], "history": [],
        },
    )

    monkeypatch.delenv("REDIS_URL")
    assert call_result(server.get_person_projects("V0067", user_id="u1"))[0] == 200

    monkeypatch.setenv("REDIS_URL", "redis://test")
    assert call_result(server.get_person_projects("V0067", user_id="u1", session_id="s-1"))[0] == 200
    assert call_result(server.get_person_projects("V0067", user_id="u2", session_id="s-1")) == (
        404, {"error": "SESSION_NOT_FOUND"},
    )
    assert call_result(server.get_person_projects("V0067", user_id="u1", session_id=" ")) == (
        404, {"error": "SESSION_NOT_FOUND"},
    )
    assert call_result(server.get_person_projects("V0067", user_id="u1", session_id="missing")) == (
        404, {"error": "SESSION_NOT_FOUND"},
    )

    monkeypatch.setattr(graph, "person_projects", lambda *a, **kw: (_ for _ in ()).throw(graph.NotFound("V9999")))
    assert call_result(server.get_person_projects("V9999", user_id="u1")) == (404, {"error": "NOT_FOUND"})

    monkeypatch.setenv("INTERNAL_API_TOKEN", "secret")
    assert call_result(server.get_person_projects("V0067", user_id="u1", x_internal_token="bad")) == (
        401, {"error": "UNAUTHORIZED"},
    )


def test_person_projects_tells_current_work(env, monkeypatch):
    """지금 투입 상태는 결과 카드와 같은 이력으로 정한다. 이력을 아직 못 읽었으면 칸을 빼서 투입 중이 아닌 것과 구분한다."""
    items = [{"code": code, "name": f"가상 사업 {code}"} for code in ("P1", "P2", None)]
    monkeypatch.setattr(graph, "person_projects", lambda pid, program_code=None: {"person_id": pid, "history": items})
    assert not {"busy", "current_projects", "next_start"} & call_result(server.get_person_projects("V1", user_id="u1"))[1].keys()

    def row(person, project, end, start="2026-01-01"):
        return {"person": person, "id": f"{person}-{project}", "start": start, "end": end, "months": None, "role": [], "tech": [], "project": project}

    people = [{"id": p, "name": p, "hire": None, "career": None} for p in ("V1", "V2")]
    projects = [{"id": p, "start": None, "end": None, "client": [], "domain": [], "program": []} for p in ("P1", "P2")]
    lines = [row("V1", "P1", "2027-03-31"), row("V1", "P2", "2026-12-01"), row("V2", "P2", "2026-12-01"), row("V2", "P1", None, "2027-01-15")]
    monkeypatch.setattr(history, "_held", ("판", history.history(people, projects, lines, [])))
    got = [call_result(server.get_person_projects(p, user_id="u1"))[1] for p in ("V1", "V2")]
    assert [(g["busy"], g["current_projects"], g["next_start"]) for g in got] == [
        ("2027-03까지 투입 예정", ["가상 사업 P1"], None), (None, [], "2027-01")]  # 오늘 끝나는 일은 뺀다

    monkeypatch.setattr(server, "base_date", lambda: (_ for _ in ()).throw(ServiceUnavailable("끊김")))
    status, detail = call_result(server.get_person_projects("V1", user_id="u1"))  # 투입 상태를 못 읽어도 상세는 나온다
    assert status == 200 and "busy" not in detail and detail["history"] == items


# ---------------------------------------------------------------- 4. Neo4j 실연결 정렬·절단 검증 (읽기 전용)

def test_neighbors_live_neo4j_sort_and_limit():
    """Neo4j 접속 가능 시 실제 그래프에서 이웃 정렬(기준월 내림차순·id 오름차순)과 limit 절단을 검증한다."""
    from cypher_conversion.graph_format import ym
    from cypher_conversion.run import run_cypher

    try:
        rows = run_cypher(
            f"""MATCH (p:Person)-[:{graph.EDGE_PATTERN}]-(m)
WHERE m.id IS NOT NULL AND m.id <> p.id
  AND (m:Person OR m:Project OR m:Program OR m:Client OR m:Domain OR m:Skill)
WITH p, count(DISTINCT m) AS deg
WHERE deg >= 3
RETURN p.id AS id, deg ORDER BY p.id LIMIT 1""",
            {},
        )
    except Exception as e:
        pytest.skip(f"Neo4j에 접속할 수 없어 건너뜀: {type(e).__name__}")
    if not rows:
        pytest.skip("이웃 3개 이상인 Person 노드가 없어 건너뜀")

    pid = rows[0]["id"]
    all_nb = graph.neighbors(pid, limit=200, today="2026-12-01")
    cut_nb = graph.neighbors(pid, limit=2, today="2026-12-01")
    assert cut_nb["total"] == all_nb["total"] >= 3
    assert cut_nb["truncated"] is True
    assert [n["id"] for n in cut_nb["nodes"]] == [n["id"] for n in all_nb["nodes"][:3]]

    # 같은 기준월이면 id 오름차순, 기준월 없는 이웃은 뒤로 정렬되는지 확인
    raw_rows = run_cypher(
        f"""MATCH (n:Person {{id: $id}})-[:{graph.EDGE_PATTERN}]-(m)
WHERE m.id IS NOT NULL AND m.id <> n.id
  AND (m:Person OR m:Project OR m:Program OR m:Client OR m:Domain OR m:Skill)
WITH DISTINCT m
OPTIONAL MATCH (m)-[:PARTICIPATED_IN]->(pj:Project) WHERE m:Person AND pj.end IS NOT NULL
WITH m, max(pj.end) AS person_end
OPTIONAL MATCH (gj:Project)-[:IN_PROGRAM]->(m) WHERE m:Program AND gj.end IS NOT NULL
WITH m, person_end, max(gj.end) AS program_end
RETURN m.id AS id,
  CASE WHEN m:Project THEN m.end WHEN m:Program THEN program_end WHEN m:Person THEN person_end ELSE null END AS ref_end""",
        {"id": pid},
    )
    expected = sorted(
        raw_rows,
        key=lambda r: (1, 0, 0, r["id"]) if ym(r["ref_end"]) is None else (0, -int(ym(r["ref_end"])[:4]), -int(ym(r["ref_end"])[5:7]), r["id"]),
    )
    assert [n["id"] for n in cut_nb["nodes"][1:]] == [r["id"] for r in expected[:2]]
