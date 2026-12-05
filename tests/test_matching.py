import pytest

from query_normalization.decompose import clean
from query_normalization.matching import Unsupported, indexes, match, name_value, parts, resolve, term_value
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


@pytest.mark.parametrize("text, codes, method", [
    ("관리 역할", ["R0001", "R0002", "R0003", "R0004", "R0005"], "group"),
    ("설계", ["R0006", "R0007", "R0008", "R0009"], "group"),
    ("관리직", ["R0001", "R0002", "R0003", "R0004", "R0005"], "group"),
    ("품질 역할", ["R0018", "R0019", "R0020"], "group"),
    ("설계자", ["R0006", "R0007", "R0008", "R0009"], "group"),
    ("품질 담당", ["R0018"], "ko_name"),
    ("자문", ["R0011"], "dictionary"),
    ("품질 담당자", [], None),
    ("자문 역할", [], None),
    ("역할", [], None),
])
def test_role_group(text, codes, method):
    value = term_value("role", text)
    assert (value["codes"], value.get("method")) == (codes, method)


@pytest.mark.parametrize("text, codes", [
    ("금융", ["D0007", "D0008"]),
    ("금융권", ["D0007", "D0008"]),
    ("제조업", ["D0002", "D0004", "D0005"]),
    ("물류", ["D0003"]),
    ("반도체", []),
    ("업", []),
    ("BA", []),
])
def test_domain_group(text, codes):
    assert term_value("domain", text)["codes"] == codes


@pytest.mark.parametrize("text", ["관리", "관리 역할"])
def test_role_group_keeps_no_answer(monkeypatch, text):
    monkeypatch.setitem(indexes("role"), "no_answer", {"관리"})
    assert term_value("role", text)["codes"] == []


def test_eval_terms_resolved():
    texts = {(kind, t) for c in load_cases().values() for b in parts(c["expected"]["blocks"])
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
    assert value["status"] == ("confirmed" if expected[1] else "pending" if kind == "client" else "not_found")


def test_match():
    result = {"blocks": [{"type": "participation", "negate": False,
                          "client": {"match": "any", "texts": ["SKT", "LG전자"]},
                          "tech": {"match": "all", "texts": ["k8s", "몽고"]},
                          "role": {"match": "any", "texts": ["PM"]}}]}
    block = match(result)["blocks"][0]
    assert [(v["text"], v["codes"], v["status"]) for v in block["client"]["values"]] == [
        ("SKT", ["C0001"], "confirmed"), ("LG전자", [], "pending")]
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


@pytest.mark.parametrize("names", [
    {"client": {"match": "all", "texts": ["VEKTA", "SK네트웍스 상사 무역 시스템 구축"]}},
    {"client": {"match": "any", "texts": ["VEKTA"]}, "project": {"text": "SK네트웍스 상사 무역 시스템 구축"}},
])
def test_program_and_project_split(names):
    blocks = match({"blocks": [{"type": "participation", "negate": False, **names}]})["blocks"]
    assert [{k: b[k]["codes"] for k in ("program", "project") if k in b} for b in blocks] == [
        {"program": ["B0004"]}, {"project": ["P0001"]}]


def participated(*names, match_="all", **extra):
    return {"type": "participation", "negate": False, "client": {"match": match_, "texts": list(names)}, **extra}


def java_held(**extra):
    return {"type": "has_skill", "negate": False, "tech": {"match": "all", "texts": ["자바"]}, **extra}


def test_split_block_in_or_group_unsupported():
    """(SOFA 그리고 KEPLA) 또는 자바: 나눈 사업 블록에 같은 번호가 붙으면 SOFA 또는 KEPLA 또는 자바가 된다 (#142)."""
    with pytest.raises(Unsupported, match="또는"):
        match({"blocks": [participated("SOFA", "KEPLA", or_group=1), java_held(or_group=1)]})


def test_split_block_with_lone_number_stays_and():
    """번호가 혼자면 묶음이 아니라서 나누되, 나눈 블록끼리 묶이지 않게 번호를 뗀다."""
    blocks = match({"blocks": [participated("SOFA", "KEPLA", or_group=1), java_held()]})["blocks"]
    assert [b.get("program", {}).get("codes") for b in blocks] == [["B0011"], ["B0012"], None]
    assert not any("or_group" in b for b in blocks)


def test_or_group_kept_when_not_split():
    blocks = match({"blocks": [java_held(or_group=1), participated("SKT", match_="any", or_group=1)]})["blocks"]
    assert [b.get("or_group") for b in blocks] == [1, 1]


@pytest.mark.parametrize("texts", [["SKT", "SOFA"], ["SOFA", "KEPLA"]])
def test_either_names_moving_out_unsupported(texts):
    block = {"type": "participation", "negate": False, "client": {"match": "any", "texts": texts}}
    with pytest.raises(Unsupported, match="또는"):
        match({"blocks": [block]})


@pytest.mark.parametrize("name", ["KEPLA", "SK네트웍스 상사 무역 시스템 구축"])
def test_compare_side_with_two_names_unsupported(name):
    side = {"client": {"match": "all", "texts": ["SOFA", name]}}
    with pytest.raises(Unsupported, match="비교"):
        match({"blocks": [{"type": "compare", "negate": False, "left": side, "metric": "days"}]})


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
