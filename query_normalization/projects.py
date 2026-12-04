"""master에 이름이 그대로 없는 사업·프로젝트 표현을 임베딩 후보와 Jev 세 단계로 정한다 (#76).

보기, 지시문, 기준은 팀원 검증(project_resolve_1201)과 같다. 사업 보기에 고객사와 전체 기간을 더하고 J1 지시문의 사업 보기 설명을 그에 맞췄다. J1 기준만 0.55로 올렸다.
J1 choice(사업 + 단일 후보) → 사업이면 J2 noul(전체인지) → 아니면 J3 noul(소속 프로젝트마다).
master에서 사업을 바로 찾았으면 J1을 건너뛰고 J2부터 한다.
"""
import array
import hashlib
import os
import re
import threading
from operator import mul

from query_normalization import jev
from query_normalization.data import ROOT, cached, master
from query_normalization.decompose import default_client

EMBED_MODEL = "text-embedding-3-large"
DIMENSIONS = 3072  # EMBED_MODEL 기본 길이
CACHE_LOCK = threading.Lock()
THRESHOLD = 0.5  # J2, J3 (예/아니오라 답이 양쪽으로 갈린다)
J1_THRESHOLD = 0.55  # 보기 중 고르는 거라 확률이 나뉜다. 가상 질의 평가에서 0.5보다 엉뚱한 선택만 줄었다
TOP_K = 20
TASK = "Link the project mentioned in a talent search question to the company's project list"
J1_INSTRUCTIONS = (
    "state.project_text is how a person searching for talent referred to a project. Choose the program or the single "
    "project it refers to. Options starting with B are programs: groups of projects that one client contracted for the "
    "same system over several rounds, phases or years, with their client, overall period and projects listed. Options starting with P are single "
    "projects that belong to no program, with their client and period. Choose a program only when state.project_text "
    "names that program or one of its listed projects; if it names a different piece of work on the same system, "
    "choose that single project. Words that pick a round, phase, year or period inside a program do not make it a "
    "different project. Treat abbreviations, code names, spacing and word order as the same. If state.conditions has a "
    f"year or period, prefer the single project whose period overlaps it. Choose '{jev.NONE_LABEL}' if no option fits "
    f"and '{jev.UNSURE_LABEL}' if two or more fit equally."
)
J1_END = {jev.NONE_LABEL: "No program or project is the one referred to",
          jev.UNSURE_LABEL: "Two or more options fit equally"}
J2_INSTRUCTIONS = (
    "Does the question refer to every project in state.program (listed in state.program_projects)? Answer no if "
    "state.conditions or state.project_text narrows it down to some of these projects, for example by round, phase, "
    "year or period. Words that are part of the program's own name do not narrow it down."
)
J3_INSTRUCTIONS = (
    "Is the project \"{}\" one of the projects that state.project_text and state.conditions refer to? Judge rounds "
    "and phases by the project name, and years and periods by whether this project's period overlaps them. When "
    "several rounds, phases or years are given, matching any one of them is enough. Words that are part of the "
    "program's own name are not conditions, and with no conditions every project in the program matches."
)


@cached
def masters():
    """(프로젝트 {ID: 프로젝트}, 사업 {ID: 사업}, 고객사 이름 {ID: 이름}, 사업 소속 프로젝트 ID → 사업 ID)."""
    projects = {p["id"]: p for p in master("project_master")}
    programs = {g["id"]: g for g in master("program")}
    clients = {c["id"]: c["name"] for c in master("client")}
    return projects, programs, clients, {pid: g["id"] for g in programs.values() for pid in g["project_ids"]}


def embed(texts):
    vectors = []
    for start in range(0, len(texts), 256):
        vectors += [item.embedding for item in default_client().embeddings.create(
            model=EMBED_MODEL, input=texts[start:start + 256]).data]
    return vectors


