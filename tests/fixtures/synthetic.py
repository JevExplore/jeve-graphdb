"""가상 데이터 만들기 (#196). 공용 RDS, Neo4j, n_data 없이 검색을 확인할 때 쓴다.

    python -m tests.fixtures.synthetic build /tmp/jeve            # rds/(graph_load CSV), n_data/ 를 만든다
    python -m tests.fixtures.synthetic load /tmp/jeve --uri bolt://localhost:7687   # 로컬 Neo4j에 적재

- 이름은 catalog.json, 이력은 고정 seed로 무작위로 만든다. 실제 이력은 쓰지 않는다
- 한 원본(World)에서 두 형식을 만들어서, 그래프 결과(rds/ → Neo4j)와 직접 계산한 결과(tests/reference.py가 읽는 n_data/)를 비교할 수 있다
- load는 적재 대상의 그래프를 지우고 다시 만들기 때문에 이 컴퓨터의 Neo4j에만, 비어 있거나 가상 데이터가 든 그래프에만 된다.
  계정은 NEO4J_USER, NEO4J_PASSWORD
- build도 이 명령이 만들지 않은 rds/, n_data/가 이미 있으면 멈춘다
- 날짜 없는 참여, 종료일 없는 참여, 예정 종료, 고객사 없는 입사 전 이력도 조금씩 넣는다
"""
import argparse
import csv
import json
import os
import random
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from graph_load import load, rules
from graph_load.rds import TABLES, columns, read_csv_dir, stringify

CATALOG = json.loads(Path(__file__).with_name("catalog.json").read_text(encoding="utf-8"))
SEED = 196
FOLDERS, MARK = ("rds", "n_data"), ".synthetic"  # build가 만드는 폴더와, 그 안에 남기는 표시 파일
BASE_DATE = date(2026, 12, 1)  # tests의 AS_OF와 같은 날
PEOPLE, PROJECTS = 200, 180
FIRST_PROJECT = 801  # P0801부터. test_cypher.py의 P0815가 들어가게
SURNAMES = "김이박최정강조윤장임한오서신권황안송류홍"
SYLLABLES = "가나다라민서준하윤도현지우은채원시유건태영수아린재호성빈주연"
THEMES = ("주문 관리", "고객 상담", "설비 관제", "데이터 허브", "정산", "모바일 앱", "인사 관리", "품질 분석", "예약", "보안 관제")
KINDS = ("구축", "고도화", "운영", "클라우드 전환")
# 역할마다 많이 쓰는 기술 분류. 아무 기술이나 섞으면 "자바 개발자" 같은 조건의 결과가 고르게 퍼져 버린다
STACKS = {
    "개발": ("언어", "프레임워크", "화면", "데이터베이스", "미들웨어"),
    "인프라": ("운영체제", "클라우드", "데이터베이스", "미들웨어"),
    "아키텍트": ("언어", "프레임워크", "클라우드", "미들웨어", "데이터 처리"),
}
POPULAR = {"Java": 6, "Python": 5, "Spring": 4, "Spring Boot": 4, "Oracle": 5, "Redis": 3, "Kubernetes": 4, "Linux": 3}
RARE_SKILL, RARE_USERS = "S0096", ("V0002", "V0003", "V0017")  # V0001은 입사 전에만, 이 세 사람은 사내에서 쓴 기술
# 사람마다 꼭 참여하는 사업. test_cypher.py의 함께 일함, 전 단계 조건이 빈 결과가 되지 않게 한다
CORE_TEAMS = {
    "B0003": ("V0001", "V0011", "V0012"), "B0011": ("V0013", "V0014"), "B0012": ("V0001", "V0003", "V0015", "V0016"),
    "B0017": ("V0001", "V0002", "V0017"), "B0036": ("V0010", "V0018", "V0152"), "B0037": ("V0010", "V0018", "V0019"),
    "B0005": ("V0010", "V0018", "V0020"), "B0006": ("V0010", "V0019", "V0020"),  # 통신(D0001). 위 두 사업은 다른 도메인
}


def add_months(day, months):
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return date(year, month + 1, 1)


