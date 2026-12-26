"""정렬 기준 버튼, 조건 더하기 추천, 조건이 하나만 안 맞는 사람, 예시 질문 (#222)."""
import copy
import json
import shutil
from contextvars import ContextVar

import pytest
from pydantic import ValidationError

from agent import examples, facets, history, order, server
from query_normalization import data, simple
from tests.test_agent import SKT, output, question, refine
from tests.test_agent import agent as agent  # 다른 파일의 fixture. noqa 없이 쓰려고 이름을 그대로 둔다
from tests.test_cypher import any_of, block, grouped, part, query, v
from tests.test_order import BEFORE, JAVA, KAFKA, KT, PL, PM, PROJECTS, person, worked
from tests.test_order import SKT as SKT_CODE

TODAY = "2026-12-01"
NAMES = [{"label": label, "id": code, "name": name} for label, code, name in (
    ("Role", PM, "PM"), ("Role", PL, "PL"), ("Skill", JAVA, "Java"), ("Skill", KAFKA, "Kafka"), ("Client", SKT_CODE, "SKT"), ("Client", KT, "KT"),
    ("Domain", "D1", "통신"), ("Domain", "D2", "금융"))]
PEOPLE = [person(f"V{n}", name, hire=f"20{10 + n}-01-01") for n, name in enumerate("가나다라마바", 1)]
# 가, 나, 다, 라는 PM이고 가, 나, 다는 Java, 라, 마는 Kafka. 가와 바는 지금 하는 일이 있다. 바는 끝나는 날을 모른다
IN_HOUSE = [
    worked("V1", "P1", "2025-01-01", "2027-03-31", role=[PM], tech=[JAVA]),
    worked("V2", "P1", "2018-01-01", "2020-12-31", role=[PM], tech=[JAVA]),
    worked("V3", "P2", "2024-01-01", "2024-12-31", role=[PM], tech=[JAVA]),
    worked("V4", "P2", "2022-01-01", "2022-12-31", role=[PM], tech=[KAFKA]),
    worked("V5", "P2", "2023-01-01", "2023-12-31", role=[PL], tech=[KAFKA]),
    worked("V6", "P1", "2026-01-01", None, role=[PL]),
]
KNOWN = history.history(PEOPLE, PROJECTS, IN_HOUSE, [{**BEFORE[0], "person": "V5"}], NAMES)
ALL = [{"person_id": p["id"], "person_name": p["name"]} for p in PEOPLE]
NAMED_ONCE = facets.named_once
HIRED = query(block("hire_period", period={"kind": "range", "from": "2010-01-01"}))


@pytest.fixture(autouse=True)
def known(monkeypatch):
    monkeypatch.setattr(history, "_held", ("판", KNOWN))
    monkeypatch.setattr(facets, "named_once", lambda *_: True)  # 여기 코드는 지어낸 것이라 이름 목록에 없다


def codes(rows):
    return "".join(r["person_name"] for r in rows)


def arranged(asked, sort=None, rows=ALL):
    rows, name = order.arrange(rows, {**asked, "sort": sort}, TODAY)
    return codes(rows), name


def labels(asked, rows=ALL, sort=None):
    return [(c["key"], c["label"], c["selected"]) for c in facets.choices(rows, {**asked, "sort": sort}, TODAY)["orders"]]


# ---------------------------------------------------------------- 정렬 기준

def test_orders_without_measurable_condition():
    """입사일로만 찾으면 추천순이 없으니, 결과를 절반 가까이 나누는 값의 경험순을 붙인다. 종류마다 하나씩, 세 개까지."""
    assert labels(HIRED) == [
        ("default", "입사일순", True), ("free", "투입 가능한 사람 먼저", False), ("client:C1", "SKT 경험순", False), ("tech:S2", "Java 경험순", False),
        ("role:R1", "PM 경험순", False), ("name", "이름순", False)]


def test_orders_with_recommended():
    """추천순이 있으면 경험순은 안 붙인다. 고른 것을 표시한다."""
    pm = query(part(role=any_of(v(PM, text="PM"))))
    assert labels(pm, ALL[:4], sort="name") == [("default", "추천순", False), ("free", "투입 가능한 사람 먼저", False), ("name", "이름순", True)]
    assert labels(pm, ALL[1:4]) == [("default", "추천순", True), ("name", "이름순", False)]  # 모두 투입 가능
    assert labels(pm, ALL[:1]) == []


