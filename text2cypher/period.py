"""Text2Cypher 기간 필터 표시 (#185). LLM은 짧은 표시만 쓰고, 긴 기간 식은 여기서 끼운다.

LLM에게 600자짜리 기간 식을 그대로 옮겨 쓰게 했더니 끝의 닫는 괄호를 하나 빠뜨려 문법 오류가 났다 (평가 T09, T21).
표시를 식으로 바꾸는 건 코드라 괄호가 틀릴 일이 없고, 식은 블록 변환(cypher_conversion/build.py FILTER_SPAN)과 같다.

    PERIOD_OK(pj, r)    사내 이력. pj는 프로젝트, r은 PARTICIPATED_IN 선 변수
    PERIOD_OK_PRE(r)    입사 전 이력. r은 PRE_HIRE_SERVED 선 변수

둘 다 $period_from이 null이면 참 (전체 기간).
"""
import re

from cypher_conversion.build import FILTER_SPAN

SINCE, UNTIL = "$period_from", "$period_to"
NAME = r"([A-Za-z_][A-Za-z0-9_]*)"
IN_HOUSE_MARK = re.compile(rf"\bPERIOD_OK\(\s*{NAME}\s*,\s*{NAME}\s*\)")
PRE_HIRE_MARK = re.compile(rf"\bPERIOD_OK_PRE\(\s*{NAME}\s*\)")


def span(node):
    return FILTER_SPAN.format(start=f"{node}.start", end=f"{node}.end", since=SINCE, until=UNTIL)


def in_house(pj, r):
    """블록 변환 FILTER_IN_HOUSE와 같은 식 (변수 이름만 바꿀 수 있게)."""
    dated = f"({pj}.start IS NOT NULL OR {pj}.end IS NOT NULL OR {r}.start IS NOT NULL OR {r}.end IS NOT NULL)"
    return f"({SINCE} IS NULL OR {dated} AND {span(pj)} AND {span(r)})"


def pre_hire(r):
    """입사 전 이력은 블록 변환처럼 range와 같게 본다 (날짜 하나는 있어야, 끝 >= 시작일, 시작 <= 끝일)."""
    return (f"({SINCE} IS NULL OR ({r}.start IS NOT NULL OR {r}.end IS NOT NULL)"
            f" AND coalesce({r}.end, date($today)) >= date({SINCE}) AND {r}.start <= date({UNTIL}))")


def expand(cypher):
    """표시를 기간 식으로 바꾼 Cypher. 표시가 없으면 그대로."""
    cypher = PRE_HIRE_MARK.sub(lambda m: pre_hire(m[1]), cypher)
    return IN_HOUSE_MARK.sub(lambda m: in_house(m[1], m[2]), cypher)
