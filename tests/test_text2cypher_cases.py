"""Text2Cypher 평가 케이스 파일 형식 검사 (Neo4j 없이 돈다). 정답 값 자체는 scripts/text2cypher_expected.py로 뽑는다."""
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CASES = json.loads((ROOT / "tests" / "text2cypher_cases.json").read_text(encoding="utf-8"))
REASONS = {"PATH", "ORDER", "COMPARE", "AGG", "OTHER"}


def test_file_header():
    assert CASES["data_version"] and CASES["as_of"]
    assert len({c["id"] for c in CASES["cases"]}) == len(CASES["cases"])


@pytest.mark.parametrize("case", CASES["cases"], ids=lambda c: c["id"])
def test_case_shape(case):
    assert case["reason"] in REASONS
    assert case["question"] and case["interpretation"]
    ready = case["input"]
    assert ready["fallback"]["reason"] == case["reason"]
    assert "TODO" not in json.dumps(ready), "코드가 덜 채워졌다"
    # 이름은 원문 질문에 있고, 블록 코드는 확정 값이다
    assert ready["question"] == case["question"]
    for name in ready.get("names", []):
        assert name["text"] in ready["question"] and name["codes"]
    for block in ready["blocks"]:
        for field in block.values():
            if isinstance(field, dict):
                for v in field.get("values", [field]):
                    assert v["status"] == "confirmed" and v["codes"]
    # 정답은 id 목록이고 비어 있지 않다 (0개면 질문을 바꾼다)
    ids = case["expected"]["ids"]
    assert ids and ids == sorted(set(ids))


def test_every_case_has_answer_rule():
    import sys
    sys.path.insert(0, str(ROOT / "scripts"))
    from text2cypher_expected import ANSWERS
    assert set(ANSWERS) == {c["id"] for c in CASES["cases"]}


def test_expected_days_follow_block_rules():
    """정답 기간 합도 블록 변환과 같은 기준 (#157). 아직 시작 안 한 이력은 빼고, 예정 종료는 오늘까지만."""
    import sys
    from datetime import date
    sys.path.insert(0, str(ROOT / "scripts"))
    from text2cypher_expected import merged_days, row_days
    today = date(2026, 12, 1)
    planned = {"start": today, "end": date(2026, 12, 10)}  # 오늘 시작, 9일 뒤 끝날 예정
    future = {"start": date(2026, 12, 2), "end": date(2026, 12, 31)}
    open_ended = {"start": date(2026, 11, 30), "end": None}
    assert merged_days([planned], today) == 1
    assert merged_days([future], today) == 0
    assert merged_days([open_ended, planned], today) == 2
    assert row_days(planned, today) == 10  # 한 건씩 재는 질문(T11, T12)은 그대로
