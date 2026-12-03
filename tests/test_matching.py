import pytest

from query_normalization import matching
from query_normalization.decompose import clean
from query_normalization.matching import Unsupported, match, name_value, resolve
from scripts.eval_decompose import load_cases

pytestmark = pytest.mark.needs_data


@pytest.mark.parametrize("kind, text, expected", [
    ("tech", "Kafka", ("S0050", "name")),
    ("tech", "k8s", ("S0116", "dictionary")),
    ("tech", "쿠버네티스", ("S0116", "dictionary")),
    ("tech", "MS_SQL", ("S0069", "loose")),
    ("tech", "PostgreSQL 16", ("S0071", "version")),
    ("tech", "몽고", (None, None)),
    ("role", "프로젝트관리자", ("R0001", "ko_name")),
    ("role", "Project Manager", ("R0001", "full_name")),
    ("role", "데이터 PL", ("R0003", "suffix")),
    ("role", "DBA", ("R0015", "name")),
    ("domain", "공공", ("D0006", "name")),
    ("domain", "금융", (None, None)),
])
def test_resolve(kind, text, expected):
    assert resolve(kind, text) == expected


def test_eval_terms_resolved():
    texts = {(kind, t) for c in load_cases().values() for b in c["expected"]["blocks"]
             for kind in ("tech", "role", "domain") for t in (b.get(kind) or {}).get("texts", [])}
    assert {t for kind, t in texts if not resolve(kind, t)[0]} == {"금융"}


@pytest.mark.parametrize("kind, text, expected", [
    ("person", "김민수님", ("person", ["V0067", "V0074"], "all_candidates")),
    ("person", "서연", ("person", ["V0159"], "given_name")),
    ("person", "이서현", ("person", [], None)),
    ("client", "SK(주)", ("client", ["C0019"], "name")),
    ("client", "SK", ("client", ["C0019"], "name")),
    ("client", "SKT 프로젝트", ("client", ["C0001"], "abbr")),
    ("program", "SOFA 사업", ("program", ["B0011"], "abbr")),
    ("client", "SOFA", ("program", ["B0011"], "abbr")),
    ("project", "MIRAK", ("program", ["B0001"], "abbr")),
    ("client", "LG전자", ("client", [], None)),
    ("project", "SK하이닉스 생산 실행 시스템 통합 전환(SOFA)", ("project", ["P0700"], "name")),
    ("program", "SK하이닉스 생산 실행 시스템 통합 전환(SOFA)", ("program", ["B0011"], "name")),
])
def test_name_value(kind, text, expected):
    found, value = name_value(kind, text)
    assert (found, value["codes"], value.get("method")) == expected
    assert value["status"] == ("confirmed" if expected[1] else "not_found")


FAKE_NAMES = {"person": {"남궁민수": {"V9001": "name"}, "김민수": {"V9002": "name"}},
              "project": {"차세대시스템구축사업": {"P9001": "name"}, "차세대시스템구축": {"P9002": "name"},
                          "차세대시스템구축3차": {"P9003": "name"}},
              "program": {}, "client": {}}


@pytest.mark.parametrize("kind, text, expected", [
    ("project", "차세대 시스템 구축 사업", ("차세대 시스템 구축 사업", ["P9001"])),
    ("project", "차세대 시스템 구축 프로젝트", ("차세대 시스템 구축", ["P9002"])),
    ("project", "차세대 시스템 구축 사업 프로젝트", ("차세대 시스템 구축 사업", ["P9001"])),
    ("project", "차세대 시스템 구축 사업 2차", ("차세대 시스템 구축 사업 2차", [])),
    ("project", "차세대 시스템 구축 사업 3차", ("차세대 시스템 구축 사업 3차", ["P9003"])),
    ("project", "사업 관리 시스템 프로젝트", ("사업 관리 시스템", [])),
    ("person", "남궁민수님", ("남궁민수", ["V9001"])),
    ("person", "민수", ("민수", ["V9001", "V9002"])),
    ("person", "수", ("수", [])),
    ("person", "님", ("님", [])),
])
def test_name_value_tries_said_text_first(monkeypatch, kind, text, expected):
    """붙어 온 말은 원래 글자로 못 찾을 때만 끝에서 하나씩 뗀다. 값의 text는 질문에 이어서 나오는 글자로 남는다.
    사람은 끝 글자로 찾아 성 길이와 상관없다."""
    monkeypatch.setattr(matching, "name_index", lambda: FAKE_NAMES)
    _, value = name_value(kind, text)
    assert (value["text"], value["codes"]) == expected


