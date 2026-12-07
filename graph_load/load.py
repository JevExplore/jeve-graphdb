"""RDS → Neo4j 전체 적재 (#31). 이 그래프의 라벨만 지우고 처음부터 다시 만든다.

    python -m graph_load.load <CSV 폴더> --base-date 2026-12-01 --dry-run [--out built.json]
    python -m graph_load.load <CSV 폴더> --base-date 2026-12-01 --uri bolt://127.0.0.1:27687 --yes
    python -m graph_load.load --live --base-date 2026-12-01 --uri "$NEO4J_URI" --yes   # RDS 직접 읽기 (클러스터 Job)

- 대상은 --uri로만 받는다. .env의 NEO4J_URI(평소 검색용 공용 그래프)로 실수로 적재하지 않게
- 계정은 .env의 NEO4J_USER, NEO4J_PASSWORD
- 지우는 것은 라벨이 LABELS나 Meta 하나뿐인 노드와 그 사이 RELS 선. 팀 실험 그래프(JevLab 등)는 남기고,
  그 그래프와 이어진 선이 있으면 멈춘다
- 양 끝 노드가 없는 선이 있으면 적재하지 않는다 (표를 받는 사이 RDS가 바뀌었을 수 있음)
- 지우기부터 Meta까지 한 트랜잭션이라 중간에 실패해도 원래 그래프가 남는다
- 프로젝트 임베딩(#135, ProjectEmbedding)은 글자가 바뀐 프로젝트만 OpenAI로 새로 만들어 같은 트랜잭션에서 맞춘다 (.env의 OPENAI_API_KEY)
- 공용 그래프에 다시 적재할 때는 팀에 먼저 알린다
- 지금 그래프의 Meta(data_version, master_version, base_date)가 새로 만든 값과 같으면 건너뛴다 (--force로 무시).
  Meta는 표 내용 해시라 RDS가 안 바뀌었으면 매번 돌려도 그래프를 건드리지 않는다
- --outbox(#163, --live 전용): RDS ops.outbox 이벤트를 먼저 잡고, 데이터만 바뀌었으면 이벤트가 가리킨 사람만 고친다
  (사람 노드, 참여·기술 선, 그 사람에게 닿은 WORKED_WITH). 마스터·기준일·임베딩 모델이 바뀌었거나, 이벤트 없이
  데이터가 바뀌었거나, 사람만 고친 뒤 마지막 전체 적재가 --full-every-hours(기본 24시간) 넘었으면 전체 재적재.
  Neo4j에 반영한 뒤 잡은 이벤트를 sent로 바꾼다 (graph_load/outbox.py)
"""
import argparse
import hashlib
import json
import os
import sys
from collections import Counter, defaultdict
from datetime import date

from graph_load import embed, outbox, rules
from graph_load.compare import save, to_file
from graph_load.rds import TABLES, read_csv_dir, read_live

BATCH = 1000
PERSON_FIELDS = ("person_id", "person_name", "start_year", "ax_start_year")  # rules.person이 Person 노드에 쓰는 칸 (revision은 안 씀)
DATA_TABLES = ("person", "participation", "participation_segment", "segment_role", "segment_tech", "person_tech")
MASTER_TABLES = ("project", "client", "domain", "program", "tech", "role")
REQUIRED = ("person", *MASTER_TABLES, "participation")  # 비어 있으면 잘못 연결된 DB이거나 게시가 덜 끝난 것

SCHEMA = [
    *[f"CREATE CONSTRAINT {label.lower()}_id IF NOT EXISTS FOR (n:{label}) REQUIRE n.id IS UNIQUE" for label in rules.LABELS],
    "CREATE INDEX participated_in_pid IF NOT EXISTS FOR ()-[r:PARTICIPATED_IN]-() ON (r.participation_id)",
    "CREATE INDEX pre_hire_pid IF NOT EXISTS FOR ()-[r:PRE_HIRE_SERVED]-() ON (r.participation_id)",
    *embed.SCHEMA,
]


