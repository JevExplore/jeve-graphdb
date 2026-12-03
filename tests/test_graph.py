"""그래프 조회 API 3종 단위 테스트 (#107, #77)."""
import json
import os
import time

import pytest
from fastapi.responses import JSONResponse
from neo4j.exceptions import ServiceUnavailable
from neo4j.time import Date

from agent import graph, server
from tests.test_agent import FakeRedis, SKT, TTL, output


def call_result(got):
    return (got.status_code, json.loads(got.body)) if isinstance(got, JSONResponse) else (200, got)


@pytest.fixture
def env(monkeypatch):
    redis = FakeRedis()
    for key in server.REQUIRED:
        monkeypatch.setenv(key, os.environ.get(key) or "test")
    monkeypatch.delenv("INTERNAL_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "store", lambda: redis)
    monkeypatch.setattr(server, "run_cypher", lambda *_: [{"day": Date(2026, 12, 1)}])
    return redis


# ---------------------------------------------------------------- 1. GET /graph/nodes/{id}/neighbors

def fake_neighbor_run(exists=True, neighbor_rows=(), rel_rows=(), node_rows_by_label=None, names=None, co_counts=None):
    node_rows_by_label = node_rows_by_label or {}
    names = names or {}
    co_counts = co_counts or {}

    def run(cypher, params):
        if "RETURN n.id AS id LIMIT 1" in cypher:
            return [{"id": params["id"]}] if exists else []
        if "AS ref_end" in cypher:
            return list(neighbor_rows)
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
    """기준월 내림차순 → 같은 월이면 id 오름차순 → 기준월 없음 뒤로(id 오름차순) 자르고 WORKED_WITH 방향 정규화."""
    neighbor_rows = [
        {"id": "S0010", "ref_end": None},
        {"id": "C0002", "ref_end": None},
        {"id": "P0002", "ref_end": Date(2025, 11, 28)},
        {"id": "P0001", "ref_end": Date(2025, 11, 1)},   # P0002와 같은 2025-11 → id 오름차순으로 P0001이 먼저
        {"id": "V0001", "ref_end": Date(2026, 3, 15)},   # 가장 최근
        {"id": "B0001", "ref_end": Date(2024, 6, 30)},
    ]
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
    run = fake_neighbor_run(
        neighbor_rows=neighbor_rows,
        rel_rows=rel_rows,
        node_rows_by_label=node_rows,
        names={"R0001": "PM", "S0010": "React", "P0001": "프로젝트1"},
        co_counts={("V0067", "P0001"): 3},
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


def test_neighbors_undated_tiebreaker_and_empty_neighbors():
    """기준월 없는 이웃끼리는 id 오름차순, 이웃이 없으면 중심 노드만 반환."""
    rows = [{"id": "S0002", "ref_end": None}, {"id": "C0001", "ref_end": None}, {"id": "D0001", "ref_end": None}]
    assert [r["id"] for r in sorted(rows, key=graph.neighbor_sort_key)] == ["C0001", "D0001", "S0002"]

    run = fake_neighbor_run(
        neighbor_rows=[],
        node_rows_by_label={
            "Person": [{"id": "V0067", "name": "김민수", "start": None, "hire": None,
                        "project_count": 0, "colleague_count": 0, "top_skills": []}],
        },
    )
    got = graph.neighbors("V0067", limit=50, today="2026-12-01", run=run)
    assert [n["id"] for n in got["nodes"]] == ["V0067"]
    assert got["edges"] == [] and got["total"] == 0 and got["truncated"] is False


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


def test_graph_query_result_scope_and_session_preserved(env, monkeypatch):
    redis = env
    seed_session(redis, "s-1", "u1")

    def fake_ask(q, prev, sessions):
        assert prev == "s-1"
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

    monkeypatch.setattr(server.pipeline, "ask", fake_ask)
    monkeypatch.setattr(server, "run", lambda result, today: [
        {"person_id": "V0071", "person_name": "이성진"},
        {"person_id": "V0090", "person_name": "숨김인물"},
        {"person_id": "V0999", "person_name": "결과밖인물"},
    ])
    monkeypatch.setattr(server, "evidence_graph", lambda result, ids, today: {
        "nodes": [
            {"id": "V0071", "kind": "person", "name": "이성진", "attrs": {}},
            {"id": "S0120", "kind": "skill", "name": "React", "attrs": {}},
        ],
        "edges": [
            {"id": "V0071-HAS_SKILL-S0120", "type": "HAS_SKILL", "source": "V0071", "target": "S0120", "attrs": {}},
        ],
        "paths": {"V0071": ["V0071-HAS_SKILL-S0120"]},
        "truncated": False,
    })

    body = server.GraphQuery(
        session_id="s-1",
        question="이 중 React를 써 본 사람",
        result_people=["V0067", "V0071", "V0090"],
        excluded=["V0090"],
        user_id="u1",
    )
    status, got = call_result(server.post_graph_query(body, x_internal_token=None))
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
    # 원래 세션의 질문·분해 결과는 덮어쓰지 않고 유지되며 새 임시 세션도 저장하지 않음
    assert set(redis.data) == {server.SESSION_KEY.format("s-1")}
    assert redis.session("s-1")["question"] == "SKT 프로젝트 한 사람"


def test_graph_query_all_scope_excludes_hidden_from_items_and_evidence():
    prior = {"question": "SOFA 사업 PM", "decomposed": output(SKT)}

    def fake_ask(q, prev, sessions):
        return {
            "status": "ready",
            "session": "tmp",
            "notes": [],
            "result": {"mode": "new", "blocks": [{"type": "worked_with"}], "answer_shape": {"type": "find"}, "fallback": None},
        }

    def fake_ev(result, ids, today):
        assert ids == ["V0071", "V0200"]
        return {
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
        }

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
    assert [i["person_id"] for i in got["items"]] == ["V0071", "V0200"]
    assert [i["in_result"] for i in got["items"]] == [True, False]
    assert got["items"][0]["label"] == "이성진 — 김민수와 협업"
    assert got["items"][0]["edge_ids"] == ["V0067-WORKED_WITH-V0071"]
    assert "V0090" not in {n["id"] for n in got["evidence"]["nodes"]}
    assert all("V0090" not in (e["source"], e["target"]) for e in got["evidence"]["edges"])
    assert any("500" in note for note in got["notes"])


def test_graph_query_end_and_count_and_fallback():
    prior = {"question": "SKT 프로젝트 한 사람", "decomposed": output(SKT)}

    end_got = graph.query_graph(
        "s-1", "이 중 없는기술", prior, result_people=["V0071"],
        ask=lambda *_: {"status": "end", "message": "목록에 없어요."},
    )
    assert end_got == {"scope": "result", "notes": ["목록에 없어요."], "items": [], "evidence": {"nodes": [], "edges": []}}

    # count 질문도 인물 목록과 근거를 반환하고 인원 수 note 추가
    count_got = graph.query_graph(
        "s-1", "이 중 React 써 본 사람 몇 명", prior, result_people=["V0071", "V0072"],
        ask=lambda *_: {"status": "ready", "session": "t", "notes": [],
                        "result": {"mode": "continue", "blocks": [], "answer_shape": {"type": "count"}, "fallback": None}},
        run_query=lambda q, _: [{"person_id": "V0071", "person_name": "이성진"}] if q["answer_shape"]["type"] == "find" else [],
        build_evidence=lambda q, ids, _: {"nodes": [{"id": "V0071", "kind": "person", "name": "이성진", "attrs": {}}],
                                          "edges": [], "paths": {"V0071": []}, "truncated": False},
    )
    assert [i["person_id"] for i in count_got["items"]] == ["V0071"]
    assert any("1명" in n for n in count_got["notes"])

    # fallback empty → notes에 안내, 빈 결과
    fb_empty = graph.query_graph(
        "s-1", "가장 최근 투입자", prior, result_people=["V0071"],
        ask=lambda *_: {"status": "ready", "session": "t", "notes": [],
                        "result": {"mode": "new", "blocks": [], "answer_shape": {"type": "find"}, "fallback": {"reason": "ORDER"}}},
        fallback_answer=lambda *_: {"status": "empty", "message": "결과가 없어요."},
    )
    assert fb_empty["items"] == [] and fb_empty["notes"] == ["결과가 없어요."]


def test_graph_query_session_not_found_and_deadline(env, monkeypatch):
    redis = env
    seed_session(redis, "s-1", "u1")

    # 없는 세션 / 다른 사용자 세션 / 옛 세션(question 없음)
    for sid, uid in [("없는-세션", "u1"), ("s-1", "u2")]:
        body = server.GraphQuery(session_id=sid, question="이 중 React", user_id=uid)
        assert call_result(server.post_graph_query(body, x_internal_token=None)) == (404, {"error": "SESSION_NOT_FOUND"})

    redis.set(server.SESSION_KEY.format("legacy"), json.dumps({"decomposed": output(SKT), "user_id": "u1"}), TTL)
    legacy_body = server.GraphQuery(session_id="legacy", question="이 중 React", user_id="u1")
    assert call_result(server.post_graph_query(legacy_body, x_internal_token=None)) == (404, {"error": "SESSION_NOT_FOUND"})

    # 제한 시간 초과 시 502, 세션 저장 호출 안 됨
    saved = []
    monkeypatch.setattr(server, "save", lambda *a: saved.append(a))
    monkeypatch.setattr(server, "DEADLINE_SECONDS", 0.05)
    monkeypatch.setattr(server.pipeline, "ask", lambda *a: time.sleep(0.25) or {"status": "end", "message": "x"})
    body = server.GraphQuery(session_id="s-1", question="이 중 React", user_id="u1")
    assert call_result(server.post_graph_query(body, x_internal_token=None)) == (502, {"error": "UPSTREAM_FAILED"})
    time.sleep(0.3)
    assert saved == []


def test_decide_scope_rules():
    assert graph.decide_scope("이 중 React를 써 본 사람", "new") == "result"
    assert graph.decide_scope("React도 해 본 사람", "continue") == "result"
    assert graph.decide_scope("SKT 말고 KT 한 사람", "continue") == "all"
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
    """진행 중 → 종료일 최근 순 → 기간 없음 순 정렬, 중복 고객사 제거, 사업 필터, 입사 전 이력, 인사 정보 제외."""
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
            # 같은 프로젝트 P0768의 두 번째 참여 줄 → 합쳐짐
            {
                "code": "P0768", "name": "KEPLA 1차",
                "props": {"start": Date(2023, 1, 1), "end": Date(2023, 3, 31),
                          "role_ids": ["R0002"], "tech_ids": ["S0002"]},
                "program": [{"id": "B0012", "order": 1}],
                "client": [{"code": "C0002", "name": "SK하이닉스"}],
            },
            {
                "code": "P0900", "name": "KEPLA 2차",
                "props": {"start": Date(2025, 6, 1), "end": None,  # 진행 중 → 맨 앞
                          "role_ids": ["R0001"], "tech_ids": ["S0001"]},
                "program": [{"id": "B0012", "order": 2}],
                "client": [{"code": "C0002", "name": "SK하이닉스"}],
            },
            {
                "code": "P1007", "name": "기간 미상 프로젝트",
                "props": {"role_ids": ["R0003"], "tech_ids": []},
                "program": [],
                "client": [{"code": "C0001", "name": "SK텔레콤"}],
            },
        ],
        pre_hire=[
            {
                "client_code": "C0045", "client_name": "삼성전자",
                "props": {"start": Date(2019, 1, 1), "end": Date(2020, 12, 31),
                          "role_ids": ["R0002"], "tech_ids": ["S0001"]},
            },
        ],
        names={"R0001": "PM", "R0002": "PL", "R0003": "PMO", "S0001": "Java", "S0002": "Oracle"},
    )

    got = graph.person_projects("V0067", program_code="B0012", run=run)
    assert got["person_id"] == "V0067"
    assert got["reason"] is None
    assert got["skills"] == ["프로젝트 계획 수립", "Java", "Oracle"]
    # 최근 순: P0900(진행 중) → P0768(2023-03) → C0045(입사 전 2020-12) → P1007(기간 없음)
    assert [h["code"] for h in got["history"]] == ["P0900", "P0768", "C0045", "P1007"]
    assert [p["code"] for p in got["program_projects"]] == ["P0900", "P0768"]
    assert got["clients"] == [
        {"code": "C0002", "name": "SK하이닉스"},
        {"code": "C0045", "name": "삼성전자"},
        {"code": "C0001", "name": "SK텔레콤"},
    ]
    p0768 = got["history"][1]
    assert p0768 == {
        "code": "P0768",
        "name": "KEPLA 1차",
        "phase": "1차",
        "period": {"from": "2022-01", "to": "2023-03"},
        "role": "PM, PL",
        "skills": ["Java", "Oracle"],
        "source_name": "22년 KEPLA 1차 구축 PJT",
    }
    assert got["history"][0]["period"] == {"from": "2025-06", "to": None}
    assert got["history"][2]["name"] == "삼성전자 (입사 전)" and got["history"][2]["phase"] is None
    assert got["history"][3]["period"] is None
    for hr_field in ("employeeNo", "employee_no", "team", "job", "grade", "joined", "joinType", "certificates"):
        assert hr_field not in got

    # program_code 생략 시 program_projects는 빈 배열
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

    # session_id 없으면 REDIS_URL 없이도 성공
    monkeypatch.delenv("REDIS_URL")
    assert call_result(server.get_person_projects("V0067", user_id="u1"))[0] == 200

    # session_id 있으면 소유권 확인 (공백·없는 세션·타인 세션 모두 404 SESSION_NOT_FOUND)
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

    # 없는 인물 → 404 NOT_FOUND
    monkeypatch.setattr(graph, "person_projects", lambda *a, **kw: (_ for _ in ()).throw(graph.NotFound("V9999")))
    assert call_result(server.get_person_projects("V9999", user_id="u1")) == (404, {"error": "NOT_FOUND"})

    # 토큰 불일치 → 401 UNAUTHORIZED
    monkeypatch.setenv("INTERNAL_API_TOKEN", "secret")
    assert call_result(server.get_person_projects("V0067", user_id="u1", x_internal_token="bad")) == (
        401, {"error": "UNAUTHORIZED"},
    )
