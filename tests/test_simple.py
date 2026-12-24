"""규칙 분해 (#219). 놓치는 것은 괜찮고 틀리는 것은 안 된다."""
import json

import pytest

from query_normalization import matching, pipeline, recorded, simple

TODAY = "2026-12-01"
CASES = {c["id"]: c for name in recorded.CASE_FILES
         for c in json.loads((recorded.ROOT / "tests" / name).read_text(encoding="utf-8"))["cases"]}


def part(**conditions):
    return {"type": "participation", "negate": False, **conditions}


def any_of(text):
    return {"match": "any", "texts": [text]}


def tech(text="Kafka"):
    return {"match": "all", "texts": [text]}


PM, SKT, KAFKA = part(role=any_of("PM")), part(client=any_of("SKT")), part(tech=tech())
FINANCE, SOFA = part(domain=any_of("금융")), part(project={"text": "SOFA"})
SKILL = {"type": "has_skill", "negate": False, "tech": tech()}


def blocks(question):
    got = simple.decompose(question)
    return got and got["blocks"]


@pytest.mark.usefixtures("fixed_names")
@pytest.mark.parametrize("question, expected", [
    ("PM 해 본 사람", [PM]),
    ("PM 경험이 있는 사람 찾아 줘", [PM]),
    ("pm 해본 사람들 좀 보여줘", [part(role=any_of("pm"))]),
    ("Kafka를 써 본 사람 있어?", [KAFKA]),
    ("Kafka 써 본 적 있는 직원", [KAFKA]),
    ("Kafka  쓴   사람", [KAFKA]),
    ("SKT 프로젝트 한 사람 누구야?", [SKT]),
    ("SKT 프로젝트에 참여했던 사람들", [SKT]),
    ("SKT 프로젝트 참여자", [SKT]),
    ("SKT 해본 사람", [SKT]),
    ("금융 프로젝트 해 본 사람", [FINANCE]),
    ("SOFA 사업에 참여한 사람", [SOFA]),
    ("SOFA 프로젝트 한 사람", [SOFA]),
    ("SKT 프로젝트에서 PM으로 했던 사람", [part(client=any_of("SKT"), role=any_of("PM"))]),
    ("금융 도메인에서 Kafka 쓴 사람", [part(domain=any_of("금융"), tech=tech())]),
    ("최근 3년 안에 Kafka를 쓴 사람", [part(tech=tech(), period={"kind": "recent_years", "value": 3})]),
    ("SKT 프로젝트에서 PM 한 사람", [part(client=any_of("SKT"), role=any_of("PM"))]),
    ("PM을 한 사람", [PM]),
    ("자바 해 본 사람", [part(tech=tech("자바"))]),
    ("최근 5년간 SKT 프로젝트에서 PM 한 사람", [part(client=any_of("SKT"), role=any_of("PM"), period={"kind": "recent_years", "value": 5})]),
    ("Kafka 최소 5년 이상 쓴 사람", [part(tech=tech(), min_years=5)]),
    ("SKT 프로젝트 2년 넘게 한 사람", [part(client=any_of("SKT"), min_years=2)]),
    ("Kafka 할 줄 아는 사람", [SKILL]),
    ("Kafka 잘하는 사람", [{**SKILL, "min_proficiency": "중"}]),
    ("이서연님이랑 같이 일한 사람", [{"type": "worked_with", "negate": False, "person": "이서연"}]),
    ("박가영과 함께 일했던 사람들", [{"type": "worked_with", "negate": False, "person": "박가영"}]),
    ("이서연님 프로필 보여줘", [{"type": "person", "negate": False, "person": "이서연"}]),
    ("총 경력 10년 이상인 사람", [{"type": "hire_period", "negate": False, "basis": "career", "min_years": 10}]),
    ("2020년 이후에 입사한 직원", [{"type": "hire_period", "negate": False, "basis": "hire", "period": {"kind": "range", "from": "2020-01-01"}}]),
    ("PM 해 봤고 Kafka 써 본 사람", [PM, KAFKA]),
    ("PM 해 본 사람 중에 Kafka 써 본 사람", [PM, KAFKA]),
    ("SKT 프로젝트도 하고 금융 프로젝트도 한 사람", [SKT, FINANCE]),
    ("SKT 프로젝트에서 PM 해 본 사람 중에 Kafka 잘하는 사람", [part(client=any_of("SKT"), role=any_of("PM")), {**SKILL, "min_proficiency": "중"}]),
])
def test_simple_questions(question, expected):
    assert blocks(question) == expected


