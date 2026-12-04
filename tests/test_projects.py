from concurrent.futures import ThreadPoolExecutor

import pytest

from query_normalization import jev, projects
from query_normalization.matching import name_value

pytestmark = pytest.mark.needs_data

QUESTION = "질문"
NONE = {"target": {"choice": jev.NONE_LABEL, "probabilities": {jev.NONE_LABEL: 0.9}}}


def order(*first):
    """임베딩 순위 대신. first를 앞에 두고 나머지는 master 순서."""
    return [*first, *(pid for pid in projects.masters()[0] if pid not in first)]


@pytest.fixture
def judge(monkeypatch):
    """Jev 대신 정해 둔 답을 요청마다 차례로 돌려주고, 받은 요청을 judged에 남긴다. 임베딩 순위는 order()."""
    judged, answers = [], []

    def fake(state, questions):
        judged.append((state, questions))
        return answers.pop(0)

    monkeypatch.setattr(jev, "ask", fake)
    monkeypatch.setattr(projects, "ranked", lambda text, client=None: order("P0521", "P0768", "P0897"))
    return judged, answers


def block(text, conditions=None, client=None):
    field, value = name_value("project", text, conditions)
    got = {"type": "participation", "negate": False, field: value}
    if client:
        got["client"] = {"match": "any", "values": [name_value("client", client)[1]]}
    return got


def pick(label, prob):
    return {"target": {"choice": label, "probabilities": {label: prob}}}


def test_j1_options():
    _, programs, _, program_of = projects.masters()
    single = [pid for pid in order() if pid not in program_of]
    options = projects.j1_options(order("P0768", *single), ["C0002"])
    codes = [label.split(" ", 1)[0] for label in options]
    assert {c for c in codes if c.startswith("B")} == {g for g in programs if programs[g]["client_id"] == "C0002"} | {"B0012"}
    assert [c for c in codes if c.startswith("P")] == single[:projects.TOP_K]
    assert list(options)[-2:] == [jev.NONE_LABEL, jev.UNSURE_LABEL]
    assert options["B0012 SK하이닉스 KEPLA 수요 공급 계획 고도화"].startswith(
        "program, client SK하이닉스, period 2022-01-03 ~ 2027-06-30, projects: SK하이닉스 KEPLA 수요 공급 계획 고도화 1차, ")


def test_project_in_master_stays(judge):
    got = block("SK하이닉스 FAB 서버 인프라 진단")
    projects.resolve(QUESTION, got)
    assert got["project"]["codes"] == ["P0521"] and judge[0] == []


def test_program_in_master_starts_at_whole(judge):
    judged, answers = judge
    answers.append({"whole": {"noul": 0.8}})
    got = block("KEPLA", client="하이닉스")
    projects.resolve(QUESTION, got)
    assert got["program"] == {"text": "KEPLA", "codes": ["B0012"], "status": "confirmed", "method": "abbr"}
    state, questions = judged[0]
    assert list(questions) == ["whole"] and state["client"] == "SK하이닉스" and "conditions" not in state
    assert state["program_projects"][0] == "SK하이닉스 KEPLA 수요 공급 계획 고도화 1차 (2022-01-03 ~ 2022-12-30)"


def test_all_members_mean_whole(judge):
    judge[1].extend([{"whole": {"noul": 0.3}}, {pid: {"noul": 0.9} for pid in ("P0768", "P0871", "P0948", "P1053")}])
    got = block("KEPLA", "1~4차")
    projects.resolve(QUESTION, got)
    assert "project" not in got and got["program"]["codes"] == ["B0012"] and got["program"]["status"] == "confirmed"


def test_conditions_pick_members(judge):
    judged, answers = judge
    answers += [{"whole": {"noul": 0.04}}, {"P0768": {"noul": 0.99}, "P0871": {"noul": 0.1}}]
    got = block("KEPLA", "22년")
    projects.resolve(QUESTION, got)
    assert "program" not in got and got["project"] == {
        "text": "KEPLA", "conditions": "22년", "codes": ["P0768"], "status": "confirmed", "method": "jev"}
    assert judged[1][0]["conditions"] == "22년" and len(judged[1][1]) == 4


@pytest.mark.parametrize("answers, codes", [
    ([pick("P0521 SK하이닉스 FAB 서버 인프라 진단", 0.62)], ["P0521"]),
    ([pick("P0521 SK하이닉스 FAB 서버 인프라 진단", 0.52)], []),
    ([NONE], []),
])
def test_unknown_text_starts_at_j1(judge, answers, codes):
    judge[1].extend(answers)
    got = block("FAB 서버 진단")
    projects.resolve(QUESTION, got)
    value = got["project"]
    assert value["codes"] == codes and value["status"] == ("confirmed" if codes else "not_found")
    assert "program" not in got and judge[1] == []


def test_program_without_members_keeps_code(judge):
    judge[1].extend([pick("B0012 SK하이닉스 KEPLA 수요 공급 계획 고도화", 0.9), {"whole": {"noul": 0.1}}, {}])
    got = block("하이닉스 수요 계획", "2030년")
    projects.resolve(QUESTION, got)
    assert "project" not in got and got["program"] == {
        "text": "하이닉스 수요 계획", "conditions": "2030년", "codes": ["B0012"], "status": "not_found"}


@pytest.mark.parametrize("text, client, kept, note", [
    ("SK하이닉스 미국법인 현지 MES 사업관리 지원", "하이닉스", False,
     "'SK하이닉스 미국법인 현지 MES 사업관리 지원'의 고객사로 찾았어요: '하이닉스' → 'SK hynix America Inc.'"),
    ("KEPLA", "SKT", False,
     "'SKT'에서는 'KEPLA'에 맞는 사업이 없어서, 'KEPLA'의 고객사로 찾았어요: 'SKT' → 'SK하이닉스'"),
    ("KEPLA", "하이닉스", True, None),
    ("KEPLA", "없는회사", True, None),
])
def test_fit_client(text, client, kept, note):
    """사업·프로젝트와 고객사가 어긋나면 고객사 조건을 빼고 알린다. 맞거나 고객사를 못 찾았으면 그대로 둔다."""
    got = block(text, client=client)
    assert projects.fit_client(got) == note and ("client" in got) == kept


def test_vectors_built_once_and_rebuilt_when_cut(monkeypatch, tmp_path):
    """첫 요청이 같이 와도 임베딩은 한 번만 만들고, 크기가 안 맞는(쓰다 만) 파일은 다시 만든다. 예전 목록의 파일은 지운다."""
    calls = []
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "project_embeddings_old.f32").touch()
    monkeypatch.setattr(projects, "ROOT", tmp_path)
    monkeypatch.setattr(projects, "DIMENSIONS", 2)
    monkeypatch.setattr(projects, "embed", lambda texts: calls.append(len(texts)) or [[1.0, 0.0]] * len(texts))
    projects.vectors.cache_clear()
    try:
        with ThreadPoolExecutor(4) as pool:
            assert all(len(v) == len(projects.masters()[0]) for v in pool.map(lambda _: projects.vectors(), range(4)))
        assert len(calls) == 1
        [path] = (tmp_path / "data").glob("*.f32")
        path.write_bytes(path.read_bytes()[:8])
        projects.vectors.cache_clear()
        assert {len(v) for v in projects.vectors().values()} == {2} and len(calls) == 2
    finally:
        projects.vectors.cache_clear()
