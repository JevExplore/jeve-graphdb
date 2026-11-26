import os

import pytest
from dotenv import load_dotenv

from query_normalization.masking import ROOT


def pytest_runtest_setup(item):
    load_dotenv(ROOT / ".env")
    if not os.path.isdir(os.environ.get("DATA_DIR", "")):
        pytest.skip("DATA_DIR(n_data)가 없어 건너뜀")