def test_match():
    result = {"blocks": [{"type": "participation", "negate": False,
                          "client": {"match": "any", "texts": ["SKT", "LG전자"]},
                          "tech": {"match": "all", "texts": ["k8s", "몽고"]},
                          "role": {"match": "any", "texts": ["PM"]}}]}
    block = match(result)["blocks"][0]
    assert [(v["text"], v["codes"], v["status"]) for v in block["client"]["values"]] == [
        ("SKT", ["C0001"], "confirmed"), ("LG전자", [], "not_found")]
    assert [(v["text"], v["codes"], v["status"]) for v in block["tech"]["values"]] == [
        ("k8s", ["S0116"], "confirmed"), ("몽고", [], "pending")]
    assert block["role"] == {"match": "any", "values": [
        {"text": "PM", "codes": ["R0001"], "status": "confirmed", "method": "name"}]}


@pytest.mark.parametrize("block, field, codes, conditions", [
    ({"type": "participation", "project": {"text": "KEPLA", "conditions": "22년"}}, "program", ["B0012"], "22년"),
    ({"type": "participation", "project": {"text": "SKT", "conditions": "2차"}}, "client", ["C0001"], None),
    ({"type": "program_all_stages", "project": {"text": "NEXOLA"}}, "program", ["B0040"], None),
])
def test_project_field_splits(block, field, codes, conditions):
    got = match({"blocks": [{"negate": False, **block}]})["blocks"][0]
    value = got[field]["values"][0] if field == "client" else got[field]
    assert "project" not in got and value["codes"] == codes and value.get("conditions") == conditions


def test_two_programs_split():
    result = {"blocks": [{"type": "participation", "negate": False, "client": {"match": "all", "texts": ["SOFA", "KEPLA"]},
                          "role": {"match": "any", "texts": ["PM"]}}]}
    blocks = match(result)["blocks"]
    assert [b["program"]["codes"] for b in blocks] == [["B0011"], ["B0012"]]
    assert [[v["codes"] for v in b["role"]["values"]] for b in blocks] == [[["R0001"]], [["R0001"]]]
    assert not any("client" in b for b in blocks)


@pytest.mark.parametrize("texts", [["SKT", "SOFA"], ["SOFA", "KEPLA"]])
def test_either_names_moving_out_unsupported(texts):
    block = {"type": "participation", "negate": False, "client": {"match": "any", "texts": texts}}
    with pytest.raises(Unsupported, match="또는"):
        match({"blocks": [block]})


@pytest.mark.parametrize("project", [{"text": "", "conditions": "2차"}, {"text": "  "}, {"conditions": "2차"},
                                     {"text": "프로젝트"}])
def test_project_without_name_unsupported(project):
    """이름 없이 차수만 오면 프로젝트 조건을 빼고 검색하지 않고 끝낸다."""
    with pytest.raises(Unsupported, match="이름"):
        match({"blocks": [{"type": "participation", "negate": False, "project": project}]})


def test_clean_keeps_empty_project_text():
    """text까지 지우면 project가 통째로 빠져 프로젝트 조건 없이 검색된다."""
    assert clean([{"type": "participation", "project": {"text": "", "conditions": ""}}]) == [
        {"type": "participation", "project": {"text": ""}}]


@pytest.mark.parametrize("block, client, domain", [
    ({"client": {"match": "any", "texts": ["제1금융"]}}, None, ["D0007"]),
    ({"client": {"match": "any", "texts": ["제1금융"]}, "domain": {"match": "any", "texts": ["공공"]}}, None, ["D0006", "D0007"]),
    ({"client": {"match": "any", "texts": ["SKT", "제1금융"]}}, ["C0001"], ["D0007"]),
])
def test_domain_in_client_moves(block, client, domain):
    got = match({"blocks": [{"type": "participation", "negate": False, **block}]})["blocks"][0]
    assert ([v["codes"][0] for v in got["client"]["values"]] if "client" in got else None) == client
    assert [v["codes"][0] for v in got["domain"]["values"]] == domain