@pytest.mark.usefixtures("fixed_names")
def test_count():
    for question in ("PM 해 본 사람 몇 명이야?", "PM 해 본 사람은 몇 명", "PM 해 본 사람들 몇명인가요"):
        assert simple.decompose(question) == {"mode": "new", "blocks": [PM], "names": [], "answer_shape": {"type": "count"}, "fallback": None}


@pytest.mark.usefixtures("fixed_names")
@pytest.mark.parametrize("question", [
    # 뜻이 달라지는 말
    "PM 안 해 본 사람", "PM 해 본 적 없는 사람", "PM만 해 본 사람", "PM 말고 Kafka 써 본 사람", "PM 제외하고 Kafka 써 본 사람", "PM 하고 싶은 사람",
    "Kafka 조금 써 본 사람", "Kafka 못 하는 사람", "Kafka 제일 잘하는 사람", "Kafka 가장 오래 쓴 사람", "Kafka 써 본 사람 3명", "PM 해 본 사람 역할별로 몇 명",
    "Kafka 5년 이하 쓴 사람", "Kafka 5번 이상 쓴 사람", "경력 10년 이하인 사람", "2020년 이전에 입사한 사람", "PM 해 본 사람 평균 경력",
    "지금 SKT 프로젝트 하고 있는 사람", "작년에 PM 한 사람", "입사 전에 PM 해 본 사람", "SKT 프로젝트 할 사람", "SOFA 사업을 처음부터 끝까지 한 사람",
    # 어떻게 묶이는지 모르는 말
    "PM이나 Kafka 해 본 사람", "Kafka랑 Java 써 본 사람", "Kafka 하고 Java 써 본 사람", "SKT 프로젝트에서 PM 해 봤고 Kafka 써 본 사람",
    "최근 3년 PM 해 봤고 Kafka 써 본 사람", "최근 3년 Kafka 잘하는 사람", "최근 3년 Kafka 5년 이상 쓴 사람", "이서연이랑 SKT에서 같이 일한 사람",
    "이서연이랑 박가영이랑 같이 일한 사람", "이서연과 같이 일한 사람과 같이 일한 사람", "Kafka 써 본 PM", "PM 해 봤고 Kafka 써 봤고 SKT 해 본 사람",
    # 목록에 없거나, 풀어 적거나, 차수를 떼야 하는 말
    "없는회사 프로젝트 한 사람", "없는사람이랑 같이 일한 사람", "백엔드 해 본 사람", "보안 해 본 사람", "보안 엔지니어 해 본 사람", "SKT 앱 프로젝트 한 사람",
    "KEPLA 4차 한 사람", "22년 KEPLA 사업에 참여한 사람", "Java 8 써 본 사람",
    # "한"이 했다는 말인지 한 명이라는 말인지, "몇 명"이 세어 달라는 말인지 모름
    "PM 한 사람 찾아줘", "PM 한 분 추천해 주세요", "SKT 프로젝트에서 PM 한 분", "PM 한 사람 중에 Kafka 써 본 사람", "PM 해 본 사람 몇 명 알려줘",
    # 짝이 안 맞는 말
    "PM 프로젝트 한 사람", "Kafka 프로젝트 한 사람", "SKT 사업에 참여한 사람", "SKT 할 줄 아는 사람", "PM 써 본 사람", "이서연 해 본 사람", "Kafka 이력 보여줘",
    # 사람을 찾는 질문이 아님
    "PM 해 본 사람들이 쓴 기술", "Kafka", "PM", "사람", "", "이서연 전화번호 알려줘", "이서연 이력", "PM 해 본 사람 이름만 지워줘",
])
def test_everything_else_goes_to_llm(question):
    assert simple.decompose(question) is None


