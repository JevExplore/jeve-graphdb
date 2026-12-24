"""LLM 키 없이 도는 녹화 응답 모드 (#198). 이름과 사전은 가상 데이터(tests/fixtures/synthetic.py)를 쓴다."""
import json
import os
import subprocess
import sys
from collections import Counter

import pytest

from agent import examples, history, server
from cypher_conversion.build import build_cypher
from graph_load.rds import read_csv_dir
from query_normalization import data, jev, pipeline, recorded
from query_normalization.decompose import default_client
from scripts import check_ranking
from tests.fixtures import synthetic
from tests.test_agent import FakeRedis, question, refine
from text2cypher.answer import answer

TODAY = "2026-12-01"  # 평가 질문의 "올해" 기준
CASES = {c["id"]: c for name in recorded.CASE_FILES
         for c in json.loads((recorded.ROOT / "tests" / name).read_text(encoding="utf-8"))["cases"]}


@pytest.fixture(scope="module")
def n_data(tmp_path_factory):
    return synthetic.build(tmp_path_factory.mktemp("recorded")) / "n_data"


@pytest.fixture(autouse=True)
def mode(monkeypatch, n_data):
    monkeypatch.setenv("LLM_MODE", "recorded")
    for name in recorded.KEYS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(data, "data_dir", lambda: n_data)
    before = data.version.set(object())  # cached 함수가 다른 테스트의 명단, 사전을 쓰지 않게
    yield
    data.version.reset(before)


def ask(case_id, sessions):
    case, previous = CASES[case_id], None
    if "previous" in case:
        previous = ask(case["previous"], sessions)["session"]
    return pipeline.ask(case["question"], previous, sessions, TODAY)


def test_every_recorded_question_ends_or_searches():
    """정답이 있는 질문은 오류 없이 검색 조건이 되거나 안내로 끝난다. 대부분은 LLM 없이 Cypher까지 만들어진다."""
    searchable = 0
    for case_id in CASES:
        got = ask(case_id, {})
        if got["status"] == "end":
            assert got["message"] in (recorded.NO_LLM, recorded.NO_JEV) or "데이터에 없어요" in got["message"], case_id
        elif not got["result"]["fallback"]:
            build_cypher(got["result"], TODAY)
            searchable += 1
    assert searchable >= 95


def test_every_condition_can_be_removed():
    """정답이 있는 질문마다 조건을 하나씩 빼도 LLM, Jev 없이 Cypher가 만들어진다 (#212). 하나뿐인 조건은 빼면 전원이라 안 나온다."""
    removed = 0
    for case_id in CASES:
        sessions = {}
        got = ask(case_id, sessions)
        if got["status"] == "end" or got["result"]["fallback"]:
            continue
        for change in pipeline.removable(sessions[got["session"]]):
            build_cypher(change["result"], TODAY)
            assert change["label"] and change["result"]["blocks"] != got["result"]["blocks"], case_id
            removed += 1
    assert removed >= 100


def test_unknown_question_tells_why():
    assert pipeline.ask("바리스타 경력 있는 사람", None, {}, TODAY) == {
        "status": "end", "reason": None, "message": recorded.NO_ANSWER}


def test_follow_up_needs_its_previous_question():
    """D37 "몇 명이야?"는 앞 질문(D01)이 있어야 뜻이 정해진다."""
    sessions = {}
    assert ask("D37", sessions)["result"]["mode"] == "continue"
    assert pipeline.ask(CASES["D37"]["question"], None, {}, TODAY)["message"] == recorded.NO_ANSWER
    other = ask("D06", sessions)["session"]  # 다른 질문 뒤에 물으면 적어 둔 정답이 없다
    assert pipeline.ask(CASES["D37"]["question"], other, sessions, TODAY)["message"] == recorded.NO_ANSWER


def test_answers_are_not_shared():
    """돌려준 결과를 pipeline이 고쳐도 다음 답이 바뀌지 않는다."""
    first = recorded.decompose(CASES["D01"]["question"])
    first["blocks"].clear()
    assert recorded.decompose(CASES["D01"]["question"])["blocks"]


def test_text2cypher_question_needs_key():
    ready = {"question": "질문", "names": [], "blocks": [], "answer_shape": {"type": "find"}, "fallback": {"reason": "PATH"}}
    got = answer(ready, TODAY)
    assert got["status"] == "failed" and got["message"] == recorded.NO_LLM


def test_models_are_never_called():
    with pytest.raises(recorded.NeedsKey):
        default_client()
    with pytest.raises(recorded.NeedsKey):
        jev.ask({}, {})