def version(tables, names):
    """표 내용 해시 (행 순서와 무관). 같은 데이터면 같은 값."""
    h = hashlib.sha256()
    for name in names:
        for row in sorted(json.dumps(r, ensure_ascii=False, sort_keys=True) for r in tables[name]):
            h.update(row.encode())
    return h.hexdigest()[:12]


def meta(tables, base_date):
    # person_version: Person 노드에 쓰는 값만의 해시. 이름 정정처럼 이벤트가 없는 변경이 다른 사람의 이벤트로 한 부분 적재에
    # 가려지지 않게 한다 (부분 적재는 data_version을 통째로 기록해서 다음 주기에 "같음"으로 보임)
    people = [{field: r[field] for field in PERSON_FIELDS} for r in tables["person"]]
    return {"data_version": version(tables, DATA_TABLES), "master_version": version(tables, MASTER_TABLES),
            "person_version": version({"person": people}, ("person",)),
            "base_date": base_date, "source": "RDS final.*, master.*, identity.person"}


def summary(graph):
    nodes = Counter(n["label"] for n in graph["nodes"])
    edges = Counter(e["type"] for e in graph["edges"])
    return "노드 " + ", ".join(f"{k} {v}" for k, v in sorted(nodes.items())) + "\n선 " + ", ".join(
        f"{k} {v}" for k, v in sorted(edges.items()))


class Crossing(RuntimeError):
    """이 그래프 노드와 다른 그래프 노드(팀 실험 그래프 등)를 잇는 선이 있어 지우면 같이 사라진다."""


class Broken(ValueError):
    """양 끝 노드가 없는 선이 있다."""


MINE = "size(labels({0})) = 1 AND labels({0})[0] IN $managed"  # 라벨이 이 그래프 것 하나뿐인 노드


def write(session, graph, info, embeddings):
    """제약, 색인을 먼저 만들고, 지우기부터 Meta까지는 한 트랜잭션. 중간에 실패하면 원래 그래프가 그대로 남는다.
    embeddings는 embed.prepare의 {ID: (key, 벡터)}. 기본값이 없어서 빠뜨리면 TypeError다 (빠뜨린 채 적재하면
    오류 없이 새 프로젝트 벡터만 빠져서 검색에서 못 찾는다). 임베딩을 안 건드리려면 None을 직접 준다. (쓴 수, 지운 수) 또는 None."""
    if broken := rules.missing_ends(graph):
        raise Broken(f"양 끝 노드가 없는 선 {len(broken)}개라 적재 안 함, 예: {broken[:3]}")
    for stmt in SCHEMA:
        session.run(stmt).consume()
    return session.execute_write(replace, graph, info, embeddings)


def replace(tx, graph, info, embeddings=None):
    managed = [*rules.LABELS, "Meta"]
    crossing = tx.run(f"MATCH (n)--(o) WHERE {MINE.format('n')} AND NOT ({MINE.format('o')}) RETURN count(*) AS n",
                      managed=managed).single()["n"]
    if crossing:
        raise Crossing(f"다른 그래프와 이어진 선 {crossing}개. 지우면 같이 사라져서 멈춤")
    # 우리 선만 지우고 노드는 DETACH 없이 지운다. 그 사이 다른 선이 생겼으면 노드 삭제가 실패해 전부 롤백된다
    tx.run(f"MATCH (a)-[r]->(b) WHERE {MINE.format('a')} AND {MINE.format('b')} AND type(r) IN $rels DELETE r",
           managed=managed, rels=list(rules.RELS)).consume()
    tx.run(f"MATCH (n) WHERE {MINE.format('n')} DELETE n", managed=managed).consume()

    by_label = defaultdict(list)
    for n in graph["nodes"]:
        by_label[n["label"]].append(n["props"])
    for label in rules.LABELS:
        run_batches(tx, f"UNWIND $rows AS r CREATE (n:{label}) SET n = r", by_label[label])

    create_edges(tx, graph, graph["edges"])

    # 그래프를 지운 뒤(노드 잠금을 잡은 뒤) 그때 색인과 비교한다. 겹친 적재가 먼저 커밋했어도 이 그래프에 맞춘다
    counts = embed.apply(tx, embeddings) if embeddings is not None else None
    tx.run("CREATE (m:Meta {id: 'graph'}) SET m = $info, m.id = 'graph', m.base_date = date($info.base_date), "
           "m.loaded_at = datetime()", info=info).consume()
    return counts