TECHS = [{"id": "S1", "name": "UI/UX 화면설계", "category": "UX/UI"}, {"id": "S2", "name": "인프라 모니터링", "category": "TA_Infrastructure"},
         {"id": "S3", "name": "서버 모니터링", "category": "서버_관리(On-Prem)"}, {"id": "S4", "name": "장애관리 프로세스 운영", "category": "QE_테스트, 장애관리"},
         {"id": "S5", "name": "Java", "category": "백엔드 개발_프로그래밍 언어"}, {"id": "S6", "name": "JavaScript", "category": "프론트엔드 개발_웹 언어"}]


@pytest.mark.parametrize("text, expected", [
    ("UI/UX", True), ("ux/ui", True), ("모니터링", True), ("장애관리", True), ("장애 관리", True), ("서버", True), ("인프라 설계", True), ("화면설계", True), ("제안", True),
    ("자바", False), ("인프라 모니터링", False), ("화면", False),
])
def test_broad_words(monkeypatch, text, expected):
    """분야를 가리키는 말은 LLM이 기술 목록으로 풀어야 한다. 기술 하나로 좁히면 그 분야 사람 대부분이 빠진다."""
    monkeypatch.setattr(simple, "master", lambda kind: TECHS)
    assert simple.broad(text) == expected


@pytest.mark.usefixtures("fixed_names")
def test_broad_alias_goes_to_llm(monkeypatch):
    """사전에 별칭으로 있어도 넓은 말이면 넘긴다. master에 그대로 있는 이름은 넓게 쓰여도 그 기술이다."""
    assert simple.kind_of("자바") == simple.kind_of("Java") == "tech"
    monkeypatch.setattr(simple, "broad", lambda text: True)
    assert simple.kind_of("자바") is None and simple.kind_of("Java") == "tech"


@pytest.mark.parametrize("text, expected", [("금융", True), ("금융권", True), ("제조", True), ("유통", True), ("공공", True),
                                            ("서비스", False), ("대외", False), ("Tech", False), ("물류", False)])
def test_domain_words(monkeypatch, text, expected):
    names = ["제1금융", "제2금융", "제조 대외", "제조 대내 Hi-Tech", "유통/물류/서비스", "공공"]
    domains = [{"id": f"D{i}", "name": name} for i, name in enumerate(names)]
    monkeypatch.setattr(simple, "master", lambda kind: domains)
    monkeypatch.setattr(simple, "resolve", lambda kind, text: ("D5", "name") if text == "공공" else (None, None))
    monkeypatch.setattr(matching, "master", lambda kind: domains)
    assert simple.is_domain(text) == expected


@pytest.mark.usefixtures("fixed_names")
def test_long_text_is_not_searched():
    assert simple.decompose("PM 해 봤고 " * 2000 + "Kafka 써 본 사람") is None


@pytest.fixture
def every_name(monkeypatch):
    """평가 질문의 정답에 나온 이름을 모두 목록에 있는 것으로 친다. 목록에 없어서 넘어간 것과 틀에 안 맞아 넘어간 것을 가르려고."""
    found = {}

    def collect(node):
        for field, value in node.items():
            if field in ("left", "right"):
                collect(value)
            elif field in ("client", "domain", "role", "tech"):
                found.update(dict.fromkeys(value["texts"], field))
            elif field in ("person", "project"):
                found[value["text"] if field == "project" else value] = field
    for case in CASES.values():
        for block in case["expected"]["blocks"]:
            collect(block)
        for name in case["expected"].get("names") or ():
            found[name["text"]] = name["field"]
    names = {text: kind for text, kind in found.items()}
    monkeypatch.setattr(simple, "find_name", lambda kind, text: {"X"} if names.get(text) == kind else {})
    monkeypatch.setattr(simple, "resolve", lambda kind, text: ("X", "name") if names.get(text) == kind else (None, None))
    monkeypatch.setattr(simple, "is_domain", lambda text: names.get(text) == "domain")


