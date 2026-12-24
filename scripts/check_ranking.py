"""추천순 점검 (#215). 데이터를 새로 받을 때마다 돌려서, 지금 식이 그 데이터에서도 쓸 만한지 본다. 키는 필요 없다.

    python -m scripts.check_ranking                  # .env의 Neo4j에 든 그래프
    python -m scripts.check_ranking --csv <CSV 폴더>  # graph_load.rds의 표를 받은 폴더. Neo4j 없이

1. 칸이 얼마나 채워져 있는지. 날짜나 역할이 많이 비어 있으면 남은 근거만으로 순서를 정한다
2. 과거 이력 시험: 어느 날까지의 이력만 보고 순서를 매긴 뒤, 1등이 바로 다음 이력들에서 그 일을 다시 했는지
3. 쏠림: 조건을 바꿔도 상위 5명 자리를 같은 사람들이 차지하는지

적중은 그 일을 다시 했는지일 뿐이라 실제로 적임자였는지는 알 수 없다. 방식끼리 비교하는 데만 쓴다. 이름은 출력하지 않는다.
"""
import argparse
import random
from collections import Counter, defaultdict
from itertools import combinations
from statistics import mean

from agent import history
from agent.ranking import Condition, Ranking, Settings, Table, settings
from graph_load import rules
from graph_load.rds import read_csv_dir

CUTS = (0.5, 0.6, 0.7, 0.8, 0.9)  # 시작일 순으로 이만큼을 과거로 보고, 그다음 10%를 정답으로 본다. 날짜가 아니라 비율이라 기간이 짧은 데이터도 같다
ENOUGH = 6  # 이보다 적은 사람이 맞는 조건은 순서를 볼 게 없다
TESTS = 400  # 자르는 날마다 조건 하나, 둘을 이만큼씩만 뽑아 본다
TOP = 5
WAYS = ("코드순", "이력 건수순", "최근순", "추천순")


def from_tables(tables):
    """graph_load의 표 → History. 그래프에 적재한 뒤 읽은 것과 같다."""
    graph = rules.build(tables)
    links, lines = defaultdict(list), defaultdict(list)
    for e in graph["edges"]:
        if e["type"] in ("FOR_CLIENT", "IN_DOMAIN", "IN_PROGRAM"):
            links[e["source"], e["type"]].append(e["target"])
        elif e["type"] in ("PARTICIPATED_IN", "PRE_HIRE_SERVED"):
            p = e["props"]
            lines[e["type"]].append({
                "person": e["source"], "id": p["participation_id"], "start": p.get("start"), "end": p.get("end"),
                "months": p.get("duration_months"), "role": p["role_ids"], "tech": p["tech_ids"],
                **({"project": e["target"]} if e["type"] == "PARTICIPATED_IN" else {"client": e["target"], "domain": p.get("domain_id")})})
    nodes = defaultdict(list)
    for n in graph["nodes"]:
        nodes[n["label"]].append(n["props"])
    people = [{"id": p["id"], "name": p.get("name"), "hire": p.get("ax_start_year"), "career": p.get("start_year")} for p in nodes["Person"]]
    projects = [{"id": p["id"], "start": p.get("start"), "end": p.get("end"), "client": links[p["id"], "FOR_CLIENT"],
                 "domain": links[p["id"], "IN_DOMAIN"], "program": links[p["id"], "IN_PROGRAM"]} for p in nodes["Project"]]
    return history.history(people, projects, lines["PARTICIPATED_IN"], lines["PRE_HIRE_SERVED"])


def filled(table):
    """{칸: 채워진 비율}."""
    lines = table.lines
    kinds = sorted({kind for line in lines for kind, _ in line.values if kind != history.PRE_HIRE[0]})
    return {"날짜": mean(x.start is not None for x in lines), "날짜나 개월 수": mean(x.start is not None or x.months is not None for x in lines),
            **{kind: mean(any(k == kind for k, _ in x.values) for x in lines) for kind in kinds}}


def rankings(conditions, people, until):
    """{방식: {사람: 점수}}. 점수가 같은 사람은 자리를 나눠 갖는다."""
    config = settings()
    ours, count = Ranking(conditions, until, config._replace(by="experience")), Ranking(conditions, until, Settings(by="count"))
    scores = {p: ours.score(p) for p in people}
    return {"코드순": {p: -i for i, p in enumerate(sorted(people))}, "이력 건수순": {p: count.score(p).value for p in people},
            "최근순": {p: s.last for p, s in scores.items()}, "추천순": {p: round(s.value, 9) for p, s in scores.items()}}