def create_edges(tx, graph, edges):
    """선 만들기. 양 끝 라벨을 적어야 id 색인으로 찾는다 (라벨은 graph의 노드에서)."""
    label_of = {n["props"]["id"]: n["label"] for n in graph["nodes"]}
    by_type = defaultdict(list)
    for e in edges:
        key = (e["type"], label_of[e["source"]], label_of[e["target"]])
        by_type[key].append({"source": e["source"], "target": e["target"], "props": e["props"]})
    for (type_, a, b), rows in by_type.items():
        run_batches(tx, f"""UNWIND $rows AS r
            MATCH (a:{a} {{id: r.source}}), (b:{b} {{id: r.target}})
            CREATE (a)-[e:{type_}]->(b) SET e = r.props""", rows)


PERSON_RELS = ("PARTICIPATED_IN", "PRE_HIRE_SERVED", "HAS_SKILL")  # 사람에서 나가는 선 (WORKED_WITH는 따로)


def person_rows(graph, people):
    """바뀐 사람들의 Person 노드와 선. WORKED_WITH는 한쪽 끝만 바뀐 사람이어도 넣는다 (상대의 선도 다시 셈)."""
    nodes = [n for n in graph["nodes"] if n["label"] == "Person" and n["props"]["id"] in people]
    edges = [e for e in graph["edges"]
             if (e["type"] in PERSON_RELS and e["source"] in people)
             or (e["type"] == "WORKED_WITH" and (e["source"] in people or e["target"] in people))]
    return nodes, edges


class MissingEndpoint(RuntimeError):
    """부분 적재에서 연결할 마스터 노드(Project, Skill 등)가 그래프에 없어 전체 적재로 전환해야 함."""