def test_sorted_rows():
    assert arranged(HIRED) == ("바마라다나가", "hire")
    assert arranged(HIRED, "name") == ("가나다라마바", "name")
    assert arranged(HIRED, "free") == ("마라다나바가", "hire")
    # Java를 쓴 사람부터 경험량 순. 안 쓴 사람은 뒤에 남는다. 입사 전 이력도 경험이다
    rows, name = order.arrange(ALL, {**HIRED, "sort": "tech:S2"}, TODAY)
    assert name == "experience" and codes(rows[:4]) == "가나다마" and set(codes(rows[4:])) == {"라", "바"}
    assert rows[0]["reasons"] == ["Java 23개월 (해 본 사람 보통 30개월), 진행 중"] and rows[-1]["weak"] == "Java 이력 없음"
    pm = query(part(role=any_of(v(PM, text="PM"))))
    rows, name = order.arrange(ALL[:4], {**pm, "sort": "free"}, TODAY)
    assert name == "recommended" and codes(rows)[-1] == "가" and all(r["reasons"] for r in rows)


@pytest.mark.parametrize("sort", ["tech:없음", "모르는 값", "project:P1", ["name"], 3])
def test_unknown_sort_is_ignored(sort):
    """저장된 기록의 값이 깨졌어도 결과는 연다."""
    assert set(arranged(HIRED, sort)[0]) == set("가나다라마바")


@pytest.mark.parametrize("asked", [
    query(part(role=any_of(v(PM)))), query(block("has_skill", tech=any_of(v(JAVA)))), query(block("worked_with", person=v("V1"))),
    query(block("compare", metric="days", left={"tech": any_of(v(JAVA))}, right={"tech": any_of(v(KAFKA))})), HIRED,
    query(block("hire_period", basis="career", min_years=3)), query(block("person", person=v("V1"))),
    query({**part(role=any_of(v(PM))), "negate": True}), query(part(tech=any_of(v(JAVA)), max_years=2)), query(part(period={"kind": "current"})),
    query(grouped(1, part(role=any_of(v(PM)))), grouped(1, block("hire_period", min_years=3)))])
def test_default_label_matches_order(asked):
    """버튼에 적힌 기본 순서가 실제로 정렬한 순서와 같다."""
    assert facets.default_order(asked["blocks"]) == arranged(asked)[1]


# ---------------------------------------------------------------- 조건 더하기

def test_suggestions_tell_what_is_left():
    found = facets.choices(ALL, HIRED, TODAY)["suggestions"]
    assert {s["key"]: (s["label"], s["total"]) for s in found} == {
        "client:C1": ("SKT 프로젝트 한 사람", 3), "tech:S2": ("Java 써 본 사람", 3), "role:R1": ("PM 역할을 맡은 사람", 4),
        "free": ("지금 투입 중이 아닌 사람", 4)}


def test_no_suggestions():
    pm = query(part(role=any_of(v(PM, text="PM"))))
    assert facets.choices(ALL[:4], pm, TODAY)["suggestions"] == []  # 적으면 좁히지 않는다
    assert all("PM" not in s["label"] for s in facets.choices(ALL, pm, TODAY)["suggestions"])  # 이미 물은 것
    assert facets.choices([{"count": 6}], {**pm, "answer_shape": {"type": "count"}}, TODAY) == {"orders": [], "suggestions": []}