@pytest.mark.parametrize("conditions, expected", [
    (None, None), ("2차", ["P2"]), ("고도화", ["P3"]), ("KEPLA", None),
])
def test_program_members(conditions, expected):
    names = {"P1": "KEPLA 1차", "P2": "KEPLA 2차", "P3": "KEPLA 고도화"}
    assert recorded.members(conditions, names) == expected


def test_program_members_unknown_condition():
    with pytest.raises(recorded.NeedsKey):
        recorded.members("22년", {"P1": "KEPLA 1차"})


@pytest.mark.parametrize("found", [True, False])
def test_server_stops_without_answer_files(tmp_path, found):
    """정답 파일이 없는 배포 이미지에서 이 모드로 띄우면 시작하다 멈추고, 무엇이 없는지 보인다."""
    code = "from pathlib import Path; from query_normalization import recorded; "
    code += "" if found else f"recorded.ROOT = Path({str(tmp_path)!r}); "
    got = subprocess.run([sys.executable, "-c", code + "import agent.server"], cwd=recorded.ROOT, capture_output=True, text=True,
                         env={**os.environ, "LLM_MODE": "recorded"})
    assert (got.returncode == 0) == found
    assert found or "decompose_cases.json" in got.stderr


def test_keys_are_optional_only_in_this_mode(monkeypatch):
    for name in server.REQUIRED:
        if name not in recorded.KEYS:
            monkeypatch.setenv(name, "x")
    assert server.missing_settings(server.REQUIRED) == []
    monkeypatch.setenv("LLM_MODE", "")
    assert server.missing_settings(server.REQUIRED) == list(recorded.KEYS)


def test_mode_check_leaves_settings_alone(monkeypatch, tmp_path):
    """.env에 키가 있는 컴퓨터에서도 테스트가 지운 키가 되살아나지 않는다. enabled()가 .env를 다시 읽으면 여기서 걸린다."""
    (tmp_path / ".env").write_text("OPENAI_API_KEY=from-file\n", encoding="utf-8")
    monkeypatch.setattr(recorded, "ROOT", tmp_path)
    assert recorded.enabled() and "OPENAI_API_KEY" not in os.environ


def test_loader_import_reads_no_settings():
    """적재(graph_load.load)도 이 모듈을 거친다. import할 때 .env를 읽으면 --live가 셸이 아니라 .env의 PG*로 RDS에 붙는다."""
    code = "import sys, dotenv; dotenv.load_dotenv = lambda *a, **kw: sys.exit('.env를 읽음'); import graph_load.load"
    got = subprocess.run([sys.executable, "-c", code], cwd=recorded.ROOT, capture_output=True, text=True)
    assert got.returncode == 0, got.stderr


# ---------------------------------------------------------------- 가상 데이터를 적재한 Neo4j에서 질문부터 근거 그래프까지

@pytest.fixture
def search(monkeypatch):
    from cypher_conversion.run import run_cypher
    try:
        loaded = run_cypher("MATCH (m:Meta) RETURN m.source AS source", {})
    except Exception as e:  # 접속 정보 없음, 서버 꺼짐
        pytest.skip(f"Neo4j에 접속할 수 없어 건너뜀: {type(e).__name__}")
    if [m["source"] for m in loaded] != ["synthetic"]:
        pytest.skip("가상 데이터를 적재한 그래프가 아니라 건너뜀")
    redis = FakeRedis()
    monkeypatch.setattr(server, "store", lambda: redis)
    for name in ("DATA_DIR", "REDIS_URL"):  # 실제 접속은 위에서 바꿨고, 설정이 있는지만 본다
        monkeypatch.setenv(name, "x")
    monkeypatch.delenv("INTERNAL_API_TOKEN", raising=False)
    return question


def test_search_with_follow_up_on_graph(search):
    """R01 "자바 최소 5년 이상" 다음에 "그중에 제2금융 경험 있는 사람만"(R29). 이어 물은 결과는 앞 결과 안에 있다."""
    status, first = search(CASES["R01"]["question"])
    assert status == 200 and first["status"] == "ready" and first["people"]
    status, second = search(CASES["R29"]["question"], first["session_id"])
    assert status == 200 and second["status"] == "ready" and second["people"]
    assert {r["person_id"] for r in second["rows"]} < {r["person_id"] for r in first["rows"]}


def test_searchable_questions_on_graph(search):
    """LLM 없이 Cypher까지 만들어지는 처음 묻는 질문은 모두 오류 없이 답하고, 대부분은 사람이 나온다."""
    answered = found = 0
    for case_id, case in CASES.items():
        if "previous" in case or case["expected"]["fallback"]:
            continue
        status, got = search(case["question"])
        assert status == 200, case_id
        if got["status"] == "ready":
            answered += 1
            # 몇 명인지 묻는 질문은 0이어도 한 줄이 와서 값까지 본다
            found += bool(got["rows"]) and bool(got["rows"][0].get("people", got["rows"][0].get("count", 1)))
    assert answered >= 80 and found >= 70, (answered, found)


