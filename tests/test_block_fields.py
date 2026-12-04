"""블록 종류와 칸이 스키마, 프롬프트, 문서, Cypher 변환에서 같은지 본다 (#82)."""
import json
import re

from cypher_conversion.build import COMMON_FIELDS, FIELDS
from query_normalization.data import ROOT

# 분해 출력은 사업도 project 칸에 적는다
DECOMPOSED = {kind: {"project" if f == "program" else f for f in fields} for kind, fields in FIELDS.items()}


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


def test_schema():
    defs = json.loads(read("schemas/decompose_output.schema.json"))["$defs"]
    block, compare = defs["block"]["properties"], defs["compare"]["properties"]
    assert {*block["type"]["enum"], *compare["type"]["enum"]} == set(FIELDS)
    # or_group은 Cypher 변환이 먼저 받고 질문 분해 스키마에는 #141에서 들어간다. 그 전에도 통과하게 둔다
    assert {*block, *compare} | {"or_group"} == COMMON_FIELDS.union(*DECOMPOSED.values())


def test_prompt():
    table = read("prompts/decompose_system.md").split("# 블록 8종")[1].split("\n# ")[0]
    rows = re.findall(r"^\| ([a-z_]+) \|.*\| (.+) \|$", table, re.MULTILINE)
    fields = {kind: {cell.split()[0] for cell in cells.split(", ")} for kind, cells in rows}
    del fields["type"]  # 표 머리
    assert fields == DECOMPOSED


def test_docs():
    section = read("docs/condition_block_format.md").split("## 4. 블록 8종")[1].split("\n## ")[0]
    blocks = re.split(r"^### 4-\d+\. `(\w+)`", section, flags=re.MULTILINE)[1:]
    cells = {kind: re.findall(r"^\| (`[^|]+) \|", text, re.MULTILINE) for kind, text in zip(blocks[::2], blocks[1::2])}
    assert {kind: set(re.findall(r"`(\w+)`", " ".join(found))) for kind, found in cells.items()} == FIELDS
