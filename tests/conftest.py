import json
import os
from contextvars import ContextVar
from pathlib import Path

import pytest
from dotenv import load_dotenv

from agent import history
from query_normalization import data
from query_normalization.data import ROOT

# CI(ci.yml)만 정한다. 건너뛰면 안 되는 테스트가 접속 실패나 경로 오타로 조용히 빠지지 않게 실패로 바꾼다.
# needs_data: 그 표시가 있는 테스트만 건너뛸 수 있음, none: 하나도 건너뛸 수 없음, 없음(로컬): 상관없음
SKIP_ALLOWED = os.environ.get("SKIP_ALLOWED")


def pytest_configure(config):
    os.environ["LLM_MODE"] = ""  # .env에 recorded를 넣어 둔 컴퓨터에서도 평소 경로를 본다
    os.environ["RULE_DECOMPOSE"] = "off"  # LLM이 나눈 결과를 넣고 보는 테스트가 많다. 규칙 분해(#219)는 test_simple.py가 켜고 본다
    config.addinivalue_line("markers", "needs_data: 실제 n_data(DATA_DIR)와 맞는지 보는 테스트. DATA_DIR이 없으면 건너뜀. 이름, 코드 목록만 필요하면 fixed_names를 쓴다")


def pytest_runtest_setup(item):
    load_dotenv(ROOT / ".env")
    if item.get_closest_marker("needs_data") and not os.path.isdir(os.environ.get("DATA_DIR", "")):
        pytest.skip("DATA_DIR(n_data)가 없어 건너뜀")


@pytest.fixture(autouse=True)
def no_history(monkeypatch):
    """추천순에 쓰는 이력(agent/history.py)을 뒤에서 읽지 않는다. 순서를 보는 테스트는 이력을 직접 넣는다."""
    monkeypatch.setattr(history, "refresh", lambda version: None)
    monkeypatch.setattr(history, "_held", None)


@pytest.fixture(scope="session")
def names_dir(tmp_path_factory):
    """tests/fixtures/names.json을 n_data와 같은 폴더 모양으로 푼다."""
    folder = tmp_path_factory.mktemp("names")
    names = json.loads(Path(__file__).with_name("fixtures").joinpath("names.json").read_text(encoding="utf-8"))
    people = {f"n_raw/{code}.json": {"person_id": code, "person_name": name} for code, name in names["people"].items()}
    for path, content in {**names["files"], **people}.items():
        (folder / path).parent.mkdir(exist_ok=True)
        (folder / path).write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
    return folder


@pytest.fixture
def fixed_names(monkeypatch, names_dir):
    """이름, 코드 목록을 names.json으로 고정한다. DATA_DIR에 무엇이 있든, 없든 결과가 같다."""
    monkeypatch.setattr(data, "data_dir", lambda: names_dir)
    # cached 함수가 다른 테스트와 명단, 사전을 나눠 쓰지 않게. set()은 검색 API가 띄우는 스레드에 안 전해져서 변수째 바꾼다
    monkeypatch.setattr(data, "version", ContextVar("version", default=names_dir))


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    allowed = not SKIP_ALLOWED or (SKIP_ALLOWED == "needs_data" and item.get_closest_marker("needs_data"))
    if report.skipped and not allowed and not hasattr(report, "wasxfail"):
        reason = report.longrepr[2] if isinstance(report.longrepr, tuple) else report.longrepr
        report.outcome, report.longrepr = "failed", f"CI에서 건너뛰면 안 되는 테스트 (SKIP_ALLOWED={SKIP_ALLOWED}): {reason}"
    return report
