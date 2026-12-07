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
# jev(app/db.py LATEST_RULES_SQL)와 같은 기준. 규칙마다 최신 판만 본다
RULES = """SELECT v.entity_type AS kind, v.alias_key, v.status, v.block_reason,
       CASE v.entity_type WHEN 'client' THEN v.client_id WHEN 'tech' THEN v.tech_id WHEN 'role' THEN v.role_id END AS id
  FROM dictionary.rule_version v
 WHERE v.entity_type = %s
   AND NOT EXISTS (SELECT 1 FROM dictionary.rule_version newer WHERE newer.rule_id = v.rule_id AND newer.revision > v.revision)"""
version = ContextVar("version", default=None)  # 요청마다 보는 그래프 적재 시각과 사전 판. 바뀌면 cached 함수가 새로 계산한다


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


def from_rds(sql, *params):
    """RDS 읽기 전용 조회. 접속 정보는 libpq 환경변수(PGHOST 등)에서 받는다."""
    import psycopg
    from psycopg.rows import dict_row
    try:
        with psycopg.connect("", connect_timeout=5, options="-c default_transaction_read_only=on -c statement_timeout=5000", row_factory=dict_row) as conn:
            return conn.execute(sql, params).fetchall()
    except psycopg.Error as e:  # 검색 API가 외부 장애(502)로 응답하게 한다
        raise RuntimeError(f"RDS 조회 실패: {type(e).__name__}") from e


def file_dictionary():
    return (data_dir() / "nor_dict").exists()


def dictionary_revision():
    """RDS 사전 판. 별칭을 추가하거나 끄면 올라간다. 로컬(nor_dict 파일)은 None."""
    if file_dictionary():
        return None
    if len(rows := from_rds("SELECT revision FROM dictionary.catalog")) != 1 or rows[0]["revision"] is None:
        raise RuntimeError("RDS 사전 판을 확인할 수 없습니다")
    return rows[0]["revision"]


@cached
def dictionary(kind):
    """표기 사전 {aliases: [(표기, 코드)], excluded: 애매해서 안 쓰는 표기, no_answer}. nor_dict가 없으면(배포) RDS에서 읽는다."""
    if file_dictionary():
        found = read(f"nor_dict/{kind}.json")
        return {"aliases": [(a, e["id"]) for e in found["entries"] for a in e["aliases"]],
                "excluded": [t for e in found["entries"] for t in e.get("context_required") or []],
                "no_answer": found["lookup"].get("no_answer") or []}
    if not (rows := from_rds(RULES, kind)):
        raise RuntimeError(f"RDS에 {kind} 사전이 없습니다")
    return {"aliases": [(r["alias_key"], r["id"]) for r in rows if r["status"] == "active" and r["id"]],
            "excluded": [r["alias_key"] for r in rows if r["status"] == "blocked" and r["block_reason"] == "AMBIGUOUS"],
            "no_answer": []}


@cached
def people():
    """직원 명단. n_raw가 없으면(배포) Neo4j에서 읽는다."""
    files = sorted((data_dir() / "n_raw").glob("*.json"))
    return [json.loads(path.read_text(encoding="utf-8")) for path in files] or from_graph("person")


@cached
def master(kind):
    """고객사, 기술 등의 목록. n_master가 없으면(배포) Neo4j에서 읽는다."""
    return read(f"n_master/{kind}.json") if (data_dir() / "n_master").exists() else from_graph(kind)
