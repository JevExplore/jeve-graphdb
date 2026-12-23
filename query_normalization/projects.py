"""master에 이름이 그대로 없는 사업·프로젝트 표현을 임베딩 후보와 Jev 세 단계로 정한다 (#76).

보기, 지시문, 기준은 팀원 검증(project_resolve_1201)과 같다. 사업 보기에 고객사와 전체 기간을 더하고 J1 지시문의 사업 보기 설명을 그에 맞췄다. J1 기준만 0.55로 올렸다.
J1 choice(사업 + 단일 후보) → 사업이면 J2 noul(전체인지) → 아니면 J3 noul(소속 프로젝트마다).
master에서 사업을 바로 찾았으면 J1을 건너뛰고 J2부터 한다.
"""
import logging
import re

from neo4j.exceptions import ClientError

from query_normalization import jev, recorded
from query_normalization.data import cached, master
from query_normalization.decompose import default_client

EMBED_MODEL = "text-embedding-3-large"
DIMENSIONS = 3072  # EMBED_MODEL 기본 길이
INDEX = "project_vector"  # ProjectEmbedding.embedding 벡터 색인. 적재 때 만든다 (graph_load/embed.py, #135)
THRESHOLD = 0.5  # J2, J3 (예/아니오라 답이 양쪽으로 갈린다)
J1_THRESHOLD = 0.55  # 보기 중 고르는 거라 확률이 나뉜다. 가상 질의 평가에서 0.5보다 엉뚱한 선택만 줄었다
TOP_K = 20
SPARE = TOP_K  # 색인에서 사업 소속 수 + 사업 밖 TOP_K개보다 더 받는 여유 (n_master에 없는 ID가 빠질 자리). 모자라면 두 배씩 더 받는다
log = logging.getLogger(__name__)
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


def ranked(text, client=None, whole_only=False):
    """프로젝트·사업 ID를 질의("고객사명 표현")와 가까운 순으로. 질의만 임베딩하고 후보는 Neo4j 벡터 색인에서 읽는다.
    masters()에 없는 ID는 뺀다 (보기를 masters()로 만들어서 안 빼면 KeyError. 고객사 없는 프로젝트, 로컬 n_master에 없는 프로젝트).
    받는 수는 사업 전체 + 사업 소속 전체 + 사업 밖 TOP_K개 + 여유. 사업과 소속이 전부 위에 와도 사업 밖 단일 보기 TOP_K개가 남는다.
    목록에 없는 ID가 많이 섞여 단일 보기가 모자라면 색인이 바닥날 때까지 두 배씩 더 받는다.
    색인은 근사(양자화)라 순서가 조금 흔들려서, 받은 후보는 정확한 코사인으로 다시 줄 세운다 (예전 파일 캐시와 같은 순서).
    색인을 못 읽거나(없음 등), 비었거나, 받은 후보가 모두 마스터에 없으면 오류로 올린다 (시간 초과도 같다). 에이전트가 502 UPSTREAM_FAILED로 알린다.
    못 찾음으로 두면 질문 전체가 "찾지 못해 검색할 수 없어요"로 끝나서 이름이 틀린 것과 구분이 안 된다 (다른 조건이 다 확정돼도 같다).
    whole_only(사업 전 단계)는 보기가 사업뿐이라, 단일 보기 대신 후보 사업(소속 프로젝트는 그 사업)이 TOP_K개(사업이 더 적으면 전부) 모일 때까지 받는다."""
    from cypher_conversion.run import run_cypher  # 맨 위에서 부르면 순환 import
    projects, programs, _, program_of = masters()
    query = embed([f"{client} {text}" if client else text])[0]
    k = len(programs) + len(program_of) + TOP_K + SPARE
    while True:
        try:
            rows = run_cypher(f"CALL db.index.vector.queryNodes('{INDEX}', $k, $vector) YIELD node "
                              "RETURN node.id AS id ORDER BY vector.similarity.cosine(node.embedding, $vector) DESC, id",
                              {"k": k, "vector": query})
        except ClientError as error:
            if (error.code or "").startswith("Neo.ClientError.Transaction.TransactionTimedOut"):
                raise  # 잠깐 느린 것. 못 찾음으로 안내하면 이름이 틀린 줄 아니까 다른 조회처럼 오류로 올린다
            log.error("프로젝트 벡터 색인을 읽지 못함 (%s): graph_load.embed로 채웠는지 확인", error.code)
            raise
        order = [r["id"] for r in rows if r["id"] in projects or r["id"] in programs]
        if whole_only:
            enough = len({pid if pid in programs else program_of.get(pid) for pid in order} & programs.keys()) >= min(TOP_K, len(programs))
        else:
            enough = sum(pid in projects and pid not in program_of for pid in order) >= TOP_K
        if len(rows) < k or enough:
            if not order:  # 색인이 비었거나 받은 후보가 모두 마스터에 없다. 고객사 사업만 남은 보기로 고르지 않게 색인을 못 읽을 때와 같이 오류로 올린다
                log.error("프로젝트 벡터 색인이 비어 있거나 마스터와 맞는 후보가 없음: graph_load.embed로 채웠는지 확인")
                raise RuntimeError("프로젝트 벡터 색인이 비어 있거나 마스터와 맞는 후보가 없다")
            return order
        k *= 2


def day(text):
    return f"{text[:4]}-{text[4:6]}-{text[6:]}"


def period(project):
    return f"{day(project['start_date'])} ~ {day(project['end_date'])}"


