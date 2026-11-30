import unicodedata

import pytest

from query_normalization.decompose import SYSTEM_PROMPT
from query_normalization.masking import leaked_names, mask, name_index, read, unmask
from scripts.eval_decompose import compare, hidden, load_cases, masked_request

CASES = load_cases()


def masked_names(question):
    masked, names = mask(question)
    return masked, {tag: (n["text"], sorted(n["codes"])) for tag, n in names.items()}


def test_program_aliases():
    aliases = {key: codes for (kind, key), codes in name_index().items() if kind == "program" and key.isascii()}
    assert {key: list(codes) for key, codes in aliases.items()} == {
        "mirak": ["B0001"], "tidra": ["B0003"], "vekta": ["B0004"], "sofa": ["B0011"], "kepla": ["B0012"],
        "teravo": ["B0017"], "formiq": ["B0031"], "nexola": ["B0040"], "zelva": ["B0043"]}


@pytest.mark.parametrize("question, masked, names", [
    ("SKT에서 PHP 써본 사람", "[고객사1]에서 PHP 써본 사람", {"[고객사1]": ("SKT", ["C0001"])}),
    ("KT랑 SK텔레콤 둘 다", "[고객사1]랑 [고객사2] 둘 다", {"[고객사1]": ("KT", ["C0004"]), "[고객사2]": ("SK텔레콤", ["C0001"])}),
    ("SK 텔레콤이랑 SKT", "[고객사1]이랑 [고객사1]", {"[고객사1]": ("SK 텔레콤", ["C0001"])}),
    ("LG 프로젝트 해본 사람", "[고객사1] 프로젝트 해본 사람", {"[고객사1]": ("LG", ["C0006", "C0018"])}),
    ("SK(주) 프로젝트", "[고객사1] 프로젝트", {"[고객사1]": ("SK(주)", ["C0019"])}),
    ("LG전자에서 일한 사람", "[고객사1]에서 일한 사람", {"[고객사1]": ("LG전자", [])}),
    ("SK에코플랜트랑 KT", "[고객사1]랑 [고객사2]", {"[고객사1]": ("SK에코플랜트", []), "[고객사2]": ("KT", ["C0004"])}),
    ("LG계열이랑 SKT프로젝트", "[고객사1]계열이랑 [고객사2]프로젝트",
     {"[고객사1]": ("LG", ["C0006", "C0018"]), "[고객사2]": ("SKT", ["C0001"])}),
    ("SK하이닉스랑 일한 PM", "[고객사1]랑 일한 PM", {"[고객사1]": ("SK하이닉스", ["C0007"])}),
    ("SKT향 프로젝트, KT출신", "[고객사1]향 프로젝트, [고객사2]출신", {"[고객사1]": ("SKT", ["C0001"]), "[고객사2]": ("KT", ["C0004"])}),
    ("LG이노텍출신", "[고객사1]출신", {"[고객사1]": ("LG이노텍", [])}),
    ("LG디스플레이랑 일한 사람", "[고객사1]랑 일한 사람", {"[고객사1]": ("LG디스플레이", [])}),
    ("SKT든지 KT뿐", "[고객사1]든지 [고객사2]뿐", {"[고객사1]": ("SKT", ["C0001"]), "[고객사2]": ("KT", ["C0004"])}),
    ("SKT에게서, KT엔", "[고객사1]에게서, [고객사2]엔", {"[고객사1]": ("SKT", ["C0001"]), "[고객사2]": ("KT", ["C0004"])}),
    ("LG마그나에서 일한 사람", "[고객사1]에서 일한 사람", {"[고객사1]": ("LG마그나", [])}),
    ("SOFA 끝나고 KEPLA", "[사업1] 끝나고 [사업2]", {"[사업1]": ("SOFA", ["B0011"]), "[사업2]": ("KEPLA", ["B0012"])}),
    ("김민수 님이랑 일한 사람", "[사람1] 님이랑 일한 사람", {"[사람1]": ("김민수", ["V0067", "V0074"])}),
    ("한국HP에서 HP-UX 써본 사람", "[고객사1]에서 HP-UX 써본 사람", {"[고객사1]": ("한국HP", ["C0016"])}),
    ("광호님이랑 일한 사람", "[사람1]님이랑 일한 사람", {"[사람1]": ("광호", ["V0002", "V0020"])}),
    ("서연 씨와 일한 사람", "[사람1] 씨와 일한 사람", {"[사람1]": ("서연", ["V0159"])}),
    ("이서현님이랑 일한 사람", "[사람1]님이랑 일한 사람", {"[사람1]": ("이서현", [])}),
    ("봉광호님이랑 일한 사람", "[사람1]님이랑 일한 사람", {"[사람1]": ("봉광호", [])}),
    ("남궁광호 씨와 일한 사람", "[사람1] 씨와 일한 사람", {"[사람1]": ("남궁광호", [])}),
    ("서연님이랑 이서연님", "[사람1]님이랑 [사람1]님", {"[사람1]": ("서연", ["V0159"])}),
    ("팀장님, 담당자님과 원석 프로젝트", "팀장님, 담당자님과 원석 프로젝트", {}),
])
def test_mask(question, masked, names):
    assert masked_names(question) == (masked, names)