def test_same_name_is_not_suggested(fixed_names, names_dir, tmp_path, monkeypatch):
    """이름이 같은 고객사가 둘이면 이름으로 찾을 때 둘 다 나와서, 한쪽만 센 인원을 적지 않는다."""
    named = {("client", "C0005"): "가람은행", ("client", "C0006"): "나래카드", ("tech", "S0036"): "Java", ("tech", "S9999"): "목록에 없는 기술"}
    assert [v for v in named if NAMED_ONCE(v, named)] == [("client", "C0005"), ("client", "C0006"), ("tech", "S0036")]
    folder = shutil.copytree(names_dir, tmp_path / "names")
    clients = json.loads((path := folder / "n_master/client.json").read_text(encoding="utf-8"))
    path.write_text(json.dumps([*clients, {**clients[4], "id": "C9999"}], ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(data, "data_dir", lambda: folder)
    monkeypatch.setattr(data, "version", ContextVar("version", default=folder))
    assert [v for v in named if NAMED_ONCE(v, named)] == [("client", "C0006"), ("tech", "S0036")]
    monkeypatch.setattr(facets, "named_once", lambda value, _: value[0] != "client")
    assert "client:C1" not in {s["key"] for s in facets.choices(ALL, HIRED, TODAY)["suggestions"]}


def test_not_read_yet(monkeypatch):
    """이력을 아직 못 읽었거나 만들다 실패하면 버튼 없이 결과만 준다."""
    monkeypatch.setattr(facets, "dividing", lambda *_: 1 / 0)
    assert facets.choices(ALL, HIRED, TODAY) == {"orders": [], "suggestions": []}
    monkeypatch.setattr(history, "_held", None)
    assert facets.choices(ALL, HIRED, TODAY) == {"orders": [], "suggestions": []}
    assert history.status("V1", TODAY) == {} and examples.questions(TODAY) == []


def test_busy():
    assert [history.busy(p["id"], TODAY) for p in PEOPLE] == ["2027-03까지 투입 예정", None, None, None, None, "투입 중"]
    now = {p["id"]: history.work(p["id"], TODAY) for p in PEOPLE}
    assert all(got["busy"] == history.busy(person, TODAY) and bool(got["projects"]) == bool(got["busy"]) for person, got in now.items())
    assert history.work("V1", "2027-03-31")["projects"] == set() and history.work("없는 사람", TODAY) is None
    # 하는 일이 없는 사람과 이력에 없는 사람(다시 적재한 직후 새로 들어온 사람)은 다르다
    assert history.status("V2", TODAY) == {"busy": None} and history.status("없는 사람", TODAY) == {}
    assert history.busy("V1", "2027-03-30") and history.busy("V1", "2027-03-31") is None  # 검색의 "지금 참여 중"과 같게 끝나는 날은 뺀다


# ---------------------------------------------------------------- 버튼으로 다시 검색

@pytest.fixture
def names(monkeypatch, fixed_names):
    """이름 목록(tests/fixtures/names.json)에 있는 코드로 바꾼 이력."""
    known = history.history(PEOPLE, PROJECTS, [worked("V1", "P1", "2020-01-01", "2020-12-31", tech=["S0036"])], [], [
        {"label": "Skill", "id": "S0036", "name": "Java"}])
    monkeypatch.setattr(history, "_held", ("판", known))
    return known


def test_refine_adds_and_sorts(agent, names):
    redis, outputs, rows = agent
    rows += ALL
    outputs.append(output(SKT))
    first = question("SKT 프로젝트 한 사람")[1]
    status, more = refine(first["session_id"], add="tech:S0036")
    assert status == 200 and more["question"] == "Java 써 본 사람만 보기"
    assert [sorted(b) for b in more["cypher_params"]["result"]["blocks"]] == [["client", "type"], ["negate", "tech", "type"]]
    assert more["cypher_params"]["result"]["blocks"][1]["tech"]["values"][0]["codes"] == ["S0036"]
    status, free = refine(more["session_id"], add="free")
    assert status == 200 and free["cypher_params"]["result"]["blocks"][2] == {"type": "participation", "negate": True, "period": {"kind": "current"}}
    assert free["period_unavailable"] is None and free["periods"]  # 기간을 물은 질문이 아니라 기간 탭도 그대로 쓴다
    status, by_name = refine(free["session_id"], order="name")
    assert (status, by_name["order"], by_name["question"]) == (200, "name", "이름순으로 보기")
    assert [o["key"] for o in by_name["orders"] if o["selected"]] == ["name"]
    status, back = refine(by_name["session_id"], order="default")
    assert (status, back["order"], back["question"]) == (200, "recommended", "추천순으로 보기")
    assert redis.session(back["session_id"])["question"] == "지금 투입 중이 아닌 사람만 보기"  # 이어 물으면 조건을 바꾼 질문에서 이어진다
    # 저장된 기록을 다시 열어도 고른 순서다
    body = server.Replay(questions=[], cypher="", cypher_params=copy.deepcopy(by_name["cypher_params"]), user_id="u1")
    out, _, session = server.replayed(body)
    assert out["order"] == "name" and session["result"]["sort"] == "name"


@pytest.mark.parametrize("body", [{"add": "tech:S9999"}, {"add": "client"}, {"add": ""}, {"order": "모름"}, {"order": ""}, {"remove": ""}])
def test_refine_rejects_unknown_keys(agent, names, body):
    agent[1].append(output(SKT))
    session = question("SKT 프로젝트 한 사람")[1]["session_id"]
    assert refine(session, **body) == (400, {"error": "INVALID_CONDITION"})


def test_refine_takes_one_change():
    for body in ({}, {"add": "free", "order": "name"}):
        with pytest.raises(ValidationError):
            server.Refine(session_id="s", user_id="u1", **body)


def test_only_people_can_be_sorted(agent, names):
    agent[1].append({**output(SKT), "answer_shape": {"type": "count"}})
    agent[2].append({"count": 3})
    session = question("SKT 프로젝트 한 사람 몇 명")[1]["session_id"]
    assert refine(session, order="name") == refine(session, add="free") == (400, {"error": "INVALID_CONDITION"})


def test_refine_waits_for_history(agent, names, monkeypatch):
    """서버가 막 떠서 이력을 읽는 중이면 없는 조건이라고 하지 않고 다시 시도하게 한다."""
    agent[1].append(output(SKT))
    session = question("SKT 프로젝트 한 사람")[1]["session_id"]
    monkeypatch.setattr(history, "_held", None)
    assert refine(session, order="name") == (502, {"error": "UPSTREAM_FAILED"})


# ---------------------------------------------------------------- 조건이 하나만 안 맞는 사람

def test_near(agent, fixed_names, monkeypatch):
    """결과가 적으면 조건을 하나씩 풀었을 때 새로 나오는 사람을 붙인다. 기간부터 풀고, 이미 나온 사람은 빼고, 조건마다 세 명까지."""
    monkeypatch.setattr(server, "build_cypher", lambda result, today: (json.dumps(result), {}))
    found = {"period": ["V1", "V2"], "client": ["V1", "V2", "V3", "V4", "V5", "V6"], "role": ["V1"]}

    def run(cypher, _):
        kept = json.loads(cypher)["blocks"][0]
        gone = next((k for k in found if k not in kept), None)
        return [r for r in ALL if r["person_id"] in (found[gone] if gone else ["V1"])]

    monkeypatch.setattr(server, "run_cypher", run)
    agent[1].append(output({**SKT, "role": {"match": "any", "texts": ["PM"]}, "period": {"kind": "recent_years", "value": 3}}))
    status, got = question("최근 3년 SKT PM")
    assert status == 200 and got["total"] == 1
    assert [(c["key"], c["broader"], c["total"]) for c in got["conditions"]] == [("0.client", None, 6), ("0.period", None, 2), ("0.wider", "통신", 6)]
    assert [(n["person_name"], n["missing"]) for n in got["near"]] == [("나", "0.period"), ("다", "0.wider"), ("라", "0.wider"), ("마", "0.wider"),
                                                                       ("바", "0.client")]
    assert got["near"][0]["busy"] is None and got["near"][-1]["busy"] == "투입 중"
    assert got["suggestions"] == []
    # 넓혔는데 지금 나온 사람이 빠지면 "전체로 보기"가 아니라서 안 보여 준다. 조건 빼기는 그대로 둔다
    found["client"] = ["V2", "V3", "V4"]
    agent[1].append(output({**SKT, "role": {"match": "any", "texts": ["PM"]}, "period": {"kind": "recent_years", "value": 3}}))
    assert [c["key"] for c in question("최근 3년 SKT PM")[1]["conditions"]] == ["0.client", "0.period"]


# ---------------------------------------------------------------- 예시 질문

def test_examples(fixed_names, monkeypatch):
    monkeypatch.setenv("RULE_DECOMPOSE", "on")
    people = [person(f"V{n}", f"이름{n}") for n in range(30)]
    lines = [worked(f"V{n}", "P1", "2020-01-01", "2020-12-31", role=["R0001"], tech=["S0036"]) for n in range(8)]
    lines += [worked(f"V{n}", "P2", "2020-01-01", "2020-12-31", role=["R0001"], tech=["S0099"]) for n in range(9)]
    names = [{"label": "Role", "id": "R0001", "name": "PM"}, {"label": "Skill", "id": "S0036", "name": "Java"},
             {"label": "Skill", "id": "S0099", "name": "두 단어"}, {"label": "Client", "id": SKT_CODE, "name": "SKT"}]
    monkeypatch.setattr(history, "_held", ("판", history.history(people, PROJECTS, lines, [], names)))
    found = examples.questions(TODAY)
    assert found == ["PM 해 본 사람", "SKT 프로젝트에서 Java 써 본 사람", "PM 해 본 사람 중에 Java 써 본 사람"]
    assert all(map(simple.decompose, found))  # 누르면 LLM 없이 열린다


def test_examples_endpoint(agent, monkeypatch):
    monkeypatch.setattr(server.examples, "questions", lambda today: [today])
    assert server.get_examples(x_internal_token=None) == {"questions": ["2026-12-01"]}
