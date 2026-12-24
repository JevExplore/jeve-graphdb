"""만든 Cypher를 Neo4j에서 읽기 전용으로 실행한다.

접속 정보는 .env의 NEO4J_URI, NEO4J_USER, NEO4J_PASSWORD. 쓰기 쿼리는 읽기 트랜잭션에서 실패한다.
"""
import os
from functools import cache

from dotenv import load_dotenv
from neo4j import READ_ACCESS, GraphDatabase, unit_of_work

from cypher_conversion.build import build_cypher
from query_normalization.data import ROOT

TIMEOUT_SECONDS = 10


@cache
def driver():
    load_dotenv(ROOT / ".env")
    missing = [k for k in ("NEO4J_URI", "NEO4J_PASSWORD") if not os.environ.get(k)]
    if missing:
        raise RuntimeError(f".env에 {', '.join(missing)}가 없다 (예: NEO4J_URI=bolt://localhost:7687)")
    return GraphDatabase.driver(os.environ["NEO4J_URI"],
                                auth=(os.environ.get("NEO4J_USER", "neo4j"), os.environ["NEO4J_PASSWORD"]))


def run_cypher(cypher, params, timeout=TIMEOUT_SECONDS):
    @unit_of_work(timeout=timeout)
    def read(tx):
        return tx.run(cypher, params).data()

    with driver().session(default_access_mode=READ_ACCESS) as session:
        return session.execute_read(read)


def run(query, today=None):
    """조건 블록 결과 → 실행 결과 행 목록. today는 오늘로 볼 날짜 (없으면 실제 오늘)."""
    return run_cypher(*build_cypher(query, today))
