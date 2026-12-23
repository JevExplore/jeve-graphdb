"""프로젝트·사업 임베딩을 Neo4j ProjectEmbedding 노드와 벡터 색인에 둔다 (#135).

검색 에이전트(query_normalization/projects.py)는 질문만 임베딩하고 후보는 이 색인에서 읽는다.
글자는 예전 파일 캐시와 같은 "고객사 정식 이름 프로젝트명"(n_master/client.json의 name = RDS client.name)이라 #76 평가가 그대로다.
사업도 같은 노드·색인에 "고객사 정식 이름 사업명"으로 둔다 (id가 사업 ID). 소속 프로젝트가 위에 안 와도 사업 이름으로 후보에 오게.
검색 에이전트도 질의 앞에 같은 이름을 붙인다.

- 벡터는 Project, Program에 붙이지 않고 선 없는 ProjectEmbedding {id: 프로젝트 또는 사업 ID}에 둔다. Project에 붙이면 근거 경로,
  Text2Cypher 결과처럼 Project 노드를 통째로 받는 곳마다 3072칸이 같이 실려 온다
- 전체 적재는 LABELS 노드만 지워서 ProjectEmbedding은 남는다. 선이 없어서 Crossing에도 안 걸린다
- key(모델 + 글자 해시)가 같으면 OpenAI를 부르지 않고 이전 벡터를 쓴다. 바뀐 프로젝트만 쓰고, 없어진 프로젝트는 지운다

    python -m graph_load.embed --uri bolt://127.0.0.1:27687 --yes   # 다시 적재하지 않고 지금 그래프에 채우기

OpenAI는 쓰기 전에 부르고, 무엇을 쓰고 지울지는 쓰기 트랜잭션 안에서 그때 색인에 있는 key와 비교해 정한다.
전체 적재 두 건이 겹쳐도 나중에 커밋하는 쪽이 자기 그래프에 맞게 고친다. 채우기(fill)는 Meta 쓰기 잠금을 잡은 뒤 이름을 다시 읽어서
그 사이 적재가 이름을 바꿨으면 쓰지 않고 멈춘다.
"""
import argparse
import hashlib
import os
import sys

from query_normalization.projects import DIMENSIONS, EMBED_MODEL, INDEX, embed

LABEL = "ProjectEmbedding"
SCHEMA = [
    f"CREATE CONSTRAINT project_embedding_id IF NOT EXISTS FOR (e:{LABEL}) REQUIRE e.id IS UNIQUE",
    f"CREATE VECTOR INDEX {INDEX} IF NOT EXISTS FOR (e:{LABEL}) ON (e.embedding) OPTIONS {{indexConfig: "
    f"{{`vector.dimensions`: {DIMENSIONS}, `vector.similarity_function`: 'cosine'}}}}",
]
BATCH = 100  # 한 줄이 3072칸이라 노드 적재(1000)보다 작게
MINE = "labels(p) = ['Project']"  # 전체 적재처럼 이 그래프 Project만. 팀 실험 그래프(:Project:JevLab 등)는 안 건드린다
WAIT_SECONDS = 300


def project_text(name, client=None):
    """"고객사 프로젝트명". 빈 칸은 뺀다 (적재 CSV는 빈 글자, 그래프는 None으로 와서 둘을 같게)."""
    return " ".join(filter(None, ((client or "").strip(), (name or "").strip())))


def key(text):
    return hashlib.sha256(f"{EMBED_MODEL}:{DIMENSIONS}:{text}".encode()).hexdigest()[:16]


def table_texts(tables):
    """RDS 표 → {프로젝트·사업 ID: 글자}. 고객사는 정식 이름(name). 화면 이름(display_name)과 21곳이 달라서 쓰지 않는다."""
    clients = {c["client_id"]: (c.get("name") or "").strip() for c in tables["client"]}
    return {row[id_key]: project_text(row["name"], clients.get((row.get("client_id") or "").strip()))
            for table, id_key in (("project", "project_id"), ("program", "program_id")) for row in tables[table]}


def graph_texts(session):
    """지금 그래프의 {프로젝트·사업 ID: 글자}. 고객사는 정식 이름(Client.name). 이 그래프 노드만 (팀 실험 그래프 제외)."""
    rows = session.run("MATCH (p) WHERE labels(p) IN [['Project'], ['Program']] OPTIONAL MATCH (p)-[:FOR_CLIENT]->(c:Client) "
                       "RETURN p.id AS id, p.name AS name, c.name AS client").data()
    return {r["id"]: project_text(r["name"], r["client"]) for r in rows}


def existing(session):
    """({프로젝트 ID: (key, 벡터)} 지금 ProjectEmbedding, {key: 벡터} 다시 쓸 수 있는 벡터 전부).
    처음 PR판처럼 Project에 붙어 있던 벡터도 다시 쓸 수 있게 같이 읽는다."""
    stored = {r["id"]: (r["key"], r["embedding"]) for r in session.run(
        f"MATCH (e:{LABEL}) WHERE e.key IS NOT NULL AND e.embedding IS NOT NULL "
        "RETURN e.id AS id, e.key AS key, e.embedding AS embedding").data()}
    legacy = session.run(f"MATCH (p:Project) WHERE {MINE} AND p.embedding_key IS NOT NULL AND p.embedding IS NOT NULL "
                         "RETURN p.embedding_key AS key, p.embedding AS embedding").data()
    return stored, {**{r["key"]: r["embedding"] for r in legacy}, **dict(stored.values())}


