import os

import pytest
from dotenv import load_dotenv

from query_normalization.data import ROOT

# CI(ci.yml)만 정한다. 건너뛰면 안 되는 테스트가 접속 실패나 경로 오타로 조용히 빠지지 않게 실패로 바꾼다.
# needs_data: 그 표시가 있는 테스트만 건너뛸 수 있음, none: 하나도 건너뛸 수 없음, 없음(로컬): 상관없음
SKIP_ALLOWED = os.environ.get("SKIP_ALLOWED")


def pytest_configure(config):
    os.environ["LLM_MODE"] = ""  # .env에 recorded를 넣어 둔 컴퓨터에서도 평소 경로를 본다
    config.addinivalue_line("markers", "needs_data: DATA_DIR(n_data)의 명단, 사전을 읽는 테스트. DATA_DIR이 없으면 건너뜀")


def pytest_runtest_setup(item):
    load_dotenv(ROOT / ".env")
    if item.get_closest_marker("needs_data") and not os.path.isdir(os.environ.get("DATA_DIR", "")):
        pytest.skip("DATA_DIR(n_data)가 없어 건너뜀")


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    allowed = not SKIP_ALLOWED or (SKIP_ALLOWED == "needs_data" and item.get_closest_marker("needs_data"))
    if report.skipped and not allowed and not hasattr(report, "wasxfail"):
        reason = report.longrepr[2] if isinstance(report.longrepr, tuple) else report.longrepr
        report.outcome, report.longrepr = "failed", f"CI에서 건너뛰면 안 되는 테스트 (SKIP_ALLOWED={SKIP_ALLOWED}): {reason}"
    return report
