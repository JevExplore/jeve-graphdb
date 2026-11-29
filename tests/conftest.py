import os

import pytest
from dotenv import load_dotenv

from query_normalization.masking import ROOT

# 명단, 사전(DATA_DIR의 n_data)을 읽는 테스트. DATA_DIR이 없으면 이것만 건너뛰고 나머지(블록 변환 입력 검사 등)는 돌린다.
# 데이터를 읽는 테스트 파일을 새로 만들면 여기에 넣는다
NEEDS_DATA_FILES = {"test_ask.py", "test_jev.py", "test_masking.py", "test_matching.py", "test_pipeline.py"}
NEEDS_DATA_TESTS = {("test_cypher.py", "test_same_as_reference")}  # 파일 안에서 이 테스트만 tests/reference.py로 데이터를 읽음


def needs_data(item):
    return item.path.name in NEEDS_DATA_FILES or (item.path.name, item.originalname) in NEEDS_DATA_TESTS


def pytest_runtest_setup(item):
    load_dotenv(ROOT / ".env")
    if needs_data(item) and not os.path.isdir(os.environ.get("DATA_DIR", "")):
        pytest.skip("DATA_DIR(n_data)가 없어 건너뜀")