def test_never_wrong_on_evaluation_questions(every_name):
    """평가 질문 전체에서 규칙이 답한 것은 모두 정답과 같다. 하나라도 틀리면 그 틀을 빼거나 좁힌다."""
    answered = {case_id for case_id, case in CASES.items() if simple.decompose(case["question"])}
    for case_id in answered:
        assert simple.decompose(CASES[case_id]["question"]) == {"names": [], **CASES[case_id]["expected"]}, CASES[case_id]["question"]
    assert not [i for i in answered if CASES[i]["expected"].get("fallback")]  # Text2Cypher로 갈 질문을 가로채지 않는다
    assert len(answered) >= 20


# ---------------------------------------------------------------- 검색 앞단에서

@pytest.fixture
def asked(fixed_names, monkeypatch):
    """규칙 분해를 켜고, LLM에 간 (질문, 앞 질문)을 기록한다. LLM은 늘 PM 조건으로 답한다."""
    calls = []

    def llm(question, previous=None, missing=(), today=None):
        calls.append((question, previous and previous[0]))
        return simple.result([json.loads(json.dumps(PM))]), None
    monkeypatch.setenv("RULE_DECOMPOSE", "on")
    monkeypatch.setattr(pipeline, "decompose", llm)
    return calls


def test_search_without_llm(asked):
    sessions = {}
    got = pipeline.ask("SKT 프로젝트에서 Kafka 쓴 사람", None, sessions, TODAY)
    assert got["status"] == "ready" and not asked
    [block] = got["result"]["blocks"]
    assert (block["client"]["values"][0]["codes"], block["tech"]["values"][0]["codes"]) == (["C0001"], ["S0050"])
    assert sessions[got["session"]]["decomposed"]["blocks"] == [part(client=any_of("SKT"), tech=tech())]
    # 이어지는 질문은 앞 질문을 고치는 말일 수 있어 LLM이 본다
    pipeline.ask("PM 해 본 사람", got["session"], sessions, TODAY)
    assert asked == [("PM 해 본 사람", "SKT 프로젝트에서 Kafka 쓴 사람")]


def test_llm_takes_over_when_rule_misses_a_name(asked, monkeypatch):
    """규칙이 질문에 나온 이름을 빠뜨렸으면 버리고, LLM으로 처음부터 나눈다."""
    monkeypatch.setattr(simple, "decompose", lambda question: simple.result([PM]))
    question = "SKT 프로젝트에서 PM 한 사람"
    got = pipeline.ask(question, None, {}, TODAY)
    assert got["status"] == "end" and asked == [(question, None)] * pipeline.ATTEMPTS


def test_can_be_turned_off(asked, monkeypatch):
    monkeypatch.setenv("RULE_DECOMPOSE", "off")
    pipeline.ask("PM 해 본 사람", None, {}, TODAY)
    assert asked == [("PM 해 본 사람", None)]


def test_answers_other_names_without_keys(fixed_names, monkeypatch):
    """키 없이 도는 모드에서도 적어 두지 않은 질문을 검색할 수 있다."""
    monkeypatch.setenv("LLM_MODE", "recorded")
    question = "금융 프로젝트에서 Kafka 쓴 사람"
    assert question not in {c["question"] for c in CASES.values()}
    assert pipeline.ask(question, None, {}, TODAY)["message"] == recorded.NO_ANSWER
    monkeypatch.setenv("RULE_DECOMPOSE", "on")
    assert pipeline.ask(question, None, {}, TODAY)["status"] == "ready"
