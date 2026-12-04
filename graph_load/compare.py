"""두 그래프 비교 (#31). 새로 적재한 그래프가 기준 그래프와 같은지 본다.

    python -m graph_load.compare dump <out.json>     .env의 NEO4J_URI 그래프를 파일로 뜬다 (읽기 전용)
    python -m graph_load.compare diff <a.json> <b.json>

적재 코드의 --dry-run --out도 같은 모양 파일을 만들어서 DB 없이 비교할 수 있다.
비교에서 빼는 것: Meta 노드(적재할 때마다 바뀜), 코드 목록 안의 순서(예전 적재본은 원천 순서, 새 적재는 코드 순),
Project 임베딩(embedding, embedding_key. 원천 데이터가 아니고 --dry-run 파일에는 없음).
사람 노드는 실명이 있어 다른 칸 이름과 개수만 보여 준다.
"""
import json
import os
import sys
from collections import Counter
from datetime import date

from graph_load.rules import LABELS

# 순서 없이 비교하는 칸. seg_role_ids, seg_tech_ids는 구간마다 "R0003,R0013" 글자라 글자 안 순서만 무시한다
SET_PROPS = {"role_ids", "tech_ids"}
JOINED_PROPS = {"seg_role_ids", "seg_tech_ids"}
DERIVED_PROPS = {"embedding", "embedding_key"}  # 원천 비교에서 빼는 칸 (graph_load/embed.py)


def plain(value):
    """비교, 저장용 값. 날짜는 {"$date": "YYYY-MM-DD"}로 글자와 구분한다 (날짜가 글자로 들어간 그래프를 잡으려고)."""
    if isinstance(value, list):
        return [plain(v) for v in value]
    if isinstance(value, date) or hasattr(value, "iso_format"):
        return {"$date": str(value)}
    return value


def to_file(graph):
    """rules.build() 결과 → 파일 모양 {"nodes": [{label, props}], "edges": [{type, source, target, props}]}."""
    return {"nodes": [{"label": n["label"], "props": {k: plain(v) for k, v in n["props"].items()}} for n in graph["nodes"]],
            "edges": [{**{k: e[k] for k in ("type", "source", "target")}, "props": {k: plain(v) for k, v in e["props"].items()}}
                      for e in graph["edges"]]}


def save(path, graph):
    """사람 이름이 들어 있어 나만 읽을 수 있게(0600) 쓴다."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.chmod(path, 0o600)  # 이미 있던 파일도
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(graph, f, ensure_ascii=False)


def dump():
    """.env 그래프 → 파일 모양. 읽기 전용. 이 그래프 라벨만 (팀 실험 그래프 등은 뺌)."""
    from cypher_conversion.run import run_cypher
    mine = "any(l IN labels({}) WHERE l IN $labels)"
    params = {"labels": list(LABELS)}
    nodes = run_cypher(f"MATCH (n) WHERE {mine.format('n')} "
                       "RETURN [l IN labels(n) WHERE l IN $labels][0] AS label, properties(n) AS props", params)
    edges = run_cypher(f"MATCH (a)-[r]->(b) WHERE {mine.format('a')} AND {mine.format('b')} "
                       "RETURN type(r) AS type, a.id AS source, b.id AS target, properties(r) AS props", params)
    return to_file({"nodes": nodes, "edges": edges})


def norm(key, value):
    if key in SET_PROPS:
        return sorted(value)
    if key in JOINED_PROPS:
        return [",".join(sorted(v.split(","))) if v else v for v in value]
    return value


def zipped(props):
    """WORKED_WITH의 project_ids, starts, ends는 같은 자리끼리 짝이라 짝을 지어 프로젝트 순으로 맞춘다."""
    arrays = [props.get(k) or [] for k in ("project_ids", "starts", "ends")]
    if len({len(a) for a in arrays}) > 1:
        return {**props, "$배열 길이": [len(a) for a in arrays]}  # 짝이 안 맞으면 그대로 두고 다름으로 보이게
    rows = sorted(zip(*arrays), key=lambda r: r[0])
    return {**props, **dict(zip(("project_ids", "starts", "ends"), map(list, zip(*rows))))} if rows else props


def keyed(graph):
    """노드는 (라벨, id), 참여 선은 participation_id, 나머지 선은 (종류, 양 끝)로 묶는다.
    → (노드, 선, 키가 겹친 노드·선 수)."""
    nodes, edges, dups = {}, {}, Counter()
    for n in graph["nodes"]:
        if n["label"] != "Meta":
            key = (n["label"], n["props"]["id"])
            dups[key] += key in nodes
            nodes[key] = {k: v for k, v in n["props"].items() if k not in DERIVED_PROPS}
    for e in graph["edges"]:
        key = (e["type"], e["source"], e["target"], e["props"].get("participation_id"))
        props = zipped(e["props"]) if e["type"] == "WORKED_WITH" else e["props"]
        dups[key] += key in edges
        edges[key] = {k: norm(k, v) for k, v in props.items()}
    return nodes, edges, +dups


def diff(a, b, show=5):
    """두 파일 모양 그래프의 차이 → 안내 줄 목록. 같으면 빈 목록."""
    *sides_a, dups_a = keyed(a)
    *sides_b, dups_b = keyed(b)
    lines = [f"왼쪽 중복 {k} {n}개" for k, n in sorted(dups_a.items())[:show]]
    lines += [f"오른쪽 중복 {k} {n}개" for k, n in sorted(dups_b.items())[:show]]
    for what, left, right in zip(("노드", "선"), sides_a, sides_b):
        count_a, count_b = Counter(k[0] for k in left), Counter(k[0] for k in right)
        for k in sorted(set(count_a) | set(count_b)):
            if count_a[k] != count_b[k]:
                lines.append(f"{what} {k}: {count_a[k]} / {count_b[k]}")
        only_a, only_b = left.keys() - right.keys(), right.keys() - left.keys()
        lines += [f"{what} 왼쪽에만: {k}" for k in sorted(only_a)[:show]]
        lines += [f"{what} 오른쪽에만: {k}" for k in sorted(only_b)[:show]]
        changed = Counter()
        for k in left.keys() & right.keys():
            for prop in left[k].keys() | right[k].keys():
                if left[k].get(prop) != right[k].get(prop):
                    changed[(k[0], prop)] += 1
                    if changed[(k[0], prop)] <= 2 and k[0] != "Person":
                        lines.append(f"{what} {k} {prop}: {left[k].get(prop)!r} / {right[k].get(prop)!r}")
                    elif changed[(k[0], prop)] <= 2:
                        lines.append(f"{what} {k} {prop} 다름")
        lines += [f"{what} {kind_} {prop}: {n}개 다름" for (kind_, prop), n in sorted(changed.items())]
    return lines


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "dump":
        save(sys.argv[2], dump())
        print(f"저장: {sys.argv[2]}")
    elif len(sys.argv) == 4 and sys.argv[1] == "diff":
        a, b = (json.load(open(p, encoding="utf-8")) for p in sys.argv[2:])
        lines = diff(a, b)
        print("\n".join(lines) if lines else "같음 (Meta 제외)")
        sys.exit(1 if lines else 0)
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