@cached
def vectors():
    """프로젝트 ID → 임베딩("고객사명 프로젝트명"). 처음 한 번 만들어 data/에 둔다. master가 바뀌면 파일 이름이 바뀐다.
    첫 요청 여러 개가 같이 와도 한 번만 만들고, 다 쓴 파일만 제자리에 둔다. 크기가 안 맞는 파일은 다시 만든다."""
    projects, _, clients, _ = masters()
    texts = [f"{clients[p['client_id']]} {p['name']}" for p in projects.values()]
    digest = hashlib.sha256("\n".join(texts).encode()).hexdigest()[:12]
    path = ROOT / "data" / f"project_embeddings_{digest}.f32"
    size = len(texts) * DIMENSIONS * array.array("f").itemsize
    with CACHE_LOCK:
        if not path.exists() or path.stat().st_size != size:
            data = array.array("f", [x for vector in embed(texts) for x in vector]).tobytes()
            if len(data) != size:
                raise RuntimeError(f"프로젝트 임베딩 크기가 맞지 않다: {len(data)} != {size}")
            path.parent.mkdir(exist_ok=True)
            temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
            temporary.write_bytes(data)
            temporary.replace(path)
            for old in set(path.parent.glob("project_embeddings_*.f32")) - {path}:  # 배포의 캐시 공간은 64MiB
                old.unlink()
        flat = array.array("f", path.read_bytes())
    return {pid: flat[i * DIMENSIONS:(i + 1) * DIMENSIONS] for i, pid in enumerate(projects)}


def ranked(text, client=None):
    """프로젝트 ID를 질의("고객사명 표현")와 가까운 순으로. 임베딩 길이가 1이라 내적이 코사인 유사도다."""
    query = embed([f"{client} {text}" if client else text])[0]
    table = vectors()
    return sorted(table, key=lambda pid: -sum(map(mul, query, table[pid])))


def day(text):
    return f"{text[:4]}-{text[4:6]}-{text[6:]}"


def period(project):
    return f"{day(project['start_date'])} ~ {day(project['end_date'])}"


def j1_options(order, client_ids):
    """사업(질의 고객사의 사업 + 상위 TOP_K 안의 소속 프로젝트가 속한 사업) + 사업 밖 프로젝트 상위 TOP_K + 끝 보기."""
    projects, programs, clients, program_of = masters()
    near = {program_of[pid] for pid in order[:TOP_K] if pid in program_of}
    options = {}
    for g in programs.values():
        if g["id"] in near or g["client_id"] in client_ids:
            members = [projects[pid] for pid in g["project_ids"]]
            span = f"{day(min(p['start_date'] for p in members))} ~ {day(max(p['end_date'] for p in members))}"
            options[f"{g['id']} {g['name']}"] = (f"program, client {clients[g['client_id']]}, period {span}, projects: "
                                                 + ", ".join(p["name"] for p in members))
    for p in [projects[pid] for pid in order if pid not in program_of][:TOP_K]:
        options[f"{p['id']} {p['name']}"] = f"single project, client {clients[p['client_id']]}, period {period(p)}"
    return {**options, **J1_END}


def members(state, program):
    """사업 소속 중 질문이 가리키는 프로젝트 ID 목록. 사업 전체면(J3가 소속을 모두 골라도) None."""
    projects = masters()[0]
    lines = {pid: f"{projects[pid]['name']} ({period(projects[pid])})" for pid in program["project_ids"]}
    state = {**state, "program": program["name"], "program_projects": list(lines.values())}
    whole = jev.ask(state, {"whole": {"type": "noul", "instructions": J2_INSTRUCTIONS}}).get("whole", {})
    if whole.get("noul", 0) >= THRESHOLD:
        return None
    answers = jev.ask(state, {pid: {"type": "noul", "instructions": J3_INSTRUCTIONS.format(line)}
                              for pid, line in lines.items()})
    ids = [pid for pid in lines if answers.get(pid, {}).get("noul", 0) >= THRESHOLD]
    return None if len(ids) == len(lines) else ids