def vectors(texts, pool, embed_fn=None):
    """{프로젝트 ID: 글자} → ({ID: (key, 벡터)}, 새로 임베딩한 수). key가 pool에 있으면 그대로 쓴다."""
    keys = {pid: key(text) for pid, text in texts.items()}
    new = list(dict.fromkeys(k for k in keys.values() if k not in pool))
    by_key = dict(pool)
    if new:
        text_of = {k: texts[pid] for pid, k in keys.items()}
        got = (embed_fn or embed)([text_of[k] for k in new])
        if len(got) != len(new) or any(len(v) != DIMENSIONS for v in got):
            raise RuntimeError(f"임베딩 크기가 맞지 않다: {len(got)}개, 기대 {len(new)}개 × {DIMENSIONS}")
        by_key.update(zip(new, got))
    return {pid: (k, by_key[k]) for pid, k in keys.items()}, len(new)


def current(tx):
    """지금 색인의 {ID: (key,)}. 쓰기 트랜잭션 안에서 읽는다."""
    return {r["id"]: (r["key"],) for r in tx.run(f"MATCH (e:{LABEL}) RETURN e.id AS id, e.key AS key")}


def changes(found, stored):
    """(쓸 줄, 지울 ID). key가 그대로인 프로젝트는 다시 쓰지 않는다."""
    rows = [{"id": pid, "key": k, "embedding": v} for pid, (k, v) in found.items()
            if stored.get(pid, (None,))[0] != k]
    return rows, sorted(stored.keys() - found.keys())


def sync(tx, rows, gone):
    for i in range(0, len(rows), BATCH):
        tx.run(f"UNWIND $rows AS r MERGE (e:{LABEL} {{id: r.id}}) SET e.key = r.key, e.embedding = r.embedding",
               rows=rows[i:i + BATCH]).consume()
    tx.run(f"MATCH (e:{LABEL}) WHERE e.id IN $gone DELETE e", gone=gone).consume()


def prepare(session, texts):
    """임베딩을 만들어 ({ID: (key, 벡터)} 맞춰야 할 전체, 새로 임베딩한 수)로. 그래프에 쓰기 전에 부른다 (OpenAI가 실패하면 아무것도 안 바뀜)."""
    _, pool = existing(session)
    return vectors({pid: text for pid, text in texts.items() if text}, pool)  # 이름, 고객사 둘 다 없으면 안 넣음


def apply(tx, found):
    """쓰기 트랜잭션 안에서 지금 색인과 비교해 바뀐 것만 쓰고 없어진 것은 지운다. (쓴 수, 지운 수)."""
    rows, gone = changes(found, current(tx))
    sync(tx, rows, gone)
    return len(rows), len(gone)


def fill(session):
    """다시 적재하지 않고 지금 그래프 프로젝트의 임베딩을 맞춘다. 처음 PR판의 Project 벡터는 옮기고 지운다.
    (쓴 수, 지운 수, 새로 임베딩한 수)."""
    texts = graph_texts(session)
    found, made = prepare(session, texts)  # OpenAI가 실패하면 색인도 만들지 않고 끝난다
    for stmt in SCHEMA:
        session.run(stmt).consume()

    def write(tx):
        # Meta를 먼저 고쳐 쓰기 잠금을 잡는다. 전체 적재는 트랜잭션 초반에 Meta를 지우므로 둘이 차례로만 돈다.
        # 적재가 먼저 잡았으면 커밋까지 기다렸다가 지워진 Meta라 실패하거나, 새 이름을 읽어 아래에서 멈춘다.
        # 11/26 적재 그래프의 Meta에는 id가 없다. 에이전트(agent/server.py base_date)처럼 라벨로만 찾는다
        tx.run("MATCH (m:Meta) WHERE labels(m) = ['Meta'] SET m.embedding_model = $model", model=EMBED_MODEL).consume()
        if graph_texts(tx) != texts:
            raise RuntimeError("임베딩을 만드는 동안 그래프가 다시 적재됨. 다시 실행")
        counts = apply(tx, found)
        tx.run(f"MATCH (p:Project) WHERE {MINE} AND (p.embedding IS NOT NULL OR p.embedding_key IS NOT NULL) "
               "REMOVE p.embedding, p.embedding_key").consume()
        return counts

    wrote, removed = session.execute_write(write)
    session.run("CALL db.awaitIndexes($seconds)", seconds=WAIT_SECONDS).consume()
    return wrote, removed, made


def main():
    parser = argparse.ArgumentParser(description="지금 그래프의 프로젝트 임베딩 채우기")
    parser.add_argument("--uri", help="대상 Neo4j (예: bolt://127.0.0.1:27687)")
    parser.add_argument("--yes", action="store_true", help="대상 그래프에 쓰기")
    args = parser.parse_args()
    if not args.uri or not args.yes:
        sys.exit("쓰려면 --uri와 --yes를 같이 준다")

    from dotenv import load_dotenv
    from neo4j import GraphDatabase

    from query_normalization.data import ROOT

    load_dotenv(ROOT / ".env")
    driver = GraphDatabase.driver(args.uri, auth=(os.environ.get("NEO4J_USER", "neo4j"), os.environ["NEO4J_PASSWORD"]))
    with driver.session(database=os.environ.get("NEO4J_DATABASE") or None) as session:  # 비면 에이전트처럼 드라이버 기본값
        wrote, removed, made = fill(session)
    driver.close()
    print(f"임베딩 씀 {wrote}개, 지움 {removed}개, 새로 임베딩 {made}개. 색인 {INDEX} ONLINE")


if __name__ == "__main__":
    main()
