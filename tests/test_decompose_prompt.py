from collections import defaultdict

import pytest

from query_normalization.data import master
from query_normalization.decompose import PROMPT


@pytest.mark.needs_data
def test_prompt_tech_list_matches_master():
    """분해 프롬프트의 기술 목록이 master와 같아야 넓은 말을 풀어 적은 이름이 바로 코드로 바뀐다."""
    listed = PROMPT.split("기술 목록 (분류: 기술 이름)\n\n")[1].split("\n\n")[0]
    prompt = {category: set(names.split(", "))
              for category, names in (line.removeprefix("- ").split(": ", 1) for line in listed.splitlines())}
    want = defaultdict(set)
    for tech in master("tech"):
        want[tech["category"]].add(tech["name"])
    assert prompt == want