def patch(tx, graph, people, info):
    """바뀐 사람만 한 트랜잭션에서 고친다 (#163). 마스터 노드는 그대로라 마스터가 같을 때만 부른다.
    그 사람의 선을 지우고 지금 스냅샷으로 다시 만든다. RDS에서 사라진 사람은 노드도 지운다(DETACH 없이, 다른 그래프 선이
    붙어 있으면 실패해 롤백). (고친 사람 수, 만든 선 수)"""
    managed = [*rules.LABELS, "Meta"]
    # 다른 그래프(JevLab 등 실험)의 노드·관계가 붙은 사람은 지우면 그쪽 선도 같이 사라지니 건너뛴다. 한 사람 때문에 다른 사람의 반영이
    # 막히지 않게 그 사람만 빼고 나머지를 고친다 (건너뛴 사람의 이벤트는 sent로 안 바뀌어 연결을 정리한 뒤 다시 반영된다)
    blocked = {row["id"] for row in tx.run(
        "MATCH (p:Person) WHERE p.id IN $ids "
        "OPTIONAL MATCH (p)--(o) "
        f"WITH p, o WHERE NOT ({MINE.format('p')}) "
        f"OR (o IS NOT NULL AND NOT ({MINE.format('o')})) "
        "RETURN DISTINCT p.id AS id",
        ids=sorted(people),
        managed=managed,
    )}
    people = people - blocked
    if not people:
        return 0, 0, blocked
    ids = sorted(people)

    nodes, edges = person_rows(graph, people)
    gone = sorted(people - {n["props"]["id"] for n in nodes})
    # 건너뛴 사람(blocked)의 참여 선은 옛 상태로 남으므로, 그 사람과 닿는 WORKED_WITH도 생성·삭제 양쪽에서 건드리지 않는다
    # (연결을 정리한 뒤 남아 있는 이벤트로 다시 계산된다. 단, RDS에서 사라져 삭제될 사람은 선을 지워야 노드 삭제가 가능하다)
    if blocked:
        edges = [
            e for e in edges
            if e["type"] != "WORKED_WITH" or not (e["source"] in blocked or e["target"] in blocked)
        ]
    # 선을 만들 상대 노드가 이미 그래프에 있는지 본다. 이번에 MERGE할 사람은 빼고, 협업 상대 Person도 본다
    # (확보한 뒤 새로 게시된 사람은 스냅샷에는 있어도 그래프에는 아직 없을 수 있음).
    # 없으면 롤백 후 전체 적재로 전환하고, 실험 그래프 라벨이 같이 붙은 노드면 선을 만들지 않고 멈춘다
    label_of = {n["props"]["id"]: n["label"] for n in graph["nodes"]}
    upserted = {n["props"]["id"] for n in nodes}
    needed_by_label = defaultdict(set)
    for e in edges:
        for endpoint in (e["source"], e["target"]):
            lbl = label_of[endpoint]
            if lbl != "Person" or endpoint not in upserted:
                needed_by_label[lbl].add(endpoint)
    for lbl, end_ids in needed_by_label.items():
        counts = tx.run(f"MATCH (n:{lbl}) WHERE n.id IN $ids RETURN count(n) AS found, "
                        f"count(CASE WHEN {MINE.format('n')} THEN 1 END) AS managed",
                        ids=sorted(end_ids), managed=managed).single()
        if counts["found"] != counts["managed"]:
            raise Crossing(f"새로 만들 선의 {lbl} 끝점에 다른 그래프 노드가 있어 멈춤")
        if counts["managed"] != len(end_ids):
            raise MissingEndpoint(f"{lbl} 노드 {len(end_ids) - counts['managed']}개가 그래프에 없어 전체 적재로 전환")

    tx.run("MATCH (p:Person)-[r]->() WHERE p.id IN $ids AND type(r) IN $rels DELETE r",
           ids=ids, rels=list(PERSON_RELS)).consume()
    tx.run("MATCH (p:Person)-[r:WORKED_WITH]-(o:Person) "
           "WHERE p.id IN $ids AND (p.id IN $gone OR NOT (o.id IN $blocked)) DELETE r",
           ids=ids, gone=gone, blocked=sorted(blocked)).consume()
    run_batches(tx, "UNWIND $rows AS r MERGE (n:Person {id: r.id}) SET n = r", [n["props"] for n in nodes])
    if gone:
        tx.run("MATCH (n:Person) WHERE n.id IN $ids DELETE n", ids=gone).consume()
    create_edges(tx, graph, edges)
    tx.run("MATCH (m:Meta {id: 'graph'}) SET m.data_version = $data, m.person_version = $person, "
           "m.patched_at = datetime()", data=info["data_version"], person=info["person_version"]).consume()
    return len(nodes), len(edges), blocked


def apply_patch(session, graph, people, info):
    changed, edges, blocked = session.execute_write(patch, graph, people, info)
    print(f"바뀐 사람만 반영: 사람 {changed}명, 선 {edges}개")
    if blocked:
        print(f"! 다른 그래프와 이어진 사람 {len(blocked)}명은 건너뜀, 그 이벤트는 sent로 안 바꿈: {sorted(blocked)[:5]}")
    return blocked


def adopt_person_version(session, current, info, force=False):
    """person_version 도입 전에 적재한 그래프(Meta에 없음)가 data·master·기준일·임베딩 모델은 모두 지금 스냅샷과 같으면 이미 최신이다.
    전체 교체 없이 이 해시만 기록한다 (배포 첫 실행이 실험 그래프 연결 등으로 막히거나 이미 반영된 이벤트가 안 정리되는 일을 막음).
    data_version에 person 표가 들어 있어서 data_version이 같으면 Person 노드 값도 같다. 기록했으면 True."""
    if current is None or current.get("person") is not None or needs_load(session, info, force):
        return False
    session.run("MATCH (m:Meta {id: 'graph'}) WHERE m.person_version IS NULL SET m.person_version = $version",
                version=info["person_version"]).consume()
    current["person"] = info["person_version"]
    print("Meta에 person_version을 기록함 (그래프는 이미 최신, 전체 적재 안 함)")
    return True


