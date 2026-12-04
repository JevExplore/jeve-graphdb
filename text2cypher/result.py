"""Text2Cypher 실행 결과를 검색 에이전트에 넘길 모양으로 맞춘다 (#28).

- 표 (shape.type "table"): 앞 두 칸은 답 노드의 `종류_id`, `종류_name` (person_id, person_name 등)
- 값 (shape.type "value"): 답 모양이 count면 `count` 한 칸, 한 줄
- 계산 (답 모양 그대로): 답 모양이 aggregate면 `value`, `people` 두 칸, 한 줄. 블록 변환의 aggregate와 같은 모양 (#142)
- 항목별 세기 (답 모양 그대로): 답 모양이 group_count면 `group_id`, `group_name`, `count` 세 칸. 블록 변환과 같은 모양 (#142)
- 화면에는 SHOW_ROWS줄까지 넘기고, 전체 수는 total로 따로 넘긴다
"""
import math
import re

SHOW_ROWS = 100
KINDS = {"person", "project", "client", "program", "domain", "skill", "role"}
ID_COLUMN = re.compile(r"([a-z]+)_id")
GROUP_KINDS = {"role": "role", "client": "client", "domain": "domain", "tech": "skill", "program": "program"}  # group_count by → 노드 종류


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


def shape_of(columns, rows, answer_shape):
    """칸 목록이 약속한 모양인지 보고 shape를 돌려준다. 안 맞으면 BadShape."""
    if (answer_shape or {}).get("type") == "count":
        if columns != ["count"] or len(rows) != 1:
            raise BadShape(f"count는 count 한 칸, 한 줄이어야 한다: {columns}, {len(rows)}줄")
        count = rows[0]["count"]
        if type(count) is not int or count < 0:  # bool도 int라 type으로 본다. 0은 정상 답
            raise BadShape(f"count는 0 이상의 정수여야 한다: {count!r}")
        return {"type": "value"}
    if (answer_shape or {}).get("type") == "aggregate" and not legacy_group_table(columns):
        # "또는" 묶음 평균, 합계가 넘어온다 (#142). 블록 변환과 같은 모양.
        # #142 전에 저장된 항목별 계산 표(role_id, role_name, avg_days)는 아래 표 검사로 받아 다시 열 수 있게 한다 (#145)
        if columns != ["value", "people"] or len(rows) != 1:
            raise BadShape(f"aggregate는 value, people 두 칸, 한 줄이어야 한다: {columns}, {len(rows)}줄")
        value, people = rows[0]["value"], rows[0]["people"]
        if type(people) is not int or people < 0:
            raise BadShape(f"people은 0 이상의 정수여야 한다: {people!r}")
        if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):  # 사람이 없으면 null
            raise BadShape(f"value는 수나 null이어야 한다: {value!r}")
        return dict(answer_shape)
    if (answer_shape or {}).get("type") == "group_count":  # "또는" 묶음 항목별 세기 (#142). 블록 변환의 group_tail과 같은 칸
        if columns == ["group_id", "group_name", "count"]:
            for row in rows:  # group_name은 그래프에 이름이 없으면 null일 수 있다
                if blank(row["group_id"]) or type(row["count"]) is not int or row["count"] < 0:
                    raise BadShape(f"group_count 줄의 항목 코드나 인원수가 잘못됐다: {row!r}")
            return dict(answer_shape)
        # #142 전에 Text2Cypher가 쓰던 칸 이름(role_id, role_name, 인원수 칸 이름은 자유)은 전처럼 표로 받는다.
        # 저장된 검색을 다시 열 수 있게. 묶은 항목이 아닌 표(사람 목록 등)나 인원수 칸이 없는 표는 받지 않는다
        by = answer_shape.get("by")
        kind = GROUP_KINDS.get(by) if isinstance(by, str) else None  # 손상된 기록의 by가 목록이어도 TypeError 대신 BadShape (#145)
        if not (kind and columns[:2] == [f"{kind}_id", f"{kind}_name"] and len(columns) > 2):
            raise BadShape(f"group_count는 group_id, group_name, count 세 칸이어야 한다: {columns}")
    m = ID_COLUMN.fullmatch(columns[0]) if columns else None
    if not m or m[1] not in KINDS or columns[1:2] != [f"{m[1]}_name"]:
        raise BadShape(f"앞 두 칸은 종류_id, 종류_name이어야 한다: {columns}")
    if any(blank(r[columns[0]]) for r in rows):  # 모든 줄이 비었으면 no_answer로 먼저 거른다
        raise BadShape(f"{columns[0]}가 빈 줄이 있다")
    return {"type": "table", "kind": m[1]}


def shaped(rows, answer_shape, total):
    columns = columns_of(rows)
    return {
        "shape": shape_of(columns, rows, answer_shape),
        "columns": columns,
        "rows": rows[:SHOW_ROWS],
        "total": total,
    }