def share(points, right):
    """1등이 맞은 비율. 1등이 여럿이면 그중 맞은 비율."""
    best = max(points.values())
    first = [p for p, v in points.items() if v == best]
    return sum(p in right for p in first) / len(first)


def backtest(table, seed=0):
    """{조건 수: {방식: [1등이 맞은 비율, ...]}}. "아무나"는 후보 중 맞은 사람의 비율."""
    lines = sorted((x for x in table.lines if x.start is not None), key=lambda x: x.start)
    rng, out = random.Random(seed), {1: defaultdict(list), 2: defaultdict(list)}
    for cut in CUTS:
        at, stop = int(len(lines) * cut), int(len(lines) * (cut + 0.1))
        if at >= len(lines) or (until := lines[at].start) <= lines[0].start:
            continue
        past = Table([x for x in lines[:at] if x.start < until])
        after = defaultdict(set)  # 값 → 그 뒤에 그 값이 있는 (사람, 줄)
        for i, line in enumerate(lines[at:stop]):
            for value in line.values:
                after[value].add((line.person, i))
        asked = [v for v, ids in past.by.items() if v[0] != history.PRE_HIRE[0] and v in after and len({past.lines[i].person for i in ids}) >= ENOUGH]
        asked.sort()
        pairs = [(a, b) for a, b in combinations(asked, 2) if a[0] != b[0] and after[a] & after[b]]
        for n, found in ((1, [(v,) for v in asked]), (2, pairs)):
            for values in rng.sample(found, min(TESTS, len(found))):
                conditions = [Condition("", past.people(past.by[v], until)) for v in values]
                people = set.intersection(*(set(c.people) for c in conditions))
                right = {p for p, _ in set.intersection(*(after[v] for v in values))} & people
                if len(people) < ENOUGH or not right or right == people:
                    continue
                out[n]["아무나"].append(len(right) / len(people))
                for way, points in rankings(conditions, people, until).items():
                    out[n][way].append(share(points, right))
    return out


def crowding(table, until, seed=0):
    """{방식: 상위 5명 자리 중 가장 자주 나온 사람 10%가 차지한 비율}. 값마다 한 번씩 물어본 것으로 센다."""
    seats, everyone = defaultdict(Counter), len(table.of)
    for value, ids in sorted(table.by.items()):
        condition = Condition("", table.people(ids, until))
        if value[0] == history.PRE_HIRE[0] or len(condition.people) <= 2 * TOP:
            continue
        for way, points in rankings([condition], set(condition.people), until).items():
            seats[way].update(sorted(points, key=lambda p: (-points[p], p))[:TOP])
    return {way: sum(n for _, n in c.most_common(max(1, everyone // 10))) / c.total() for way, c in seats.items()}


def percent(value):
    return f"{100 * value:5.1f}%"


def report(known):
    """(출력할 줄들, 추천순이 건수순보다 못한 조건 수)."""
    table = known.table
    until = max(b for _, b in table.active.values())
    out = [f"사람 {len(table.of)}명, 이력 {len(table.lines)}건", "", "칸이 채워진 비율"]
    out += [f"  {name}: {percent(rate)}" for name, rate in filled(table).items()]
    worse, tests = [], backtest(table)
    out += ["", "과거 이력 시험 (1등이 다음에 그 일을 다시 한 비율)", "  조건  시험    " + "  ".join(["아무나", *WAYS])]
    for n, got in tests.items():
        if not got:
            out.append(f"  {n}개   시험할 조건이 없음")
            continue
        out.append(f"  {n}개   {len(got['아무나']):>4}   " + "  ".join(percent(mean(got[way])) for way in ("아무나", *WAYS)))
        if mean(got["추천순"]) < mean(got["이력 건수순"]):
            worse.append(n)
    out += ["", "쏠림 (상위 5명 자리 중 가장 자주 나온 사람 10%가 차지한 비율. 고르면 10%에 가깝다)"]
    out += [f"  {way}: {percent(rate)}" for way, rate in crowding(table, until).items()]
    if worse:
        out += ["", f"조건 {', '.join(map(str, worse))}개에서 추천순이 이력 건수순보다 못함. 차이가 크면 RANK_BY=count로 바꾸는 것을 검토"]
    return out, worse


def main():
    parser = argparse.ArgumentParser(description="추천순 점검")
    parser.add_argument("--csv", help="graph_load.rds의 표를 받은 CSV 폴더. 없으면 .env의 Neo4j에서 읽는다")
    args = parser.parse_args()
    print("\n".join(report(from_tables(read_csv_dir(args.csv)) if args.csv else history.read())[0]))


if __name__ == "__main__":
    main()
