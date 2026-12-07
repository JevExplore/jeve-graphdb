"""검색 방식 비교 질문셋 형식 검사 (docs/search_compare_cases.md). 정답 값은 아직 비어 있어도 된다 (status: draft)."""
import json
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CASES = json.loads((ROOT / "tests" / "search_compare_cases.json").read_text(encoding="utf-8"))
T2C = {c["id"]: c for c in json.loads((ROOT / "tests" / "text2cypher_cases.json").read_text(encoding="utf-8"))["cases"]}

CELLS = {
    "L1": {"participation.client", "participation.project", "participation.program", "has_skill.tech",
           "participation.role", "participation.domain", "hire_period", "pre_hire"},
    "L2": {"participation.client", "match.all", "match.any", "period.year", "period.current"},
    "L3": {"blocks.and", "negate", "or_group", "worked_with", "worked_with.scope", "program_all_stages", "compare"},
    "L4": {"answer.count", "answer.top_n"},
    "L5": {"name.abbr", "name.alias", "name.typo", "name.vector"},
    "L6": {"fallback.PATH", "fallback.ORDER", "fallback.COMPARE", "fallback.AGG"},
    "L7": {"raw.certificate", "raw.award", "raw.activity", "raw.job_profile", "raw.team", "raw.work_detail"},
}
TAGS = set().union(*CELLS.values()) | {"participation.tech"}
PER_CELL = 2


def test_ids_in_order():
    ids = [c["id"] for c in CASES["cases"]]
    assert ids == [f"S{i:02d}" for i in range(1, len(ids) + 1)]


def test_at_most_two_per_cell():
    count = Counter((c["level"], c["covers"][0]) for c in CASES["cases"])
    over = {cell: n for cell, n in count.items() if n > PER_CELL}
    assert not over


def test_every_cell_has_a_question():
    have = {(c["level"], c["covers"][0]) for c in CASES["cases"]}
    missing = {(level, tag) for level, tags in CELLS.items() for tag in tags} - have
    assert not missing


def test_questions_unique():
    questions = [c["question"] for c in CASES["cases"]]
    assert len(set(questions)) == len(questions)


@pytest.mark.parametrize("case", CASES["cases"], ids=lambda c: c["id"])
def test_case_shape(case):
    assert case["covers"][0] in CELLS[case["level"]]
    assert set(case["covers"]) <= TAGS
    assert case["side"] in {"both", "graph", "rag"}
    assert case["answer_shape"] in {"find", "count", "top_n"}
    assert case["question"] and case["interpretation"]
    if case["level"] == "L7":
        assert case["side"] == "rag"
    expected = case["expected"]
    ids = expected["ids"]
    if case["answer_shape"] == "top_n":
        assert len(ids) == len(set(ids)) == expected.get("n", len(ids)), "top_n은 순서대로 n명"
    else:
        assert ids == sorted(set(ids))
    assert len(expected.get("names", ids)) == len(ids)
    assert set(expected["evidence"]) <= set(ids)
    if CASES["as_of"]:
        assert ids, "정답이 0명이면 질문을 바꾼다"
        assert len(ids) <= 60, "RAG 후보 상한(60명)을 넘는 정답은 넣지 않는다"
        assert CASES["data_version"]
        if case["answer_shape"] == "count":
            assert expected["count"] == len(ids)


@pytest.mark.parametrize("case", [c for c in CASES["cases"] if c["source"]], ids=lambda c: c["id"])
def test_source_matches_text2cypher_case(case):
    """L6은 text2cypher_cases에서 옮긴다. 질문, 해석이 같아야 정답도 같다."""
    src = T2C[case["source"]]
    assert case["covers"] == [f"fallback.{src['reason']}"]
    assert case["question"] == src["question"]
    assert case["interpretation"] == src["interpretation"]
    assert len(src["expected"]["ids"]) <= 60, "RAG 후보 상한(60명)을 넘는 정답은 넣지 않는다"
