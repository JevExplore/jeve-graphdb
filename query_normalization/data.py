import json
import os
from contextvars import ContextVar
from functools import cache, lru_cache, wraps
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
# n_master, n_raw 파일과 같은 칸으로 읽는다
QUERIES = {
    "person": "MATCH (p:Person) RETURN p.id AS person_id, p.name AS person_name ORDER BY person_id",
    "client": """MATCH (c:Client) OPTIONAL MATCH (c)-[:IN_DOMAIN]->(d:Domain)
RETURN c.id AS id, c.name AS name, coalesce(c.official_name, c.name) AS display_name, c.abbr AS abbr, d.id AS domain_id ORDER BY id""",
    "program": """MATCH (c:Client)<-[:FOR_CLIENT]-(g:Program)<-[:IN_PROGRAM]-(p:Project)-[:FOR_CLIENT]->(:Client) WITH c, g, p ORDER BY p.id
RETURN g.id AS id, g.name AS name, c.id AS client_id, collect(p.id) AS project_ids ORDER BY id""",
    "project_master": """MATCH (p:Project)-[:FOR_CLIENT]->(c:Client)
RETURN p.id AS id, p.name AS name, c.id AS client_id, coalesce(replace(toString(p.start), '-', ''), '') AS start_date,
       coalesce(replace(toString(p.end), '-', ''), '') AS end_date ORDER BY id""",
    "domain": "MATCH (d:Domain) RETURN d.id AS id, d.name AS name ORDER BY id",
    "role": "MATCH (r:Role) RETURN r.id AS id, r.group AS group, r.name AS name, r.full_name AS full_name, r.ko_name AS ko_name ORDER BY id",
    "tech": "MATCH (s:Skill) RETURN s.id AS id, s.name AS name, s.category AS category ORDER BY id",
}
version = ContextVar("version", default=None)  # 요청마다 보는 그래프 적재 시각. 바뀌면 cached 함수가 새로 계산한다


def cached(function):
    """그래프가 다시 적재되면 새로 계산하는 @cache."""
    stored = lru_cache(maxsize=8)(lambda _, *args: function(*args))
    wrapper = wraps(function)(lambda *args: stored(version.get(), *args))
    wrapper.cache_clear = stored.cache_clear
    return wrapper


@cache
def data_dir():
    load_dotenv(ROOT / ".env")
    if not (path := os.environ.get("DATA_DIR")):
        raise RuntimeError(".env에 DATA_DIR(n_data 폴더 경로)을 설정하세요")
    return Path(path)


def read(path):
    return json.loads((data_dir() / path).read_text(encoding="utf-8"))


def from_graph(kind):
    from cypher_conversion.run import run_cypher  # 맨 위에서 부르면 순환 import
    if not (rows := run_cypher(QUERIES[kind], {})):
        raise RuntimeError(f"Neo4j에 {kind} 목록이 없습니다")  # 적재 중에 읽은 빈 목록이 캐시에 남지 않게
    return rows


@cached
def people():
    """직원 명단. n_raw가 없으면(배포) Neo4j에서 읽는다."""
    files = sorted((data_dir() / "n_raw").glob("*.json"))
    return [json.loads(path.read_text(encoding="utf-8")) for path in files] or from_graph("person")


@cached
def master(kind):
    """고객사, 기술 등의 목록. n_master가 없으면(배포) Neo4j에서 읽는다."""
    return read(f"n_master/{kind}.json") if (data_dir() / "n_master").exists() else from_graph(kind)
