import pytest

from query_normalization.masking import mask, unmask
from query_normalization.matching import match, resolve
from scripts.eval_decompose import load_cases


@pytest.mark.parametrize("kind, text, expected", [
    ("tech", "Kafka", ("S0050", "name")),
    ("tech", "k8s", ("S0116", "dictionary")),
    ("tech", "쿠버네티스", ("S0116", "dictionary")),
    ("tech", "MS_SQL", ("S0069", "loose")),
    ("tech", "PostgreSQL 16", ("S0071", "version")),
    ("tech", "오라클", (None, None)),
    ("role", "프로젝트관리자", ("R0001", "ko_name")),
    ("role", "Project Manager", ("R0001", "full_name")),
    ("role", "인프라 PL", ("R0003", "suffix")),
    ("role", "DBA", ("R0015", "name")),
    ("domain", "공공", ("D0006", "name")),
    ("domain", "금융", (None, None)),
])
def test_resolve(kind, text, expected):
    assert resolve(kind, text) == expected


def test_eval_terms_resolved():
    texts = {(kind, t) for c in load_cases().values() for b in c["expected"]["blocks"]
             for kind in ("tech", "role", "domain") for t in (b.get(kind) or {}).get("texts", [])}
    assert {t for kind, t in texts if not resolve(kind, t)[0]} == {"오라클", "금융"}


def test_match_after_unmask():
    _, names = mask("SKT랑 LG전자에서 k8s, 오라클 써본 PM")
    result = {"blocks": [{"type": "participation", "negate": False,
                          "client": {"match": "any", "texts": ["[고객사1]", "[고객사2]전자"]},
                          "tech": {"match": "all", "texts": ["k8s", "오라클"]},
                          "role": {"match": "any", "texts": ["PM"]}}]}
    block = match(unmask(result, names))["blocks"][0]
    assert [(v["text"], v["codes"], v["status"]) for v in block["client"]["values"]] == [
        ("SKT", ["C0001"], "confirmed"), ("LG전자", [], "ask_user")]
    assert [(v["text"], v["codes"], v["status"]) for v in block["tech"]["values"]] == [
        ("k8s", ["S0116"], "confirmed"), ("오라클", [], "pending")]
    assert block["role"] == {"match": "any", "values": [
        {"text": "PM", "codes": ["R0001"], "status": "confirmed", "method": "name"}]}


def test_match_after_split():
    _, names = mask("SOFA랑 KEPLA 둘 다 해본 PM")
    result = {"blocks": [{"type": "participation", "negate": False, "role": {"match": "any", "texts": ["[사업1]", "[사업2]", "PM"]}}]}
    blocks = match(unmask(result, names))["blocks"]
    assert [b["program"]["codes"] for b in blocks] == [["B0011"], ["B0012"]]
    assert [[v["codes"] for v in b["role"]["values"]] for b in blocks] == [[["R0001"]], [["R0001"]]]
