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
    entries = [{"id": "C9001", "aliases": ["가나"]}, {"id": "C9002", "aliases": ["다라"]}]
    monkeypatch.setattr(matching, "master", lambda kind: [{"id": "C9001"}] if kind == "client" else [])
    monkeypatch.setattr(matching, "read", lambda _: {"entries": entries})
    monkeypatch.setattr(matching, "program_aliases", lambda *_: {})
    matching.name_index.cache_clear()
    try:
        assert matching.name_index()["client"] == {"가나": {"C9001": "dictionary"}}
    finally:
        matching.name_index.cache_clear()