def j1_options(order, client_ids, whole_only=False):
    """사업(질의 고객사의 사업 + 프로젝트 상위 TOP_K 안의 소속 프로젝트가 속한 사업 + 사업·프로젝트 상위 TOP_K 안의 사업)
    + 사업 밖 프로젝트 상위 TOP_K + 끝 보기. 사업 이름으로 위에 온 사업은 소속 프로젝트가 위에 없어도 보기에 넣는다.
    whole_only(사업 전 단계)는 사업만 준다. 사업 밖 프로젝트가 위를 차지해도 사업이 밀리지 않게
    후보를 사업(소속 프로젝트는 그 사업)으로 바꿔 중복을 뺀 상위 TOP_K개 + 질의 고객사의 사업이다."""
    projects, programs, clients, program_of = masters()
    project_order = [pid for pid in order if pid in projects]
    if whole_only:
        ranked_programs = (code if code in programs else program_of.get(code) for code in order)
        near = set(list(dict.fromkeys(gid for gid in ranked_programs if gid in programs))[:TOP_K])
    else:
        near = ({program_of[pid] for pid in project_order[:TOP_K] if pid in program_of}
                | {gid for gid in order[:TOP_K] if gid in programs})
    options = {}
    for g in programs.values():
        if g["id"] in near or g["client_id"] in client_ids:
            members = [projects[pid] for pid in g["project_ids"]]
            span = f"{day(min(p['start_date'] for p in members))} ~ {day(max(p['end_date'] for p in members))}"
            options[f"{g['id']} {g['name']}"] = (f"program, client {clients[g['client_id']]}, period {span}, projects: "
                                                 + ", ".join(p["name"] for p in members))
    for p in [] if whole_only else [projects[pid] for pid in project_order if pid not in program_of][:TOP_K]:
        options[f"{p['id']} {p['name']}"] = f"single project, client {clients[p['client_id']]}, period {period(p)}"
    return {**options, **J1_END}


def members(state, program):
    """사업 소속 중 질문이 가리키는 프로젝트 ID 목록. 사업 전체면(J3가 소속을 모두 골라도) None."""
    projects = masters()[0]
    if recorded.enabled():
        return recorded.members(state.get("conditions"), {pid: projects[pid]["name"] for pid in program["project_ids"]})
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


def pick(state, options):
    """J1: 보기 중 Jev가 고른 코드(못 고르면 None)와 '해당 없음'을 기준(J1_THRESHOLD) 이상으로 골랐는지.
    판단 불가, 기준 미달(해당 없음 포함)은 해당 없음이 아니다 (고객사 없이 다시 뽑지 않는다)."""
    answer = jev.ask(state, {"target": {"type": "choice", "instructions": J1_INSTRUCTIONS, "criteria": options}})
    answer = answer.get("target", {})
    none = (answer.get("choice") == jev.NONE_LABEL
            and ((answer.get("probabilities") or {}).get(jev.NONE_LABEL) or 0) >= J1_THRESHOLD)
    return jev.chosen(answer, options, J1_THRESHOLD), none


def fixed(block):
    """Jev 없이 정해진 값인지. master에서 찾은 프로젝트, 후보를 모두 넣은 값, 사업 전 단계의 사업."""
    field, value = target(block)
    return not field or (value["status"] == "confirmed"
                         and (field == "project" or len(value["codes"]) > 1 or block.get("type") == "program_all_stages"))


def resolve(question, block):
    """참여 블록의 사업·프로젝트 값을 정한다. master에서 찾은 프로젝트는 그대로 둔다.
    사업 전체면 program, 일부나 단일 프로젝트면 project 칸에 넣고, 못 정하면 not_found로 남긴다.
    사업은 찾았지만 맞는 소속 프로젝트가 없으면 program 칸에 사업 코드를 둔 채 not_found다."""
    field, value = target(block)
    if fixed(block):
        return
    whole_only = block.get("type") == "program_all_stages"  # 사업 전 단계 참여: 조건이 사업 코드를 받아서 사업만 고르고 소속 프로젝트는 좁히지 않는다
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
        # 색인을 못 읽으면 오류로 올라간다 (못 찾음으로 두지 않는다)
        options = j1_options(ranked(value["text"], client, whole_only), client_ids, whole_only)
        code, none = pick(state, options)
        if none and client:
            # 질의에는 해석된 고객사(모회사 등)의 이름을, 적재 텍스트에는 프로젝트의 실제 고객사 이름을 붙여서 둘이 다르면
            # 정답이 보기 밖으로 밀릴 수 있다. 첫 시도가 해당 없음일 때만 한 번 고객사 없이 다시 뽑는다 (첫 시도가 맞는 질문은 그대로).
            # 판단 불가, 기준 미달은 고객사 사업 중에 후보가 있었다는 뜻이라 다시 뽑으면 다른 고객사 프로젝트로 확정될 수 있다
            plain = j1_options(ranked(value["text"], None, whole_only), client_ids, whole_only)
            if plain != options:  # 보기가 같으면(후보 순서만 다른 경우 포함) 같은 질문을 다시 하지 않는다
                retry = {k: v for k, v in state.items() if k != "client"}
                code, _ = pick(retry, plain)
                if code:
                    state = retry  # 고객사 없이 고른 사업이면 J2, J3도 같은 문맥으로 묻는다. 고객사 조건은 블록에 남아 fit_client가 본다
    if not code:
        return
    if whole_only and code not in programs:
        return  # 전 단계 조건은 사업 코드가 필요하다. 프로젝트를 골랐으면 못 찾음으로 둔다
    del block[field]
    text = {k: value[k] for k in ("text", "conditions") if k in value}
    if whole_only:
        block["program"] = {**text, "codes": [code], "status": "confirmed", "method": "jev"}
    elif code.startswith("P"):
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