def people_to_apply(claimed, failed):
    """이번에 고칠 사람 = 잡은 이벤트의 사람 + failed 이벤트의 사람 + 스냅샷 뒤에도 안 잡힌 pending·sending 이벤트의 사람.
    스냅샷을 읽은 뒤에 불러야 한다. 이벤트는 변경과 같은 트랜잭션에서 쌓이니, 스냅샷에 든 변경은 잡았거나(잡은 이벤트),
    못 잡았어도 이 시점에 pending·sending으로 보이거나, 상한에 닿아 failed인 이벤트로 남아 있다."""
    return set(claimed.people) | {person for _, person in failed} | claimed.unclaimed_people()


def loaded_meta(session, full_hours):
    """지금 그래프의 Meta. stale은 전체 적재 뒤 사람만 고친 적이 있고 그 전체 적재가 full_hours보다 오래됐는지. 없으면 None."""
    row = session.run("MATCH (m:Meta {id: 'graph'}) RETURN m.data_version AS data, m.master_version AS master, "
                      "m.person_version AS person, toString(m.base_date) AS base, m.embedding_model AS model, "
                      "m.patched_at IS NOT NULL AS partial, "
                      "coalesce(m.patched_at > m.loaded_at AND m.loaded_at < datetime() - duration({minutes: $minutes}), "
                      "false) AS stale LIMIT 1", minutes=int(full_hours * 60)).single()
    return None if row is None else dict(row)


def plan(meta, info, people=None, force=False):
    """full(전체 재적재) / people(바뀐 사람만) / none(그래프 그대로).
    Person 노드 값(이름 등)이 바뀌었으면 이벤트와 상관없이 전체 적재한다.
    부분 적재(partial) 뒤에는 같은 스냅샷 해시에 다른 사람의 미반영 변경이 들어 있을 수 있으므로,
    확보한 이벤트가 있으면 해시가 같더라도 해당 사람을 갱신한다."""
    if force or meta is None or meta.get("stale"):
        return "full"
    if (meta["master"], meta["base"], meta["model"]) != (info["master_version"], info["base_date"], embed.EMBED_MODEL):
        return "full"
    if meta.get("person") != info["person_version"]:
        return "full"  # 이름 정정 등은 이벤트가 없어서, 다른 사람의 이벤트로 부분 적재하면 가려짐
    same_data = meta["data"] == info["data_version"]
    if people and (meta.get("partial") or not same_data):
        return "people"
    return "none" if same_data else "full"


def loaded_version(session):
    """지금 그래프의 (data_version, master_version, base_date, embedding_model). Meta가 없거나 부분 적재 상태면 None."""
    row = session.run("MATCH (m:Meta {id: 'graph'}) RETURN m.data_version AS data, m.master_version AS master, "
                      "toString(m.base_date) AS base, m.embedding_model AS model, "
                      "m.patched_at IS NOT NULL AS partial LIMIT 1").single()
    if row is None or row.get("partial"):
        return None
    return (row["data"], row["master"], row["base"], row["model"])


def needs_load(session, info, force=False):
    """적재해야 하면 True. data_version, master_version은 표 내용 해시이고 base_date는 해시에 안 들어가서 셋 다 비교한다.
    임베딩 모델도 비교한다. 임베딩 도입 전에 적재한 그래프는 버전이 같아도 벡터가 없어서 한 번은 다시 적재해야 한다.
    Meta가 없거나 부분 적재 상태(patched_at 존재)면 전체 적재한다. force면 늘 True."""
    return force or loaded_version(session) != (info["data_version"], info["master_version"], info["base_date"],
                                                 embed.EMBED_MODEL)


def run_batches(tx, cypher, rows):
    for i in range(0, len(rows), BATCH):
        tx.run(cypher, rows=rows[i:i + BATCH]).consume()


