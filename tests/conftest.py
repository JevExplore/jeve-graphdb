import os

import pytest
from dotenv import load_dotenv

from query_normalization.data import ROOT


def pytest_configure(config):
    os.environ["LLM_MODE"] = ""  # .env에 recorded를 넣어 둔 컴퓨터에서도 평소 경로를 본다
    config.addinivalue_line("markers", "needs_data: DATA_DIR(n_data)의 명단, 사전을 읽는 테스트. DATA_DIR이 없으면 건너뜀")


def pytest_runtest_setup(item):
    load_dotenv(ROOT / ".env")
    if item.get_closest_marker("needs_data") and not os.path.isdir(os.environ.get("DATA_DIR", "")):
        pytest.skip("DATA_DIR(n_data)가 없어 건너뜀")
