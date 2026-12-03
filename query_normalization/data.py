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
    """직원 명단. n_raw가 없으면(배포) Neo4j에서 읽는다."""
    if files := sorted((data_dir() / "n_raw").glob("*.json")):
        return [json.loads(path.read_text(encoding="utf-8")) for path in files]
    from cypher_conversion.run import run_cypher  # 맨 위에서 부르면 순환 import
    if not (rows := run_cypher("MATCH (p:Person) RETURN p.id AS person_id, p.name AS person_name", {})):
        raise RuntimeError("Neo4j에 Person이 없습니다")  # 적재 중에 읽은 빈 명단이 캐시에 남지 않게
    return rows