def main():
    parser = argparse.ArgumentParser(description="RDS → Neo4j 전체 적재 (CSV 폴더 또는 RDS 직접 읽기)")
    parser.add_argument("csv_dir", nargs="?", help="graph_load.rds의 표를 받은 CSV 폴더 (--live와 둘 중 하나)")
    parser.add_argument("--live", action="store_true",
                        help="CSV 대신 RDS를 직접 읽음 (PGHOST, PGDATABASE, PGUSER, PGPASSWORD 환경변수, 읽기 전용 스냅샷)")
    parser.add_argument("--outbox", action="store_true",
                        help="--live에서 RDS ops.outbox 이벤트로 바뀐 사람만 반영하고 이벤트를 sent로 바꿈 (#163)")
    parser.add_argument("--full-every-hours", type=float, default=24,
                        help="--outbox로 사람만 고친 뒤 전체 재적재를 다시 하는 간격 (기본 24시간)")
    parser.add_argument("--force", action="store_true", help="Meta 버전이 같아도 다시 적재")
    parser.add_argument("--base-date", required=True, help="데이터 기준일 YYYY-MM-DD (Meta.base_date, 검색 기준일)")
    parser.add_argument("--dry-run", action="store_true", help="DB에 쓰지 않고 건수만 확인")
    parser.add_argument("--out", help="만든 그래프를 compare 파일 모양으로 저장")
    parser.add_argument("--uri", help="적재할 Neo4j (예: bolt://127.0.0.1:27687)")
    parser.add_argument("--yes", action="store_true", help="대상 그래프를 지우고 적재")
    args = parser.parse_args()

    args.base_date = date.fromisoformat(args.base_date).isoformat()  # jev의 JEVE_AS_OF(20261201)도 받는다. Meta와 비교가 어긋나지 않게 YYYY-MM-DD로 통일
    if bool(args.csv_dir) == args.live:
        sys.exit("CSV 폴더나 --live 중 하나만 준다")
    if args.outbox and not args.live:
        sys.exit("--outbox는 --live와 같이 준다")
    if not args.dry_run and (not args.uri or not args.yes):
        sys.exit("적재하려면 --uri와 --yes를 같이 준다 (대상 그래프의 이 라벨들을 지움)")

    # 이벤트를 먼저 잡고 스냅샷을 읽어야 잡은 이벤트의 변경이 스냅샷에 다 들어 있다 (dry-run은 RDS에 안 씀)
    claimed = outbox.claim() if args.outbox and not args.dry_run else None
    if claimed is not None:
        print(f"outbox 이벤트 {claimed.count}개, 사람 {len(claimed.people)}명")
    failed = []
    skipped = set()
    try:
        if claimed is not None and (failed := claimed.failed_events()):
            # 재시도 상한에 닿은 이벤트는 다시 잡히지 않으니 그 사람도 이번에 같이 고친다
            print(f"! 재시도 상한에 닿아 failed인 이벤트 {len(failed)}개 (사람 {len({p for _, p in failed})}명)도 같이 반영")
        skipped = run(args, claimed, failed) or set()
    except BaseException as e:
        if claimed is not None:
            try:
                claimed.finish(False, type(e).__name__)
            except Exception as release_err:
                print(f"! outbox 되돌리기 실패 ({type(release_err).__name__}), lease 만료 후 재시도됨")
            finally:
                claimed.close()
        raise
    if claimed is not None:
        # Neo4j에 반영했거나 이미 반영돼 있음. 실험 그래프와 이어져 건너뛴 사람의 이벤트는 sent로 안 바꾼다
        claimed.finish(True, reconciled_failed_ids=[event for event, _ in failed], skip_people=skipped)
        claimed.close()