def test_recommended_order_on_graph(search, monkeypatch, n_data):
    """그래프에서 읽은 이력이 적재한 표와 같고, 그 이력으로 정렬해도 찾은 사람은 그대로다 (#215)."""
    known, made = history.read(), check_ranking.from_tables(read_csv_dir(n_data.parent / "rds"))
    assert known.people == made.people and Counter(known.table.lines) == Counter(made.table.lines)
    by_name = search(CASES["R01"]["question"])[1]
    monkeypatch.setattr(history, "_held", ("판", known))
    got = search(CASES["R01"]["question"])[1]
    assert (by_name["order"], got["order"]) == ("name", "recommended")
    for period in ("all", "y1", "y3", "y5"):
        assert sorted(got["periods"][period]["person_ids"]) == sorted(by_name["periods"][period]["person_ids"]), period
    assert all(r["reasons"] for r in got["rows"]) and [p["person_id"] for p in got["people"]] == [r["person_id"] for r in got["rows"]]


def test_buttons_match_what_they_say_on_graph(search, monkeypatch):
    """미리 알려 준 인원이 눌러서 다시 검색한 인원과 같다. 정렬 기준을 바꿔도 사람은 그대로다 (#222). 사람 찾기 질문 전체에서 본다."""
    monkeypatch.setattr(history, "_held", ("판", history.read()))
    checked = Counter()
    for case_id, case in CASES.items():
        if "previous" in case or case["expected"]["fallback"]:
            continue
        got = search(case["question"])[1]
        if got["status"] != "ready" or got["shape"]["type"] != "find":
            continue
        people = set(got["periods"]["all"]["person_ids"]) if got["periods"] else {r["person_id"] for r in got["rows"]}
        for button in got["suggestions"]:
            status, less = refine(got["session_id"], add=button["key"])
            assert status == 200 and less["total"] == button["total"] and less["question"] == f"{button['label']}만 보기", (case_id, button)
            assert {r["person_id"] for r in less["rows"]} <= people or got["total"] > 100, case_id
            checked["add"] += 1
        for button in got["orders"]:
            status, same = refine(got["session_id"], order=button["key"])
            assert status == 200 and same["total"] == got["total"], (case_id, button)
            assert got["total"] > 100 or {r["person_id"] for r in same["rows"]} == people, (case_id, button)
            assert [b["key"] for b in same["orders"] if b["selected"]] == [button["key"]], (case_id, button)
            checked[button["key"].partition(":")[0]] += 1
        for near in got["near"]:
            less = refine(got["session_id"], near["missing"])[1]
            assert near["person_id"] in {r["person_id"] for r in less["rows"]} - people or less["total"] > 100, (case_id, near)
            checked["near"] += 1
    assert min(checked[k] for k in ("add", "default", "name", "free", "tech", "near")) > 0, checked


def test_examples_find_people_on_graph(search, monkeypatch):
    """예시 질문은 LLM 없이 열리고 사람이 나온다 (#222). 날마다 이름이 바뀌니 한 주 치를 본다."""
    monkeypatch.setenv("RULE_DECOMPOSE", "on")
    monkeypatch.setattr(history, "_held", ("판", history.read()))
    for day in range(1, 8):
        found = examples.questions(f"2026-12-{day:02}")
        assert found
        for text in found:
            status, got = search(text)
            assert status == 200 and got["status"] == "ready" and got["total"] >= 5, text


def test_removed_condition_matches_its_count_on_graph(search):
    """조건을 하나 빼거나 넓히면, 미리 알려 준 인원과 다시 검색한 인원이 같다 (#212, #222)."""
    empty = checked = 0
    for case_id, case in CASES.items():
        if "previous" in case or case["expected"]["fallback"]:
            continue
        got = search(case["question"])[1]
        if got["status"] != "ready" or not got["conditions"]:
            continue
        empty += 1
        for condition in got["conditions"]:
            status, less = refine(got["session_id"], condition["key"])
            assert status == 200, case_id
            assert less["question"] == (f"{condition['label']} 대신 {condition['broader']} 전체로 보기" if condition["broader"]
                                        else f"{condition['label']} 조건 빼기"), case_id
            total = less["rows"][0]["count"] if less["shape"]["type"] == "count" else less["total"]
            limit = less["shape"].get("n", condition["total"])  # 순위는 n명까지만 온다
            assert total == min(condition["total"], limit), (case_id, condition)
            checked += 1
    assert empty and checked, (empty, checked)