def target(block):
    """참여 블록의 (사업·프로젝트 칸, 값 객체). 둘 다 있거나 없으면 (None, None)."""
    fields = [f for f in ("program", "project") if f in block]
    return (fields[0], block[fields[0]]) if len(fields) == 1 else (None, None)


def block_clients(block):
    return [code for v in block.get("client", {}).get("values", []) for code in v["codes"]]


def resolve(question, block):
    """참여 블록의 사업·프로젝트 값을 정한다. master에서 찾은 프로젝트는 그대로 둔다.
    사업 전체면 program, 일부나 단일 프로젝트면 project 칸에 넣고, 못 정하면 not_found로 남긴다.
    사업은 찾았지만 맞는 소속 프로젝트가 없으면 program 칸에 사업 코드를 둔 채 not_found다."""
    field, value = target(block)
    if not field:
        return
    if value["status"] == "confirmed" and (field == "project" or len(value["codes"]) > 1):
        return
    _, programs, clients, _ = masters()
    client_ids = block_clients(block)
    client = clients[client_ids[0]] if len(client_ids) == 1 else None
    state = {"task": TASK, "question": question, "project_text": value["text"]}
    if client:
        state["client"] = client
    if "conditions" in value:
        state["conditions"] = value["conditions"]
    if value["status"] == "confirmed":
        code = value["codes"][0]
    else:
        options = j1_options(ranked(value["text"], client), client_ids)
        answer = jev.ask(state, {"target": {"type": "choice", "instructions": J1_INSTRUCTIONS, "criteria": options}})
        code = jev.chosen(answer.get("target", {}), options, J1_THRESHOLD)
    if not code:
        return
    del block[field]
    text = {k: value[k] for k in ("text", "conditions") if k in value}
    if code.startswith("P"):
        block["project"] = {**text, "codes": [code], "status": "confirmed", "method": "jev"}
    elif (ids := members(state, programs[code])) is None:
        block["program"] = {**text, "codes": [code], "status": "confirmed", "method": value.get("method", "jev")}
    elif ids:
        block["project"] = {**text, "codes": ids, "status": "confirmed", "method": "jev"}
    else:  # 사업은 찾았지만 맞는 소속 프로젝트가 없다. 안내에 사업 이름을 쓰려고 코드를 남긴다
        block["program"] = {**text, "codes": [code], "status": "not_found"}


def fit_client(block):
    """사업·프로젝트가 정해졌는데 고객사 조건과 하나도 안 맞으면 고객사 조건을 빼고 안내 문장을 돌려준다.
    한 참여가 두 조건을 같이 맞을 수 없어 0명이 되기 때문이다. 더 구체적인 사업·프로젝트 쪽을 따른다.
    고객사 표현이 프로젝트 이름에 들어 있으면 계열사를 그룹 이름으로 부른 것("하이닉스 미국 법인 MES")으로 보고 짧게 알린다."""
    field = next((f for f in ("project", "program") if block.get(f, {}).get("status") == "confirmed"), None)
    values = block.get("client", {}).get("values", [])
    if not field or not values or any(v["status"] != "confirmed" for v in values):
        return None
    projects, programs, clients, _ = masters()
    found = [(projects if field == "project" else programs)[code] for code in block[field]["codes"]]
    owners = dict.fromkeys(item["client_id"] for item in found)
    if any(code in owners for v in values for code in v["codes"]):
        return None
    del block["client"]
    text, said = block[field]["text"], ", ".join(f"'{v['text']}'" for v in values)
    change = f"{said} → " + ", ".join(f"'{clients[c]}'" for c in owners)
    names = [compact(item["name"]) for item in found]
    if all(any(compact(v["text"]) in name for name in names) for v in values):
        return f"'{text}'의 고객사로 찾았어요: {change}"
    missing = "사업이" if field == "program" else "프로젝트가"
    return f"{said}에서는 '{text}'에 맞는 {missing} 없어서, '{text}'의 고객사로 찾았어요: {change}"


def compact(text):
    return re.sub(r"\s+", "", text).lower()
