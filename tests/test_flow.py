"""검색부터 비교까지 화면이 부르는 순서대로 이어 본다 (#228). 기능마다의 동작은 각 테스트에 있고, 여기서는 앞 응답을 다음 요청에 넘겨도 되는지만 본다.
LLM 키 없이 가상 데이터를 적재한 Neo4j에서 돈다 (준비는 test_recorded.py의 것을 같이 쓴다)."""
import json

import pytest

from agent import history, server
from tests.test_agent import call
from tests.test_recorded import CASES, mode, n_data, search  # noqa: F401  mode는 자동으로 걸리고 n_data는 mode가 쓴다

JAVA, FINANCE, LONGER = (CASES[case_id]["question"] for case_id in ("R01", "R29", "R30"))  # R29, R30은 둘 다 R01에 이어 묻는 질문


def ids(got):
    return {r["person_id"] for r in got["rows"]}


def ask(search, text, previous=None):  # noqa: F811
    status, got = search(text, previous)
    assert status == 200 and got["status"] == "ready" and got["rows"], (text, status)
    return got


def reopen(got):
    """질문 기록에 저장했다가 다시 연 것처럼, cypher와 cypher_params만 JSON으로 바꿔 넘긴다."""
    saved = json.loads(json.dumps({"cypher": got["cypher"], "cypher_params": got["cypher_params"]}))
    status, opened = call(server.post_replay, server.Replay(**saved, user_id="u1"))
    assert status == 200, opened
    return opened


@pytest.fixture
def known(search, monkeypatch):  # noqa: F811
    """추천순, 비슷한 인재, 비교가 쓰는 이력. 서버는 뒤에서 읽지만 여기서는 미리 읽어 둔다."""
    monkeypatch.setattr(history, "_held", ("판", history.read()))


def test_reopened_step_can_branch_on_graph(search, known):  # noqa: F811
    """꼬리질문까지 한 뒤 첫 결과를 다시 열어 다른 꼬리질문을 하면, 마지막 결과가 아니라 다시 연 결과에서 이어진다."""
    first = ask(search, JAVA)
    second = ask(search, FINANCE, first["session_id"])
    opened = reopen(first)
    assert opened["session_id"] != first["session_id"]
    assert (ids(opened), opened["total"], opened["order"]) == (ids(first), first["total"], first["order"])

    branch = ask(search, LONGER, opened["session_id"])
    assert ids(branch) == ids(ask(search, LONGER, first["session_id"])) < ids(first)
    assert not ids(branch) <= ids(second)  # 제2금융 조건이 따라오지 않았다

    again = ask(search, FINANCE, reopen(first)["session_id"])  # 같은 기록을 한 번 더 열어도 앞에서 갈라 물은 게 남지 않는다
    assert ids(again) == ids(second)


def test_result_people_can_be_compared_on_graph(search, known):  # noqa: F811
    """결과 인물 → 상세 이력 → 비슷한 인재 → 비교. 앞 응답의 사람 코드를 그대로 넘긴다."""
    got = ask(search, JAVA)
    people, person = sorted(ids(got)), got["people"][0]["person_id"]
    detail = server.get_person_projects(person, "u1", session_id=got["session_id"], program_code=None, x_internal_token=None)
    assert isinstance(detail, dict) and detail["person_id"] == person

    status, found = call(lambda body, **token: server.post_similar(person, body, **token), server.SimilarTo(result_people=people, user_id="u1"))
    assert status == 200 and len(found["people"]) == 5
    others = [p["person_id"] for p in found["people"]]
    assert person not in others and all(p["in_result"] == (p["person_id"] in people) for p in found["people"])

    chosen = [person, *others[:4]]
    status, table = call(server.post_compare, server.Comparison(people=chosen, user_id="u1"))
    assert status == 200 and [p["person_id"] for p in table["people"]] == chosen
    assert all(len(row["cells"]) == len(chosen) for kind in table["kinds"] for row in kind["rows"])
    assert any(row["cells"][0] for kind in table["kinds"] for row in kind["rows"])