class World:
    """가상 회사 하나. 속성은 두 출력 형식이 같이 쓰는 원본이다."""

    def __init__(self, seed=SEED):
        self.rng = random.Random(seed)
        self.clients = {c["id"]: c for c in CATALOG["clients"]}
        self.skill_id = {s["name"]: s["id"] for s in CATALOG["skills"]}
        self.role_id = {r["name"]: r["id"] for r in CATALOG["roles"]}
        self.projects = self.make_projects()
        self.people = self.make_people()
        self.lines = []  # 참여 한 줄. pre_hire면 project_id가 없다
        self.make_in_house_lines()
        self.make_pre_hire_lines()

    # ------------------------------------------------ 마스터

    def make_projects(self):
        named = []  # (고객사, 이름, 사업, 시작일)
        for g in CATALOG["programs"]:
            first = date(self.rng.randint(2012, 2019), self.rng.randint(1, 12), 1)
            named += [(g["client_id"], name, g["id"], add_months(first, i * 13)) for i, name in enumerate(g["projects"])]
        named += [(p["client_id"], p["name"], None, p.get("start") and date.fromisoformat(p["start"])) for p in CATALOG["extra_projects"]]
        names = [(c, f"{self.clients[c]['display_name']} {theme} {kind}", None, None)
                 for c in self.clients for theme in THEMES for kind in KINDS]
        named += self.rng.sample(names, PROJECTS - len(named))
        out = []
        for i, (client_id, name, program_id, start) in enumerate(named):
            start = start or min(date(self.rng.randint(2009, 2026), self.rng.randint(1, 12), 1), date(2026, 6, 1))
            end = add_months(start, self.rng.randint(8, 12) if program_id else self.rng.randint(6, 30)) - timedelta(days=1)
            out.append({"id": f"P{FIRST_PROJECT + i:04d}", "name": name, "client_id": client_id,
                        "domain_id": self.clients[client_id]["domain_id"], "program_id": program_id, "start": start, "end": end})
        return out

    # ------------------------------------------------ 사람

    def make_people(self):
        given = dict(CATALOG["people"])
        taken = set(given.values())
        people = {}
        for i in range(1, PEOPLE + 1):
            code = f"V{i:04d}"
            while not (name := given.get(code)):
                made = self.rng.choice(SURNAMES) + "".join(self.rng.sample(SYLLABLES, 2))
                if made not in taken:
                    taken.add(made)
                    given[code] = made
            career = date(self.rng.randint(1996, 2022), self.rng.randint(1, 12), 1)
            hire = add_months(career, self.rng.choice((0, 0, 0, 24, 48, 84)))
            team = self.rng.choices(("개발", "인프라", "아키텍트"), (6, 2, 2))[0]
            people[code] = {"name": name, "career": career, "hire": min(hire, date(2024, 6, 1)), "team": team,
                            "stack": self.pick_stack(team)}
        for codes in CORE_TEAMS.values():  # 사업 첫 단계부터 참여할 수 있게 일찍 입사한 사람으로
            for code in codes:
                people[code].update(career=date(1999, 3, 1), hire=date(2006, 3, 1), team="개발")
        java, python = self.skill_id["Java"], self.skill_id["Python"]
        people["V0001"]["stack"] = list(dict.fromkeys([java, python, *people["V0001"]["stack"]]))
        for code in RARE_USERS:
            people[code]["stack"].append(RARE_SKILL)
        return people

    def pick_stack(self, team):
        pool = [s for s in CATALOG["skills"] if s["category"] in STACKS[team] and s["id"] != RARE_SKILL]
        weights = [POPULAR.get(s["name"], 1) for s in pool]
        return list(dict.fromkeys(s["id"] for s in self.rng.choices(pool, weights, k=self.rng.randint(4, 9))))

    def pick_roles(self, person, day):
        """경력이 쌓이면 개발자 → PL → PM 순으로 많이 맡는다."""
        years = (day - person["career"]).days / 365
        base = {"개발": "개발자", "인프라": "엔지니어", "아키텍트": "AA"}[person["team"]]
        lead = self.rng.random()
        if years > 12 and lead < 0.35:
            roles = ["PM"]
        elif years > 6 and lead < 0.6:
            roles = ["PL"]
        else:
            roles = [self.rng.choice((base, base, base, "DBA" if person["team"] == "인프라" else "QA"))]
        if self.rng.random() < 0.15:
            roles.append(base)
        return sorted({self.role_id[r] for r in roles})

    # ------------------------------------------------ 이력

    def make_in_house_lines(self):
        for project in self.projects:
            able = [c for c, p in self.people.items() if p["hire"] < project["end"] - timedelta(days=90)]
            core = CORE_TEAMS.get(project["program_id"], ())
            team = [*core, *self.rng.sample([c for c in able if c not in core], self.rng.randint(5, 10))]
            for code in team:
                self.add_in_house(code, project, whole=code in core)
                if self.rng.random() < 0.04:  # 같은 프로젝트에 두 번 참여
                    self.add_in_house(code, project)

    def add_in_house(self, code, project, whole=False):
        start, end = max(project["start"], self.people[code]["hire"]), project["end"]
        room = (end - start).days
        if not whole:
            start += timedelta(days=self.rng.randint(0, room // 3))
            end -= timedelta(days=self.rng.randint(0, room // 3))
        months, odd = None, self.rng.random()
        if not whole and odd < 0.05:  # 개월 수만 아는 참여
            start, end, months = None, None, max(1, room // 30)
        elif not whole and odd < 0.25 and project["end"] > BASE_DATE:  # 종료일을 아직 안 적은 진행 중 참여
            end = None
        self.add_line(code, start, end, months, project=project)

    def make_pre_hire_lines(self):
        for code, person in self.people.items():
            room = (person["hire"] - person["career"]).days
            if room < 700:
                continue
            for _ in range(self.rng.randint(1, 2)):
                start = person["career"] + timedelta(days=self.rng.randint(0, room // 2))
                end = min(start + timedelta(days=self.rng.randint(150, 700)), person["hire"] - timedelta(days=1))
                client = self.rng.choice([*self.clients, None])  # 고객사를 모르는 줄은 그래프에 선이 안 생긴다
                self.add_line(code, start, end, None, client_id=client)
        unix_c = [RARE_SKILL, self.skill_id["Pro*C"]]
        self.add_line("V0001", date(2002, 4, 1), date(2005, 6, 30), None, client_id="C0014", techs=unix_c)
        self.add_line("V0020", date(2000, 1, 1), date(2003, 12, 31), None, client_id="C0016", techs=unix_c)
        self.people["V0020"].update(career=date(1999, 3, 1), hire=max(self.people["V0020"]["hire"], date(2004, 3, 1)))

    def add_line(self, code, start, end, months, project=None, client_id=None, techs=None):
        person = self.people[code]
        spans = [(start, end)]
        if start and end and (end - start).days > 360 and self.rng.random() < 0.25:  # 중간에 역할이 바뀐 참여
            middle = start + (end - start) // 2
            spans = [(start, middle), (middle + timedelta(days=1), end)]
        stack = person["stack"]
        segments = [{"start": s, "end": e, "role_ids": self.pick_roles(person, s or person["hire"]),
                     "tech_ids": techs or sorted(self.rng.sample(stack, self.rng.randint(1, min(4, len(stack)))))}
                    for s, e in spans]
        self.lines.append({"id": f"A{len(self.lines) + 1:05d}", "person_id": code, "pre_hire": project is None,
                           "project": project, "client_id": project["client_id"] if project else client_id,
                           "start": start, "end": end, "months": months, "segments": segments})

    def skills(self):
        """(사람, 기술, 쓴 이력 줄 수, 프로필에 적었는지). 쓴 적 없이 적기만 한 기술도 있다."""
        counts = {}
        for line in self.lines:
            for tech in {t for s in line["segments"] for t in s["tech_ids"]}:
                counts[line["person_id"], tech] = counts.get((line["person_id"], tech), 0) + 1
        for code, person in self.people.items():
            for tech in person["stack"]:
                counts.setdefault((code, tech), 0)
        return [(code, tech, n, tech in self.people[code]["stack"]) for (code, tech), n in sorted(counts.items())]


def proficiency(count):
    """숙련도 기준 (팀 결정 2026-11-11). tests/reference.py rank와 같다."""
    return "상" if count >= 7 else "중" if count >= 3 else "하"


def rds_tables(world):
    """graph_load.rds.TABLES와 같은 표, 같은 칸."""
    clients = world.clients
    out = {
        "person": [{"person_id": c, "person_name": p["name"], "start_year": p["career"], "ax_start_year": p["hire"], "revision": 1}
                   for c, p in world.people.items()],
        "project": [{"project_id": p["id"], "name": p["name"], "client_id": p["client_id"], "domain_id": p["domain_id"],
                     "program_id": p["program_id"], "contract_start": p["start"], "contract_end": p["end"], "revision": 1}
                    for p in world.projects],
        "client": [{**{k: c[k] for k in ("name", "display_name", "abbr", "domain_id")}, "client_id": c["id"], "dart_code": None}
                   for c in clients.values()],
        "domain": [{"domain_id": d["id"], "name": d["name"]} for d in CATALOG["domains"]],
        "program": [{"program_id": g["id"], "name": g["name"], "client_id": g["client_id"], "type": "단계형"} for g in CATALOG["programs"]],
        "tech": [{"tech_id": s["id"], "name": s["name"], "category": s["category"]} for s in CATALOG["skills"]],
        "role": [{"role_id": r["id"], "name": r["name"], "role_group": r["group"], "full_name": r["full_name"], "ko_name": r["ko_name"]}
                 for r in CATALOG["roles"]],
        "participation": [], "participation_segment": [], "segment_role": [], "segment_tech": [],
        "person_tech": [{"person_id": code, "tech_id": tech, "proficiency": proficiency(n), "project_count": n, "declared": declared,
                         "publish_revision": 1} for code, tech, n, declared in world.skills()],
    }
    for line in world.lines:
        project, client = line["project"], clients.get(line["client_id"])
        end_type = None if line["end"] is None else "planned" if line["end"] > BASE_DATE else "recorded"
        out["participation"].append({
            "participation_id": line["id"], "person_id": line["person_id"], "pre_hire": line["pre_hire"],
            "project_id": project and project["id"], "program_id": project and project["program_id"], "client_id": line["client_id"],
            "domain_id": client and client["domain_id"], "period_start": line["start"], "period_end": line["end"],
            "duration_months": line["months"], "period_end_type": end_type, "publish_revision": 1})
        for no, segment in enumerate(line["segments"], start=1):
            row_id = f"{line['id']}-{no}"
            out["participation_segment"].append({
                "row_id": row_id, "participation_id": line["id"], "segment_no": no, "performed_project_name": project and project["name"],
                "period_start": segment["start"], "period_end": segment["end"], "duration_months": line["months"],
                "period_end_type": end_type})
            out["segment_role"] += [{"row_id": row_id, "role_id": r} for r in segment["role_ids"]]
            out["segment_tech"] += [{"row_id": row_id, "tech_id": t} for t in segment["tech_ids"]]
    return out


def compact_day(day):
    return day.strftime("%Y%m%d") if day else ""


def n_data(world):
    """n_data 폴더와 같은 파일들 {경로: 내용}. reference.py와 질의 정규화가 읽는 칸만 넣는다."""
    members = {}
    for p in world.projects:
        members.setdefault(p["program_id"], []).append(p["id"])
    files = {
        "n_master/domain.json": CATALOG["domains"],
        "n_master/client.json": [{k: c[k] for k in ("id", "name", "display_name", "abbr", "domain_id")} for c in CATALOG["clients"]],
        "n_master/role.json": CATALOG["roles"],
        "n_master/tech.json": [{k: s[k] for k in ("id", "name", "category")} for s in CATALOG["skills"]],
        "n_master/program.json": [{"id": g["id"], "name": g["name"], "client_id": g["client_id"], "project_ids": members[g["id"]]}
                                  for g in CATALOG["programs"]],
        "n_master/project_master.json": [{"id": p["id"], "name": p["name"], "client_id": p["client_id"], "domain_id": p["domain_id"],
                                          "start_date": compact_day(p["start"]), "end_date": compact_day(p["end"])} for p in world.projects],
        "nor_dict/client.json": aliases("clients"),
        "nor_dict/tech.json": aliases("skills"),
        "nor_dict/role.json": aliases("roles"),
    }
    held = {}
    for code, tech, _, _ in world.skills():
        held.setdefault(code, []).append({"tech_id": tech})
    for code, person in world.people.items():
        files[f"n_raw/{code}.json"] = {"person_id": code, "person_name": person["name"]}
        files[f"n_nor/{code}.json"] = {
            "person_id": code, "person_name": person["name"], "ax_start_year": compact_day(person["hire"]),
            "start_year": compact_day(person["career"]), "held_tech": held.get(code, []),
            "project": [normalized(line, world.clients) for line in world.lines if line["person_id"] == code]}
    return files


def normalized(line, clients):
    client = clients.get(line["client_id"])
    return {"pre_hire": line["pre_hire"], "project_id": line["project"] and line["project"]["id"], "client_id": line["client_id"],
            "domain_id": client and client["domain_id"],
            "role_ids": sorted({r for s in line["segments"] for r in s["role_ids"]}),
            "tech_ids": sorted({t for s in line["segments"] for t in s["tech_ids"]}),
            "period_start": compact_day(line["start"]), "period_end": compact_day(line["end"])}


def aliases(kind):
    return {"entries": [{"id": e["id"], "aliases": e["aliases"]} for e in CATALOG[kind] if e.get("aliases")], "lookup": {}}


def refuse_other_files(folder):
    """이 명령이 만들지 않은 폴더 위에 쓰지 않는다. jev, agent가 기본으로 보는 레포 옆 n_data 자리에 대고 만들면 원본이 지워지기 때문."""
    for name in FOLDERS:
        target = folder / name
        if target.exists() and any(target.iterdir()) and not (target / MARK).exists():
            raise SystemExit(f"가상 데이터가 아닌 파일이 들어 있어 멈춤: {target}. 지워도 되는 폴더가 맞으면 직접 지운 뒤 다시 실행")


def build(folder, seed=SEED):
    world, folder = World(seed), Path(folder)
    refuse_other_files(folder)
    for name in FOLDERS:
        (folder / name).mkdir(parents=True, exist_ok=True)
        (folder / name / MARK).touch()
    for name, rows in rds_tables(world).items():
        with open(folder / "rds" / f"{name}.csv", "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, columns(TABLES[name]))
            writer.writeheader()
            writer.writerows({k: stringify(v) for k, v in row.items()} for row in rows)
    for path, content in n_data(world).items():
        target = folder / "n_data" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(content, ensure_ascii=False, indent=1), encoding="utf-8")
    return folder


def refuse_other_graph(session):
    """가상 데이터가 아닌 그래프가 들어 있으면 멈춘다. 공용 Neo4j에 포트포워딩으로 붙으면 주소가 127.0.0.1이라 주소만으로는 못 막는다."""
    row = session.run("OPTIONAL MATCH (m:Meta) WITH collect(coalesce(m.source, '출처 없음')) AS sources "
                      "RETURN sources, EXISTS { MATCH (n) } AS filled").single()
    if row["filled"] and set(row["sources"]) != {"synthetic"}:
        raise SystemExit(f"가상 데이터가 아닌 그래프가 들어 있어 멈춤 (Meta.source: {', '.join(row['sources'])}). "
                         "로컬 그래프가 맞으면 직접 비운 뒤 다시 실행")


def load_graph(folder, uri):
    """rds/ CSV → Neo4j. 운영 적재(graph_load.load)와 같은 규칙, 같은 쓰기 함수를 쓰고 임베딩만 뺀다 (OpenAI 키가 필요해서)."""
    from neo4j import GraphDatabase

    if urlsplit(uri).hostname not in ("localhost", "127.0.0.1", "::1"):
        raise SystemExit(f"그래프를 지우고 다시 만드는 명령이라 이 컴퓨터의 Neo4j에만 적재한다: {uri}")
    tables = read_csv_dir(Path(folder) / "rds")
    graph = rules.build(tables)
    auth = (os.environ.get("NEO4J_USER", "neo4j"), os.environ["NEO4J_PASSWORD"])
    with GraphDatabase.driver(uri, auth=auth) as driver, driver.session() as session:
        refuse_other_graph(session)
        load.write(session, graph, {**load.meta(tables, BASE_DATE.isoformat()), "source": "synthetic"}, embeddings=None)
    print(load.summary(graph))


def main():
    parser = argparse.ArgumentParser(description="가상 데이터 만들기, 로컬 Neo4j 적재")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("build").add_argument("folder")
    loader = commands.add_parser("load")
    loader.add_argument("folder")
    loader.add_argument("--uri", required=True, help="예: bolt://localhost:7687")
    args = parser.parse_args()
    if args.command == "build":
        print(f"만듦: {build(args.folder)}")
    else:
        load_graph(args.folder, args.uri)


if __name__ == "__main__":
    main()
