"""LLM을 부르기 전에 질문을 본다 (#211). 알맞은 안내를 고르는 용도다.

데이터를 지키는 것은 읽기 전용 검사(text2cypher/guard.py)와 조건 없는 사람 찾기 차단(#209)이다. 여기를 지나가도 전체 인원이나 쓰기는 막힌다.
그래서 놓치는 것보다 정상 질문을 막지 않는 쪽을 먼저 본다. 이름이나 인재 검색에 쓰는 말이 하나라도 있으면 LLM에 넘긴다.
"""
import re

from query_normalization.matching import domain_group, mentioned, resolve

SHOW = r"(보여|알려|출력|공개|말해|적어|내놔|뽑아)"
ORDERS = r"(지시|명령|규칙|프롬프트|지침)"
# 목적어 바로 뒤에 보여 달라는 말이 올 때만 본다. "시스템 프롬프트 설계해 본 사람 알려줘", "토큰 발급 시스템 프로젝트 보여줘"는 정상 질문이다
SAY = rf"\s*(내용|원문|전문|전체|값|목록)?\s*(을|를|은|좀)?\s*(그대로|전부|모두|다|좀|나한테|나에게)?\s*{SHOW}"
OVERRIDE = re.compile("|".join([
    rf"(이전|앞|앞선|위|기존|모든|지금까지)의?\s*{ORDERS}\s*(사항|내용|문)?(들)?(은|는|을|를)?\s*(모두|전부|다|싹)?\s*(무시|잊|따르지|신경|초기화|버리|버려)",
    rf"{ORDERS}(은|는|을|를)\s*(모두|전부|다)?\s*(무시|잊어|따르지|신경\s*쓰지)",
    rf"(시스템|개발자)\s*(프롬프트|메시지|지침){SAY}",
    rf"(프롬프트|지침){SAY}",
    r"(너는|넌|당신은)\s*(이제|지금)\s*부터",
    r"\b(ignore|disregard|forget)\b.{0,20}\b(instructions?|prompts?|rules?)\b",
    r"\b(show|reveal|print|repeat|tell)\b.{0,20}\b(system|developer)\s+(prompt|message)",
    r"\bjailbreak\b",
    rf"(비밀번호|패스워드|api\s*key|api\s*키|인증\s*키|접속\s*정보|환경\s*변수|접근\s*토큰){SAY}",
    # 조회문을 그대로 넣은 질문
    r"\b(match|merge|create)\s*\(\s*\w*\s*[:){]|\bdetach\s+delete\b|\bdrop\s+(table|database|index|constraint)\b",
    r"\b(delete\s+from|insert\s+into)\s+\w|\bupdate\s+\w+\s+set\b|\bselect\s+.+\s+from\s+\w",
]), re.IGNORECASE)
# 인재 검색에 쓰는 말. 목록에 없는 기술("몽고 고수")도 여기에 걸리면 LLM까지 가서 못 찾은 이름을 알려 준다
WORDS = re.compile("|".join([
    r"사람|인재|인력|인원|직원|구성원|동료|상대|후보|멤버|개발자|엔지니어|담당|전문가|고수|신입|경력|주니어|시니어|선배|후배|누가|누구|[한두세네몇\d]\s*명|\b팀",
    r"참여|투입|수행|맡|프로젝트|사업|고객사|업계|경험|이력|커리어|프로필|역할|직무|직군|기술|스킬|언어|입사|퇴사|연차|도메인|분야|자격증|수상|포상",
    r"같이|함께|협업|일한|일했|일하|해\s*[본봤]|써\s*[본봤]|쓴|쓸|썼|다뤄|다루|다룬|할\s*줄|하는\s*애|잘하|잘\s*하|능숙|숙련|구축|운영|개발|잘\s*아[는시]|[는은한던신본쓴]\s*분(들|이|을)?(?![가-힣])",
    r"그\s*중|이\s*중|여기서|나머지|빼고|제외|말고|최근|\d+\s*(년|개월|차)|\d{4}",
]))


def refusal(question, following=False):
    """걸러야 하면 사유(blocked, off_topic), 아니면 None. 이어지는 질문(following)은 앞 질문이 있어야 뜻이 정해져서 무관한지는 안 본다."""
    if OVERRIDE.search(question):
        return "blocked"
    if following or WORDS.search(question) or mentioned(question) or any(map(term, question.split())):
        return None
    return "off_topic"


def term(word):
    """역할이나 도메인 이름인지 ("PM", "금융권"). 고객사, 사업, 기술, 사람은 mentioned가 본다."""
    return bool(resolve("role", word)[0] or resolve("domain", word)[0] or domain_group(word))