def run(args, claimed=None, failed=()):
    """적재하고, 실험 그래프와 이어져 건너뛴 사람(부분 적재)의 집합을 돌려준다."""
    tables = read_live() if args.live else read_csv_dir(args.csv_dir)
    graph = rules.build(tables)
    info = meta(tables, args.base_date)
    print(summary(graph))
    print(f"Meta {info}")
    for s in graph["skipped"]:
        print(f"! 빠진 참여: {s}")
    broken = rules.missing_ends(graph)
    if broken:
        print(f"! 양 끝 노드가 없는 선 {len(broken)}개, 예: {broken[:3]}")
    # 적재할 때와 --live 확인(--dry-run)은 실제 적재가 멈출 입력이면 여기서 같이 실패한다 (첫 확인이 성공했는데 적재가 멈추는 일이 없게).
    # CSV 건수 확인(--dry-run)은 일부 표만 있거나 선이 깨진 시험용도 허용한다. 파일 저장(--out, 실명 포함)보다 먼저 막는다
    if args.live or not args.dry_run:
        # 접속 정보가 빈 DB나 게시가 덜 끝난 DB를 가리키면 모든 조회가 성공해서, 비어 있는 표대로 공용 그래프를 지우게 된다
        if empty := [t for t in REQUIRED if not tables[t]]:
            sys.exit(f"필수 표가 비어 있어 중단합니다: {', '.join(empty)} (PGHOST, PGDATABASE나 CSV 폴더, 확정 데이터 게시 상태 확인)")
        if broken:  # write()도 막지만, 그 전에 임베딩(OpenAI 비용)부터 쓰지 않게 먼저 멈춘다
            raise Broken(f"양 끝 노드가 없는 선 {len(broken)}개라 적재 안 함, 예: {broken[:3]}")
    if args.out:
        save(args.out, to_file(graph))
        print(f"저장: {args.out}")
    if args.dry_run:
        return set()

    from dotenv import load_dotenv
    from neo4j import GraphDatabase
    from query_normalization.data import ROOT

    load_dotenv(ROOT / ".env")
    driver = GraphDatabase.driver(args.uri, auth=(os.environ.get("NEO4J_USER", "neo4j"), os.environ["NEO4J_PASSWORD"]))
    try:
        with driver.session(database=os.environ.get("NEO4J_DATABASE") or None) as session:  # 비면 에이전트처럼 드라이버 기본값
            people = set()
            current = None
            if claimed is None:
                todo = "full" if needs_load(session, info, args.force) else "none"
            else:
                people = people_to_apply(claimed, failed)  # 스냅샷을 읽은 뒤에 불러야 스냅샷에 든 변경을 다 덮는다
                current = loaded_meta(session, args.full_every_hours)
                adopt_person_version(session, current, info, args.force)
                todo = plan(current, info, people, args.force)
            # 임베딩(OpenAI)을 부르기 전에 건너뛴다. 변경이 없으면 주기마다 돌려도 OpenAI 호출도 그래프 변경도 없다
            if todo == "none":
                print("변경 없음 (Meta 버전이 같음), 적재 건너뜀")
                return set()
            if todo == "people":
                try:
                    return apply_patch(session, graph, people, info)
                except MissingEndpoint as e:
                    print(f"! {e}")
            found, made = embed.prepare(session, embed.table_texts(tables))
            try:
                wrote, removed = write(session, graph, {**info, "embedding_model": embed.EMBED_MODEL}, found)
            except Crossing:
                # 주기 전체 교체(stale)가 실험 그래프 연결로 막혀도, 주기 조건만 빼면 부분 적재/건너뜀이 가능하면 무관한 사람 반영을 계속한다
                if current is None or not current.get("stale"):
                    raise
                fallback = plan({**current, "stale": False}, info, people, args.force)
                if fallback == "none":
                    print("! 실험 그래프 연결로 주기 전체 적재를 미룸 (변경 없음)")
                    return set()
                if fallback == "people":
                    print("! 실험 그래프 연결로 주기 전체 적재를 미루고 바뀐 사람만 반영")
                    return apply_patch(session, graph, people, info)
                raise
            print(f"임베딩 씀 {wrote}개, 지움 {removed}개, 새로 임베딩 {made}개")
            counts = session.run("MATCH (n) RETURN labels(n)[0] AS l, count(*) AS n ORDER BY l").data()
            print("적재 후", counts)
            return set()
    finally:
        driver.close()


if __name__ == "__main__":
    main()