def test_long_glued_client():
    glued = "SKT" + "이나" * 40 + "쿄"
    assert masked_names(f"{glued} 해본 사람") == ("[고객사1] 해본 사람", {"[고객사1]": (glued, [])})


def test_decomposed_hangul():
    question = unicodedata.normalize("NFD", "이서연이랑 일한 사람")
    assert mask(question)[0] == "[사람1]이랑 일한 사람" and leaked_names(question)


def test_group_name_asks():
    _, names = masked_names("SK 프로젝트 해본 사람")
    assert len(names["[고객사1]"][1]) > 10


def test_longest_name_first():
    masked, names = masked_names("SK하이닉스 KEPLA 수요 공급 계획 고도화 해본 사람")
    assert masked == "[사업1] 해본 사람" and names["[사업1]"][1] == ["B0012"]


@pytest.mark.parametrize("case", CASES.values(), ids=lambda c: c["id"])
def test_no_leak_in_request(case):
    masked_request(case, CASES.get(case.get("previous")))


def test_eval_output_hides_names():
    _, names = mask("이서연이랑 일한 사람")
    base = {"mode": "new", "answer_shape": {"type": "find"}, "fallback": None}
    problems = compare({**base, "blocks": [{"type": "worked_with", "person": "이서연"}]},
                       {**base, "blocks": [{"type": "worked_with", "person": "김민수"}]})
    shown = [hidden(p, names) for p in problems]
    assert len(shown) == 1 and "[사람1]" in shown[0] and not leaked_names(shown[0])


def test_system_prompt_has_no_names():
    assert leaked_names(SYSTEM_PROMPT) == []


def test_terms_not_masked():
    terms = [n for kind in ("tech", "role") for e in read(f"nor_dict/{kind}.json")["entries"] for n in [e["name"], *e["aliases"]]]
    terms += [d["name"] for d in read("n_master/domain.json")]
    question = " ".join(terms)
    assert mask(question) == (question, {}) and leaked_names(question) == []


@pytest.mark.parametrize("text", ["이서연이랑 일한 사람", "SK하이닉스 해본 사람", "LGU+ 프로젝트", "SK Telecom 프로젝트",
                                  "E-Mart 일", "쿠팡 프로젝트", "한전 프로젝트", "광호님", "이서현 씨"])
def test_guard_catches_raw_names(text):
    assert leaked_names(text)


def test_unmask_moves_placeholder_to_its_slot():
    _, names = mask("SKT에서 SOFA 해본 김민수")
    result = {"blocks": [{"type": "participation", "negate": False,
                          "client": {"match": "any", "texts": ["[고객사1]", "[사업1]"]}, "tech": {"match": "all", "texts": ["k8s"]}},
                         {"type": "worked_with", "negate": False, "person": "[사람1]"}]}
    participation, worked_with = unmask(result, names)["blocks"]
    assert participation["client"] == {"match": "any", "values": [
        {"text": "[고객사1]", "codes": ["C0001"], "status": "confirmed", "method": "abbr"}]}
    assert participation["program"]["codes"] == ["B0011"] and participation["tech"] == {"match": "all", "texts": ["k8s"]}
    assert worked_with["person"] == {"text": "[사람1]", "codes": ["V0067", "V0074"], "status": "ask_user", "method": "name"}


def test_unmask_moves_placeholder_out_of_term_fields():
    _, names = mask("SOFA 해본 PM")
    result = {"blocks": [{"type": "participation", "negate": False, "role": {"match": "any", "texts": ["[사업1]", "PM"]}}]}
    block = unmask(result, names)["blocks"][0]
    assert block["program"]["codes"] == ["B0011"] and block["role"] == {"match": "any", "texts": ["PM"]}


def test_unmask_keeps_glued_person_masked():
    _, names = mask("이서연 PM이랑 일한 사람")
    result = {"blocks": [{"type": "worked_with", "negate": False, "role": {"match": "any", "texts": ["[사람1] PM"]}}]}
    assert unmask(result, names)["blocks"][0]["role"] == {"match": "any", "texts": ["[사람1] PM"]}


def test_unmask_restores_placeholder_inside_text():
    masked, names = mask("입사 전에 KT-DS 일 해 본 사람")
    result = {"blocks": [{"type": "pre_hire", "negate": False, "client": {"match": "any", "texts": ["[고객사1]-DS"]}}]}
    assert masked == "입사 전에 [고객사1]-DS 일 해 본 사람"
    assert unmask(result, names)["blocks"][0]["client"] == {"match": "any", "texts": ["KT-DS"]}
