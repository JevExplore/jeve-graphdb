"""프로젝트 임베딩을 Neo4j Project 노드와 벡터 색인에 둔다 (#135).

검색 에이전트(query_normalization/projects.py)는 질문만 임베딩하고 후보는 이 색인에서 읽는다.
글자는 예전 파일 캐시와 같은 "고객사 화면 이름 프로젝트명"이라 #76 평가가 그대로다.
embedding_key(모델 + 글자 해시)가 같으면 다시 적재해도 OpenAI를 부르지 않고 이전 벡터를 쓴다.

    python -m graph_load.embed --uri bolt://127.0.0.1:27687 --yes   # 다시 적재하지 않고 지금 그래프에 채우기
"""
import argparse
import hashlib
import os
import sys

from query_normalization.projects import DIMENSIONS, EMBED_MODEL, INDEX, embed

INDEX_SCHEMA = (f"CREATE VECTOR INDEX {INDEX} IF NOT EXISTS FOR (p:Project) ON (p.embedding) OPTIONS {{indexConfig: "
                f"{{`vector.dimensions`: {DIMENSIONS}, `vector.similarity_function`: 'cosine'}}}}")
BATCH = 100  # 한 줄이 3072칸이라 노드 적재(1000)보다 작게


def project_text(name, client=None):
    return f"{client} {name}" if client else name


def key(text):
    return hashlib.sha256(f"{EMBED_MODEL}:{DIMENSIONS}:{text}".encode()).hexdigest()[:16]


def table_texts(tables):
    """RDS 표 → {프로젝트 ID: 글자}. 고객사는 화면 이름(display_name), 없으면 정식 이름."""
    clients = {c["client_id"]: (c.get("display_name") or "").strip() or (c.get("name") or "").strip()
               for c in tables["client"]}
    return {p["project_id"]: project_text(p["name"].strip(), clients.get((p.get("client_id") or "").strip()))
            for p in tables["project"]}


def existing(session):
    """지금 그래프에 있는 {embedding_key: 벡터}. 지우기 전에 읽어 둔다."""
    rows = session.run("MATCH (p:Project) WHERE p.embedding_key IS NOT NULL AND p.embedding IS NOT NULL "
                       "RETURN p.embedding_key AS key, p.embedding AS embedding").data()
    return {r["key"]: r["embedding"] for r in rows}


def vectors(texts, old, embed_fn=None):
    """{프로젝트 ID: 글자} → ({ID: (키, 벡터)}, 새로 임베딩한 수). 키가 old에 있으면 그대로 쓴다."""
    keys = {pid: key(text) for pid, text in texts.items()}
    new = list(dict.fromkeys(k for k in keys.values() if k not in old))
    by_key = dict(old)
    if new:
        text_of = {k: texts[pid] for pid, k in keys.items()}
        got = (embed_fn or embed)([text_of[k] for k in new])
        if len(got) != len(new) or any(len(v) != DIMENSIONS for v in got):
            raise RuntimeError(f"임베딩 크기가 맞지 않다: {len(got)}개, 기대 {len(new)}개 × {DIMENSIONS}")
        by_key.update(zip(new, got))
    return {pid: (k, by_key[k]) for pid, k in keys.items()}, len(new)


def attach(graph, found):
    """적재할 Project props에 embedding, embedding_key를 넣는다."""
    for n in graph["nodes"]:
        if n["label"] == "Project" and n["props"]["id"] in found:
            n["props"]["embedding_key"], n["props"]["embedding"] = found[n["props"]["id"]]


def graph_texts(session):
    """지금 그래프의 {프로젝트 ID: 글자}. 고객사는 official_name(화면 이름), 없으면 name."""
    rows = session.run("MATCH (p:Project) OPTIONAL MATCH (p)-[:FOR_CLIENT]->(c:Client) "
                       "RETURN p.id AS id, p.name AS name, coalesce(c.official_name, c.name) AS client").data()
    return {r["id"]: project_text(r["name"], r["client"]) for r in rows}


def fill(session):
    """다시 적재하지 않고 지금 그래프 Project에 빠졌거나 바뀐 임베딩만 넣는다. (프로젝트 수, 새로 임베딩한 수)."""
    session.run(INDEX_SCHEMA).consume()
    found, made = vectors(graph_texts(session), existing(session))
    rows = [{"id": pid, "key": k, "embedding": v} for pid, (k, v) in found.items()]

    def write(tx):
        for i in range(0, len(rows), BATCH):
            tx.run("UNWIND $rows AS r MATCH (p:Project {id: r.id}) "
                   "SET p.embedding_key = r.key, p.embedding = r.embedding", rows=rows[i:i + BATCH]).consume()
        # 11/26 적재 그래프의 Meta에는 id가 없다. 에이전트(agent/server.py base_date)처럼 라벨로만 찾는다
        tx.run("MATCH (m:Meta) SET m.embedding_model = $model", model=EMBED_MODEL).consume()

    session.execute_write(write)
    return len(rows), made


def main():
    parser = argparse.ArgumentParser(description="지금 그래프의 Project에 임베딩 채우기")
    parser.add_argument("--uri", help="대상 Neo4j (예: bolt://127.0.0.1:27687)")
    parser.add_argument("--yes", action="store_true", help="대상 그래프의 Project에 쓰기")
    args = parser.parse_args()
    if not args.uri or not args.yes:
        sys.exit("쓰려면 --uri와 --yes를 같이 준다")

    from dotenv import load_dotenv
    from neo4j import GraphDatabase
    from query_normalization.data import ROOT

    load_dotenv(ROOT / ".env")
    driver = GraphDatabase.driver(args.uri, auth=(os.environ.get("NEO4J_USER", "neo4j"), os.environ["NEO4J_PASSWORD"]))
    with driver.session(database=os.environ.get("NEO4J_DATABASE", "neo4j")) as session:
        total, made = fill(session)
    driver.close()
    print(f"Project {total}개, 새로 임베딩 {made}개")


if __name__ == "__main__":
    main()
