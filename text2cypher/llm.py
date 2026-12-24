"""LLM에 프롬프트를 보내 Cypher를 받는다 (#28).

시간: LLM 10초 + 실행 3초(guard)로 최악 약 13초. 검색 에이전트의 요청 하나 55초 안에 질문 분해와 함께 들어간다.
다시 시도하지 않는다. 한 번 더 부르면 최악 시간이 두 배가 된다.
모델과 호출 방식은 질문 분해(query_normalization/decompose.py)와 같게 둔다.
"""
import json

from query_normalization import cache
from query_normalization.decompose import MODEL, default_client
from text2cypher.period import expand
from text2cypher.prompt import SYSTEM_PROMPT

LLM_TIMEOUT_SECONDS = 10

TEXT_FORMAT = {"format": {"type": "json_schema", "name": "text2cypher", "strict": True, "schema": {
    "type": "object",
    "properties": {"cypher": {"type": "string"}},
    "required": ["cypher"],
    "additionalProperties": False,
}}}


def client():
    return default_client().with_options(timeout=LLM_TIMEOUT_SECONDS, max_retries=0)


def generate_cypher(message, llm=None, model=MODEL):
    """(Cypher 문장, 사용량). llm은 테스트에서 가짜 클라이언트를 넣을 때 쓴다.
    기간 필터 표시(PERIOD_OK)는 여기서 식으로 바꿔서, 서비스와 평가가 같은 Cypher를 실행하고 저장한다 (#185)."""
    def call():
        response = (llm or client()).responses.create(
            model=model,
            instructions=SYSTEM_PROMPT,
            input=message,
            text=TEXT_FORMAT,
            store=False,
            service_tier="priority",
        )
        return response.output_text, response.usage

    text, usage = cache.answer(call, model, SYSTEM_PROMPT, TEXT_FORMAT, message)
    return expand(json.loads(text)["cypher"]), usage
