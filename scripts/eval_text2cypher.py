"""Text2Cypher 평가 (#157). tests/text2cypher_cases.json의 질문을 실제 LLM과 Neo4j로 돌려 정답 id와 비교한다.

정답(expected)은 적재본에 따라 달라지니, 먼저 scripts/text2cypher_expected.py로 지금 그래프 기준인지 본다.

실행:
  python scripts/eval_text2cypher.py                  전체
  python scripts/eval_text2cypher.py --only T01,T05   일부만
  --out results.json                                  케이스별 결과(쿼리, 문제) 저장
  --today YYYY-MM-DD                                  기준일 (기본: 케이스 파일의 as_of)
  --prompt FILE                                       다른 시스템 프롬프트로 돌린다

고치기 전·후 비교 (같은 평가 코드로 프롬프트만 바꾼다):
  git show origin/main:prompts/text2cypher_system.md > old_prompt.md
  python scripts/eval_text2cypher.py --prompt old_prompt.md --out before.json
  python scripts/eval_text2cypher.py --out after.json

접속: OPENAI_API_KEY, NEO4J_URI, NEO4J_USER, NEO4J_PASSWORD (.env 또는 환경 변수)
"""
import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import openai  # noqa: E402
from neo4j.exceptions import ClientError  # noqa: E402

from text2cypher import llm as text2cypher_llm  # noqa: E402
from text2cypher.answer import query_failure  # noqa: E402
from text2cypher.guard import CypherRejected, run_checked  # noqa: E402
from text2cypher.llm import MODEL, generate_cypher  # noqa: E402
from text2cypher.prompt import build_input  # noqa: E402
from text2cypher.result import BadShape, columns_of, shape_of  # noqa: E402

CASES = ROOT / "tests" / "text2cypher_cases.json"
MAX_ROWS = 5000  # 정답과 비교하려고 화면용 100줄 제한 없이 다 받는다 (정답은 많아야 200명 안쪽)


def score(case, rows):
    """문제 목록. 비면 정답. 케이스가 모두 find라 순서 없이 첫 칸(종류_id) 값의 집합으로 본다.
    서비스와 같은 결과 모양 검사(칸 이름 등)를 먼저 해서, 모양이 틀리면 id가 맞아도 오답이다."""
    got = set()
    if rows:
        columns = columns_of(rows)
        try:
            shape_of(columns, rows, case["input"]["answer_shape"])
        except BadShape as e:
            return [f"결과 모양 오류: {e}"]
        ids = [r[columns[0]] for r in rows]
        if not all(isinstance(i, str) for i in ids):  # collect(p.id) 같은 목록이 오면 집합을 못 만든다
            bad = next(i for i in ids if not isinstance(i, str))
            return [f"{columns[0]} 칸 값이 코드 글자가 아님 ({type(bad).__name__})"]
        got = set(ids)
    want = set(case["expected"]["ids"])
    out = []
    if extra := sorted(got - want):
        out.append(f"정답에 없는 {len(extra)}개: {extra[:10]}")
    if missing := sorted(want - got):
        out.append(f"빠진 {len(missing)}개: {missing[:10]}")
    return out


def run_case(case, today, model=MODEL, llm=None, run=run_checked):
    """(쿼리 또는 None, 문제 목록). llm, run은 테스트에서 가짜를 넣을 때 쓴다."""
    message, params = build_input(case["input"], today)
    try:
        cypher, _ = generate_cypher(message, llm, model)
    except (openai.OpenAIError, json.JSONDecodeError, KeyError, TypeError) as e:
        return None, [f"LLM 오류: {type(e).__name__}: {e}"]
    try:
        rows, cut = run(cypher, params, max_rows=MAX_ROWS)
    except CypherRejected as e:
        return cypher, [f"안전장치 차단: {e}"]
    except ClientError as e:
        # 서비스와 같은 기준으로 질문 탓 오류(문법, 시간 초과 등)만 적고, 인증, DB 이름 같은 장애는 멈춘다
        if query_failure(e) is None:
            raise
        return cypher, [f"쿼리 오류: {e.code}"]
    problems = score(case, rows)
    if cut:
        problems.append(f"{MAX_ROWS}줄에서 잘림")
    return cypher, problems


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", help="쉼표로 구분한 케이스 ID")
    parser.add_argument("--today", help="기준일 YYYY-MM-DD (기본: 케이스 파일의 as_of)")
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--prompt", help="시스템 프롬프트 파일 (기본: prompts/text2cypher_system.md). 고치기 전 프롬프트와 비교할 때")
    parser.add_argument("--out")
    args = parser.parse_args()
    if args.prompt:  # generate_cypher가 부를 때마다 이 값을 읽는다
        text2cypher_llm.SYSTEM_PROMPT = Path(args.prompt).read_text(encoding="utf-8")

    data = json.loads(CASES.read_text(encoding="utf-8"))
    today = args.today or data["as_of"]
    only = set(args.only.split(",")) if args.only else None
    targets = [c for c in data["cases"] if not only or c["id"] in only]
    print(f"정답 기준: {data['data_version']}, 기준일 {today}")

    results, started = [], time.time()
    for case in targets:
        t0 = time.time()
        cypher, problems = run_case(case, today, args.model)
        ok, seconds = not problems, time.time() - t0
        print(f"{'✅' if ok else '❌'} {case['id']} ({seconds:.1f}s) {case['question']}", flush=True)
        print("".join(f"    - {p}\n" for p in problems), end="")
        results.append({"id": case["id"], "question": case["question"], "ok": ok, "seconds": round(seconds, 1),
                        "problems": problems, "cypher": cypher})

    passed = sum(r["ok"] for r in results)
    print(f"\n모델 {args.model}: {passed}/{len(results)} 정답, 총 {time.time() - started:.0f}초")
    if args.out:
        Path(args.out).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
