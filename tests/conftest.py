import os

import pytest
from dotenv import load_dotenv

from query_normalization.masking import ROOT


def pytest_runtest_setup(item):
    load_dotenv(ROOT / ".env")
    if not os.path.isdir(os.environ.get("SKELETON_DIR", "")):
        pytest.skip("SKELETON_DIR(팀 공유 데이터)가 없어 건너뜀")
