from concurrent.futures import ThreadPoolExecutor

import pytest

from cypher_conversion import run
from query_normalization import data, matching
from query_normalization.matching import name_value

FAKE_PEOPLE = {"남궁민수": {"V9001": "name"}, "김민수": {"V9002": "name"}, "남궁김민수님": {"V9003": "name"}}
FAKE_NAMES = {"project": {"차세대시스템구축사업": {"P9001": "name"}, "차세대시스템구축": {"P9002": "name"},
                          "차세대시스템구축3차": {"P9003": "name"}, "차세대구축사업": {"P9004": "name"},
                          "차세대구축": {"P9005": "name"}, "신플랫폼": {"P9006": "name"}},
              "program": {}, "client": {}}


@pytest.mark.parametrize("kind, text, expected", [
    ("project", "차세대 시스템 구축 사업", ("차세대 시스템 구축 사업", ["P9001"])),
    ("project", "차세대 시스템 구축 프로젝트", ("차세대 시스템 구축", ["P9002"])),
    ("project", "차세대 시스템 구축 사업 프로젝트", ("차세대 시스템 구축 사업", ["P9001"])),
    ("project", "차세대 시스템 구축 사업 2차", ("차세대 시스템 구축 사업 2차", [])),
    ("project", "차세대 시스템 구축 사업 3차", ("차세대 시스템 구축 사업 3차", ["P9003"])),
    ("project", "사업 관리 시스템 프로젝트", ("사업 관리 시스템", [])),
    ("project", "차세대 프로젝트 구축 사업", ("차세대 프로젝트 구축 사업", ["P9004"])),
    ("project", "신사업 플랫폼", ("신사업 플랫폼", [])),
    ("person", "남궁민수님", ("남궁민수", ["V9001"])),
    ("person", "민수", ("민수", ["V9001", "V9002"])),
    ("person", "김민수님", ("김민수", ["V9002"])),
    ("person", "궁민수", ("궁민수", ["V9001"])),
    ("person", "수", ("수", [])),
    ("person", "님", ("님", [])),
])
def test_name_value_tries_said_text_first(monkeypatch, kind, text, expected):
    """붙어 온 말은 원래 글자로 못 찾을 때만 끝에서 하나씩 뗀다. 값의 text는 질문에 이어서 나오는 글자로 남는다.
    사람은 끝 글자로 찾아 성 길이와 상관없다."""
    monkeypatch.setattr(matching, "person_index", lambda: FAKE_PEOPLE)
    monkeypatch.setattr(matching, "name_index", lambda: FAKE_NAMES)
    _, value = name_value(kind, text)
    assert (value["text"], value["codes"]) == expected


