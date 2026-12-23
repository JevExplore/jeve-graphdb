"""분해 프롬프트, 평가 질문이 실제 n_data의 기술, 역할, 도메인 목록과 맞는지."""
from collections import defaultdict

import pytest

from query_normalization.data import master
from query_normalization.decompose import PROMPT
from query_normalization.matching import parts, resolve
from scripts.eval_decompose import load_cases

pytestmark = pytest.mark.needs_data


def test_prompt_tech_list_matches_master():
    """분해 프롬프트의 기술 목록이 master와 같아야 넓은 말을 풀어 적은 이름이 바로 코드로 바뀐다."""
    listed = PROMPT.split("기술 목록 (분류: 기술 이름)\n\n")[1].split("\n\n")[0]
    prompt = {category: set(names.split(", "))
              for category, names in (line.removeprefix("- ").split(": ", 1) for line in listed.splitlines())}
    want = defaultdict(set)
    for tech in master("tech"):
        want[tech["category"]].add(tech["name"])
    assert prompt == want


def test_eval_terms_resolved():
    texts = {(kind, t) for c in load_cases().values() for b in parts(c["expected"]["blocks"])
             for kind in ("tech", "role", "domain") for t in (b.get(kind) or {}).get("texts", [])}
    assert {t for kind, t in texts if not resolve(kind, t)[0]} == {"금융"}
