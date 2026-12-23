"""Text2Cypher 실행 결과를 검색 에이전트에 넘길 모양으로 맞춘다 (#28).

- 표 (shape.type "table"): 앞 두 칸은 답 노드의 `종류_id`, `종류_name` (person_id, person_name 등)
- 값 (shape.type "value"): 답 모양이 count면 `count` 한 칸, 한 줄
- 계산 (답 모양 그대로): 답 모양이 aggregate면 `value`, `people` 두 칸, 한 줄. 블록 변환의 aggregate와 같은 모양 (#142)
- 항목별 세기 (답 모양 그대로): 답 모양이 group_count면 `group_id`, `group_name`, `count` 세 칸. 블록 변환과 같은 모양 (#142)
- 화면에는 SHOW_ROWS줄까지 넘기고, 전체 수는 total로 따로 넘긴다
"""
import math
import re

from cypher_conversion.build import GROUP_KEYS

SHOW_ROWS = 100
KINDS = {"person", "project", "client", "program", "domain", "skill", "role"}
ID_COLUMN = re.compile(r"([a-z]+)_id")
# group_count by → 노드 종류 (tech → skill). 블록 변환의 묶는 기준에서 읽어서 기준이 늘면 같이 늘어난다 (#145)
GROUP_KINDS = {by: label.lower() for by, (*_, label) in GROUP_KEYS.items()}


class BadShape(ValueError):
    pass


def columns_of(rows):
    return list(rows[0]) if rows else []


def blank(value):
    return value is None or (isinstance(value, str) and not value.strip())


def no_answer(rows):
    """답 노드 id가 모든 줄에서 비어 있으면 답이 없는 것 (OPTIONAL MATCH가 못 찾았을 때 null 한 줄이 나온다)."""
    columns = columns_of(rows)
    return bool(columns) and columns[0].endswith("_id") and all(blank(r[columns[0]]) for r in rows)


def legacy_group_table(columns):
    """#142 전 Text2Cypher의 항목별 계산 표: 앞 두 칸이 사람이 아닌 종류_id, 종류_name이고 계산값 칸이 뒤에 있다."""
    m = ID_COLUMN.fullmatch(columns[0]) if columns else None
    return bool(m) and m[1] in KINDS - {"person"} and columns[1:2] == [f"{m[1]}_name"] and len(columns) > 2


def legacy_aggregate_table(columns, rows):
    """#142 전에 저장된 평균·합계 표: 항목별 표에 인원수(people) 말고 계산값 칸(모든 줄이 수나 null)이 있다."""
    return legacy_group_table(columns) and any(
        c != "people" and all(r[c] is None or (type(r[c]) in (int, float) and math.isfinite(r[c])) for r in rows)
        for c in columns[2:])


