"""RDS → Neo4j 전체 적재 (#31). 이 그래프의 라벨만 지우고 처음부터 다시 만든다.

    python -m graph_load.load <CSV 폴더> --base-date 2026-12-01 --dry-run [--out built.json]
    python -m graph_load.load <CSV 폴더> --base-date 2026-12-01 --uri bolt://127.0.0.1:27687 --yes

- 대상은 --uri로만 받는다. .env의 NEO4J_URI(평소 검색용 공용 그래프)로 실수로 적재하지 않게
- 계정은 .env의 NEO4J_USER, NEO4J_PASSWORD
- 지우는 것은 LABELS + Meta뿐. 팀 실험 그래프(JevLab 등)는 남긴다
- 공용 그래프에 다시 적재할 때는 팀에 먼저 알린다
"""
import argparse
import hashlib
import json
import os
import sys
from collections import Counter, defaultdict
from datetime import date

from graph_load import rules
from graph_load.compare import to_file
from graph_load.rds import TABLES, read_csv_dir

BATCH = 1000
DATA_TABLES = ("person", "participation", "participation_segment", "segment_role", "segment_tech", "person_tech")
MASTER_TABLES = ("project", "client", "domain", "program", "tech", "role")

SCHEMA = [
    *[f"CREATE CONSTRAINT {label.lower()}_id IF NOT EXISTS FOR (n:{label}) REQUIRE n.id IS UNIQUE" for label in rules.LABELS],
    "CREATE INDEX participated_in_pid IF NOT EXISTS FOR ()-[r:PARTICIPATED_IN]-() ON (r.participation_id)",
    "CREATE INDEX pre_hire_pid IF NOT EXISTS FOR ()-[r:PRE_HIRE_SERVED]-() ON (r.participation_id)",
]


def version(tables, names):
    """표 내용 해시 (행 순서와 무관). 같은 데이터면 같은 값."""
    h = hashlib.sha256()
    for name in names:
        for row in sorted(json.dumps(r, ensure_ascii=False, sort_keys=True) for r in tables[name]):
            h.update(row.encode())
    return h.hexdigest()[:12]


def meta(tables, base_date):
    return {"data_version": version(tables, DATA_TABLES), "master_version": version(tables, MASTER_TABLES),
            "base_date": base_date, "source": "RDS final.*, master.*, identity.person"}


def summary(graph):
    nodes = Counter(n["label"] for n in graph["nodes"])
    edges = Counter(e["type"] for e in graph["edges"])
    return "노드 " + ", ".join(f"{k} {v}" for k, v in sorted(nodes.items())) + "\n선 " + ", ".join(
        f"{k} {v}" for k, v in sorted(edges.items()))


def write(session, graph, info):
    """지우고 다시 만든다. 노드 → 선 → Meta 순서."""
    for stmt in SCHEMA:
        session.run(stmt).consume()
    labels = " OR ".join(f"n:{label}" for label in (*rules.LABELS, "Meta"))
    session.run(f"MATCH (n) WHERE {labels} CALL (n) {{ DETACH DELETE n }} IN TRANSACTIONS OF 5000 ROWS").consume()

    by_label = defaultdict(list)
    for n in graph["nodes"]:
        by_label[n["label"]].append(n["props"])
    for label in rules.LABELS:
        run_batches(session, f"UNWIND $rows AS r CREATE (n:{label}) SET n = r", by_label[label])

    label_of = {n["props"]["id"]: n["label"] for n in graph["nodes"]}
    by_type = defaultdict(list)  # 양 끝 라벨을 적어야 id 색인으로 찾는다
    for e in graph["edges"]:
        if e["source"] in label_of and e["target"] in label_of:
            key = (e["type"], label_of[e["source"]], label_of[e["target"]])
            by_type[key].append({"source": e["source"], "target": e["target"], "props": e["props"]})
    for (type_, a, b), rows in by_type.items():
        run_batches(session, f"""UNWIND $rows AS r
            MATCH (a:{a} {{id: r.source}}), (b:{b} {{id: r.target}})
            CREATE (a)-[e:{type_}]->(b) SET e = r.props""", rows)

    session.run("CREATE (m:Meta {id: 'graph'}) SET m = $info, m.id = 'graph', m.base_date = date($info.base_date), "
                "m.loaded_at = datetime()", info=info).consume()


def run_batches(session, cypher, rows):
    for i in range(0, len(rows), BATCH):
        session.run(cypher, rows=rows[i:i + BATCH]).consume()


def main():
    parser = argparse.ArgumentParser(description="RDS CSV → Neo4j 전체 적재")
    parser.add_argument("csv_dir", help="graph_load.rds의 표를 받은 CSV 폴더")
    parser.add_argument("--base-date", required=True, help="데이터 기준일 YYYY-MM-DD (Meta.base_date, 검색 기준일)")
    parser.add_argument("--dry-run", action="store_true", help="DB에 쓰지 않고 건수만 확인")
    parser.add_argument("--out", help="만든 그래프를 compare 파일 모양으로 저장")
    parser.add_argument("--uri", help="적재할 Neo4j (예: bolt://127.0.0.1:27687)")
    parser.add_argument("--yes", action="store_true", help="대상 그래프를 지우고 적재")
    args = parser.parse_args()

    date.fromisoformat(args.base_date)
    tables = read_csv_dir(args.csv_dir)
    graph = rules.build(tables)
    info = meta(tables, args.base_date)
    print(summary(graph))
    print(f"Meta {info}")
    for s in graph["skipped"]:
        print(f"! 빠진 참여: {s}")
    if broken := rules.missing_ends(graph):
        print(f"! 양 끝 노드가 없는 선 {len(broken)}개, 예: {broken[:3]}")
    if args.out:
        json.dump(to_file(graph), open(args.out, "w", encoding="utf-8"), ensure_ascii=False)
        print(f"저장: {args.out}")
    if args.dry_run:
        return
    if not args.uri or not args.yes:
        sys.exit("적재하려면 --uri와 --yes를 같이 준다 (대상 그래프의 이 라벨들을 지움)")

    from dotenv import load_dotenv
    from neo4j import GraphDatabase
    from query_normalization.data import ROOT

    load_dotenv(ROOT / ".env")
    driver = GraphDatabase.driver(args.uri, auth=(os.environ.get("NEO4J_USER", "neo4j"), os.environ["NEO4J_PASSWORD"]))
    with driver.session(database=os.environ.get("NEO4J_DATABASE", "neo4j")) as session:
        write(session, graph, info)
        counts = session.run("MATCH (n) RETURN labels(n)[0] AS l, count(*) AS n ORDER BY l").data()
        print("적재 후", counts)
    driver.close()


if __name__ == "__main__":
    main()