def test_people_from_neo4j_without_n_raw(monkeypatch, tmp_path):
    """배포에는 n_raw가 없어 Neo4j에서 읽는다. 빈 명단은 캐시에 남기지 않고, 한 번 읽으면 다시 읽지 않는다."""
    rows = [{"person_id": "V9001", "person_name": "남궁민수"}]
    results = iter([[], rows])
    monkeypatch.setattr(data, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(run, "run_cypher", lambda *_: next(results))
    data.people.cache_clear()
    try:
        with pytest.raises(RuntimeError):
            data.people()
        assert data.people() == data.people() == rows
    finally:
        data.people.cache_clear()


def test_master_from_neo4j_after_reload(monkeypatch, tmp_path):
    """배포에서는 목록을 Neo4j에서 읽고, 그래프가 다시 적재됐을 때만 다시 읽는다. 다른 요청이 본 적재 시각은 섞이지 않는다."""
    clients = [{"id": "C9001"}]
    monkeypatch.setattr(data, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(run, "run_cypher", lambda *_: list(clients))
    token = data.version.set("적재 1")
    try:
        assert len(data.master("client")) == 1
        clients.append({"id": "C9002"})
        assert len(data.master("client")) == 1
        data.version.set("적재 2")
        with ThreadPoolExecutor() as pool:
            pool.submit(data.version.set, "적재 1").result()
        assert len(data.master("client")) == 2
    finally:
        data.version.reset(token)
        data.master.cache_clear()


def test_dictionary_alias_of_missing_client(monkeypatch):
    """목록에서 없어진 고객사는 표기 사전에 별칭이 남아 있어도 찾지 않는다."""
    words = {"aliases": [("가나", "C9001"), ("다라", "C9002")], "excluded": [], "no_answer": []}
    monkeypatch.setattr(matching, "master", lambda kind: [{"id": "C9001"}] if kind == "client" else [])
    monkeypatch.setattr(matching, "dictionary", lambda _: words)
    monkeypatch.setattr(matching, "program_aliases", lambda *_: {})
    matching.name_index.cache_clear()
    try:
        assert matching.name_index()["client"] == {"가나": {"C9001": "dictionary"}}
    finally:
        matching.name_index.cache_clear()



def test_blocked_client_alias_is_not_matched(monkeypatch):
    """막힌 표기(가온)와 법인 표기를 뗀 별칭(주식회사 가온)이 같은 키면 고객사로 정하지 않는다."""
    words = {"aliases": [("주식회사 가온", "C9001")], "excluded": ["가온"], "no_answer": []}
    monkeypatch.setattr(matching, "master", lambda kind: [{"id": "C9001"}] if kind == "client" else [])
    monkeypatch.setattr(matching, "dictionary", lambda _: words)
    monkeypatch.setattr(matching, "program_aliases", lambda *_: {})
    matching.name_index.cache_clear()
    try:
        assert matching.name_index()["client"] == {}
    finally:
        matching.name_index.cache_clear()


@pytest.mark.parametrize("rows", [[], [{"revision": None}]])
def test_missing_dictionary_revision_is_upstream_error(monkeypatch, tmp_path, rows):
    monkeypatch.setattr(data, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(data, "from_rds", lambda *_: rows)
    with pytest.raises(RuntimeError, match="사전 판"):
        data.dictionary_revision()

def test_dictionary_from_rds_after_revision(monkeypatch, tmp_path):
    """배포에서는 RDS 최신 규칙에서 켜진 별칭만 쓰고, 애매해서 막힌 표기는 뺀다. 사전 판이 바뀌면 다시 읽는다."""
    rules = [{"alias_key": "skt", "id": "C0001", "status": "active", "block_reason": None},
             {"alias_key": "옛표기", "id": "C0001", "status": "inactive", "block_reason": None},
             {"alias_key": "sk", "id": None, "status": "blocked", "block_reason": "AMBIGUOUS"}]
    monkeypatch.setattr(data, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(data, "from_rds", lambda *_: list(rules))
    token = data.version.set("판 1")
    try:
        assert data.dictionary("client") == {"aliases": [("skt", "C0001")], "excluded": ["sk"], "no_answer": []}
        rules.append({"alias_key": "삼전", "id": "C0002", "status": "active", "block_reason": None})
        assert len(data.dictionary("client")["aliases"]) == 1
        data.version.set("판 2")
        assert ("삼전", "C0002") in data.dictionary("client")["aliases"]
    finally:
        data.version.reset(token)
        data.dictionary.cache_clear()


def test_rds_failure_is_upstream_error(monkeypatch):
    """RDS에 못 붙으면 검색 API가 외부 장애로 응답하도록 RuntimeError로 바꾼다."""
    monkeypatch.setenv("PGHOST", "127.0.0.1")
    monkeypatch.setenv("PGPORT", "1")
    with pytest.raises(RuntimeError, match="RDS 조회 실패"):
        data.from_rds("SELECT 1")


def test_dictionary_alias_of_missing_tech(monkeypatch):
    """재적재 전이라 그래프에 아직 없는 기술 코드는 별칭이 있어도 정하지 않는다."""
    words = {"aliases": [("파이썬", "S0001"), ("새기술", "S9999")], "excluded": [], "no_answer": []}
    monkeypatch.setattr(matching, "master", lambda kind: [{"id": "S0001", "name": "Python"}])
    monkeypatch.setattr(matching, "dictionary", lambda _: words)
    matching.indexes.cache_clear()
    try:
        assert matching.indexes("tech")["dictionary"] == {"파이썬": ("S0001", "dictionary")}
    finally:
        matching.indexes.cache_clear()
