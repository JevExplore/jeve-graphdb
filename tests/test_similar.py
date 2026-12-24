"""경력이 비슷한 사람 (#224)."""
import random

import pytest
from pydantic import ValidationError

from agent import history, server, similar
from tests.test_agent import call
from tests.test_order import JAVA, KAFKA, KT, PL, PM, PROJECTS, SKT, person, refresh, worked

TODAY = "2026-12-01"
NAMES = [{"label": label, "id": code, "name": code} for label, codes in (
    ("Role", (PM, PL)), ("Skill", (JAVA, KAFKA, "S3")), ("Client", (SKT, KT)), ("Domain", ("D1",))) for code in codes]


def hold(monkeypatch, *lines, extra=()):
    people = [person(code, name) for code, name in zip(("V1", "V2", "V3", "V4", "V5"), "가나다라마")]
    monkeypatch.setattr(history, "_held", ("판", history.history([*people, *extra], PROJECTS, list(lines), [], NAMES)))


def spent(who, tech=(), role=(), where="P1", start="2024-01-01", end="2024-12-31"):
    return worked(who, where, start, end, role=role, tech=tech)


@pytest.fixture
def team(monkeypatch):
    """가는 SKT에서 PM으로 Java. 나는 똑같고, 다는 기술만, 라는 고객사만 같고, 마는 겹치는 것이 없다."""
    hold(monkeypatch, spent("V1", [JAVA], [PM]), spent("V2", [JAVA], [PM]), spent("V3", [JAVA], [PL], "P2"), spent("V4", [KAFKA], [PL]),
         spent("V5", ["S3"], [], "P2"))


def names(who="V1", people=(), today=TODAY):
    return "".join(p["name"] for p in similar.similar(who, people, today))


def test_closest_first(team):
    """모두 하는 도메인(D1)은 무게가 없어서, 그것만 같은 마는 나오지 않는다."""
    assert names() == "나다라"
    assert similar.similar("V1", [], TODAY)[0] == {
        "person_id": "V2", "name": "나", "in_result": False, "busy": None,
        "overlap": [{"kind": "role", "names": [PM]}, {"kind": "tech", "names": [JAVA]}, {"kind": "client", "names": [SKT]}]}


def test_people_in_result_come_first(team):
    got = similar.similar("V1", ["V1", "V4", "V5"], TODAY)
    assert [(p["name"], p["in_result"]) for p in got] == [("라", True), ("나", False), ("다", False)]


def test_rare_value_counts_more(monkeypatch):
    """여럿이 쓰는 Java보다 둘만 쓰는 Kafka가 같은 사람이 더 비슷하다."""
    hold(monkeypatch, spent("V1", [JAVA, KAFKA]), spent("V2", [JAVA, "S3"]), spent("V3", [KAFKA, "S3"]), spent("V4", [JAVA]), spent("V5", ["S3"]))
    order = names()
    assert order.index("다") < order.index("나")


def test_recent_work_counts_more(monkeypatch):
    """Java를 최근에, Kafka를 예전에 한 사람은 Java를 한 사람과 더 비슷하다."""
    hold(monkeypatch, spent("V1", [JAVA]), spent("V1", [KAFKA], start="2015-01-01", end="2015-12-31"), spent("V2", [KAFKA]), spent("V3", [JAVA]),
         spent("V4", ["S3"]))
    assert names() == "다나"


def test_order_does_not_depend_on_codes_or_rows(monkeypatch):
    """한 일을 여러 줄로 나눠 적거나 사번이 바뀌어도 같은 순서다."""
    rng = random.Random(224)
    lines = [(who, [rng.choice([JAVA, KAFKA, "S3"])], [rng.choice([PM, PL])], rng.choice(["P1", "P2"])) for who in ("V1", "V2", "V3", "V4", "V5") * 3]
    hold(monkeypatch, *(spent(*line) for line in lines))
    before = names()
    hold(monkeypatch, *(spent(*line, start=s, end=e) for line in lines for s, e in (("2024-01-01", "2024-05-31"), ("2024-06-01", "2024-12-31"))))
    assert names() == before


def test_counted_again_only_for_new_history(monkeypatch, team):
    assert names() == "나다라"
    hold(monkeypatch, spent("V1", [JAVA]), spent("V5", [JAVA]), spent("V2", [KAFKA]))
    assert names() == "마"
    made = similar._made
    assert names(today="2026-12-02") and similar._made is made  # 날이 바뀌어도 그대로 쓴다


def test_nothing_to_compare(monkeypatch, team):
    hold(monkeypatch, spent("V1", [JAVA]))
    assert similar.similar("V2", [], TODAY) == []  # 이력이 없는 사람
    assert similar.similar("V9", [], TODAY) is None


def test_ready_before_first_open(monkeypatch):
    """이력을 새로 읽으면 뒤에서 이어서 준비한다. 사람이 많으면 몇 초가 걸려서 처음 여는 사람이 기다리지 않게."""
    known, done = history.history([person("V1", "가")], PROJECTS, [spent("V1", [JAVA])], [], NAMES), []
    monkeypatch.setattr(history, "refresh", refresh)
    for name in ("_held", "_reading", "_failed"):
        monkeypatch.setattr(history, name, None)
    monkeypatch.setattr(history, "read", lambda: known)
    monkeypatch.setattr(server, "run_cypher", lambda *_: [{"loaded_at": "판", "patched_at": None}])
    monkeypatch.setattr(similar, "vectors", lambda known, today: done.append((known, today)))
    today = server.base_date()
    history._reader.submit(int).result()  # 뒤에서 하던 일이 끝날 때까지
    assert done == [(known, today)] and history.current() is known
    # 준비하다 실패해도 이력은 쓴다
    monkeypatch.setattr(similar, "vectors", lambda *_: 1 / 0)
    monkeypatch.setattr(server, "run_cypher", lambda *_: [{"loaded_at": "새 판", "patched_at": None}])
    server.base_date()
    history._reader.submit(int).result()
    assert history._held[1] is known and history._held[0] != "판" and history._failed is None


def test_endpoint(monkeypatch, team):
    for key in server.GRAPH_REQUIRED:
        monkeypatch.setenv(key, "x")
    monkeypatch.delenv("INTERNAL_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "base_date", lambda: TODAY)

    def post(person_id):
        return call(lambda body, x_internal_token: server.post_similar(person_id, body, x_internal_token),
                    server.SimilarTo(result_people=["V4"], user_id="u1"))

    status, got = post("V1")
    assert status == 200 and [p["person_id"] for p in got["people"]] == ["V4", "V2", "V3"]
    assert post("V9") == (404, {"error": "NOT_FOUND"})
    monkeypatch.setattr(history, "_held", None)  # 이력을 아직 못 읽음. 없는 것과 구분해서 다시 시도하게 한다
    assert post("V1") == (502, {"error": "UPSTREAM_FAILED"})
    with pytest.raises(ValidationError):
        server.SimilarTo(result_people=["C0001"], user_id="u1")
