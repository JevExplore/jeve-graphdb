import json
import os
from functools import cache
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent


@cache
def data_dir():
    load_dotenv(ROOT / ".env")
    if not (path := os.environ.get("DATA_DIR")):
        raise RuntimeError(".env에 DATA_DIR(n_data 폴더 경로)을 설정하세요")
    return Path(path)


def read(path):
    return json.loads((data_dir() / path).read_text(encoding="utf-8"))


@cache
def people():
    return [json.loads(path.read_text(encoding="utf-8")) for path in sorted((data_dir() / "n_raw").glob("*.json"))]