def shape_of(columns, rows, answer_shape, saved=False):
    """칸 목록이 약속한 모양인지 보고 shape를 돌려준다. 안 맞으면 BadShape.
    saved는 저장된 검색 다시 열기. 예전 모양(#142 전 평균·합계 표)을 받고, 저장할 때 없던 검사(top_n 순위값)는 하지 않는다 (#145)."""
    if (answer_shape or {}).get("type") == "count":
        if columns != ["count"] or len(rows) != 1:
            raise BadShape(f"count는 count 한 칸, 한 줄이어야 한다: {columns}, {len(rows)}줄")
        count = rows[0]["count"]
        if type(count) is not int or count < 0:  # bool도 int라 type으로 본다. 0은 정상 답
            raise BadShape(f"count는 0 이상의 정수여야 한다: {count!r}")
        return {"type": "value"}
    if (answer_shape or {}).get("type") == "aggregate" and not (saved and legacy_aggregate_table(columns, rows)):
        # "또는" 묶음 평균, 합계가 넘어온다 (#142). 블록 변환과 같은 모양.
        # 다시 열기만 #142 전에 저장된 항목별 계산 표(role_id, role_name, avg_days)를 아래 표 검사로 받는다 (#145)
        if columns != ["value", "people"] or len(rows) != 1:
            raise BadShape(f"aggregate는 value, people 두 칸, 한 줄이어야 한다: {columns}, {len(rows)}줄")
        value, people = rows[0]["value"], rows[0]["people"]
        if type(people) is not int or people < 0:
            raise BadShape(f"people은 0 이상의 정수여야 한다: {people!r}")
        if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):  # 사람이 없으면 null
            raise BadShape(f"value는 수나 null이어야 한다: {value!r}")
        return dict(answer_shape)
    if (answer_shape or {}).get("type") == "group_count":  # "또는" 묶음 항목별 세기 (#142). 블록 변환의 group_tail과 같은 칸
        by = answer_shape.get("by")
        kind = GROUP_KINDS.get(by) if isinstance(by, str) else None  # 손상된 기록의 by가 목록이어도 TypeError 대신 BadShape (#145)
        if kind is None:
            raise BadShape(f"group_count의 by는 {sorted(GROUP_KINDS)} 중 하나여야 한다: {by!r}")
        if columns == ["group_id", "group_name", "count"]:
            for row in rows:  # group_name은 그래프에 이름이 없으면 null일 수 있다
                if blank(row["group_id"]) or type(row["count"]) is not int or row["count"] < 0:
                    raise BadShape(f"group_count 줄의 항목 코드나 인원수가 잘못됐다: {row!r}")
            return dict(answer_shape)
        # #142 전에 Text2Cypher가 쓰던 칸 이름(role_id, role_name, 인원수 칸 이름은 자유)은 전처럼 표로 받는다.
        # 저장된 검색을 다시 열 수 있게. 묶은 항목이 아닌 표(사람 목록 등)나 인원수 칸이 없는 표는 받지 않는다
        if not (columns[:2] == [f"{kind}_id", f"{kind}_name"] and len(columns) > 2):
            raise BadShape(f"group_count는 group_id, group_name, count 세 칸이어야 한다: {columns}")
    m = ID_COLUMN.fullmatch(columns[0]) if columns else None
    if not m or m[1] not in KINDS or columns[1:2] != [f"{m[1]}_name"]:
        raise BadShape(f"앞 두 칸은 종류_id, 종류_name이어야 한다: {columns}")
    if any(blank(r[columns[0]]) for r in rows):  # 모든 줄이 비었으면 no_answer로 먼저 거른다
        raise BadShape(f"{columns[0]}가 빈 줄이 있다")
    if (answer_shape or {}).get("type") == "top_n" and rows and not saved and not ("value" in columns[2:] and ranked(rows, "value")):
        # "또는" 순위 질문이 넘어온다 (#142). 순위값 없이 사람 목록만 오면 무엇으로 순위를 매겼는지 알 수 없다 (#145).
        # 새 검색은 프롬프트대로 value 칸만 본다 (다른 수 칸이 빈 순위값을 가리지 않게). 그 전에 저장된 기록은 saved라 검사하지 않는다
        raise BadShape(f"top_n은 앞 두 칸 뒤에 순위를 매긴 값 value(수) 칸이 있어야 한다: {columns}")
    return {"type": "table", "kind": m[1]}


def ranked(rows, column):
    """모든 줄의 값이 수인 칸 (순위값). bool은 수로 보지 않는다."""
    return all(type(r[column]) in (int, float) and math.isfinite(r[column]) for r in rows)


def asked_order(cypher):
    """질문이 순서를 정한 쿼리인지. 순서가 없으면 첫 칸(사람 코드)으로 정렬하라고 시켜서 (prompts/text2cypher_system.md) 그건 아니라고 본다."""
    *before, last = re.split(r"\bORDER\s+BY\b", cypher, flags=re.IGNORECASE)
    if not before or last.count("}") > last.count("{"):  # 정렬이 없거나 서브쿼리 안의 정렬뿐이다
        return False
    keys = re.split(r"\b(?:SKIP|LIMIT)\b", last, flags=re.IGNORECASE)[0].strip(" ;\n")
    return not re.fullmatch(r"(?:person_id|\w+\.id)(?:\s+ASC)?", keys, re.IGNORECASE)


def is_people(rows):
    return bool(rows) and isinstance(rows[0], dict) and "person_id" in rows[0]


def by_name(rows):
    return sorted(rows, key=lambda r: (str(r.get("person_name") or ""), str(r["person_id"])))


def in_order(rows, cypher):
    """사람 목록인데 질문에 순서가 없으면 이름순으로 (#215). 화면에 보일 만큼 자르기 전에 부른다."""
    return rows if not is_people(rows) or asked_order(cypher) else by_name(rows)


def shaped(rows, answer_shape, total, saved=False):
    columns = columns_of(rows)
    return {
        "shape": shape_of(columns, rows, answer_shape, saved),
        "columns": columns,
        "rows": rows[:SHOW_ROWS],
        "total": total,
    }
