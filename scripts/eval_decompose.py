import argparse
import json
import time
from collections import Counter
from pathlib import Path

from openai import OpenAIError

from query_normalization.decompose import MODEL, ROOT, decompose, to_json
from query_normalization.matching import SIDES, lookup_key

TODAY = "2026-12-01"  # 케이스의 "올해" 기준
CASE_FILES = [ROOT / "tests/decompose_cases.json", ROOT / "tests/decompose_cases_realistic.json"]
SET_LABELS = {"D": "기능 확인용", "R": "실사용형"}
MEASURED = {"top_n", "group_count", "aggregate"}


def load_cases():
    return {c["id"]: c for path in CASE_FILES for c in json.loads(path.read_text(encoding="utf-8"))["cases"]}


def canonical_block(block):
    out = dict(block)
    for key, value in out.items():
        if isinstance(value, dict) and "texts" in value:
            texts = sorted(map(lookup_key, value["texts"]))
            out[key] = {"match": value.get("match") if len(texts) > 1 else None, "texts": texts}
        elif key in SIDES:
            out[key] = canonical_block(value)
        elif key == "project":
            out[key] = {k: lookup_key(v) for k, v in value.items()}
        elif key == "person":
            out[key] = lookup_key(value)
    return json.dumps(out, ensure_ascii=False, sort_keys=True)


def fallback_key(fallback):
    fallback = fallback or {}
    return fallback.get("reason"), sorted(map(lookup_key, fallback.get("missing") or []))


def names_key(names):
    return [(n["field"], lookup_key(n["text"]), lookup_key(n.get("conditions") or "")) for n in names or []]


def compare(expected, got):
    checks = {
        "mode": (expected["mode"], got.get("mode")),
        "answer_shape": (expected["answer_shape"], got.get("answer_shape")),
        "fallback": (fallback_key(expected["fallback"]), fallback_key(got.get("fallback"))),
        "blocks": (sorted(map(canonical_block, expected["blocks"])),
                   sorted(map(canonical_block, got.get("blocks") or []))),
        "names": (names_key(expected.get("names")), names_key(got.get("names"))),
    }
    if expected["answer_shape"]["type"] in MEASURED and expected["blocks"]:
        blocks = got.get("blocks") or [None]
        checks["first_block"] = (canonical_block(expected["blocks"][0]), blocks[0] and canonical_block(blocks[0]))
    return [f"{name}\n      기대 {want}\n      결과 {have}" for name, (want, have) in checks.items() if want != have]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--effort", help="reasoning effort")
    parser.add_argument("--only", help="쉼표로 구분한 케이스 ID")
    parser.add_argument("--out")
    args = parser.parse_args()

    cases = load_cases()
    only = set(args.only.split(",")) if args.only else None
    targets = [c for c in cases.values() if not only or c["id"] in only]

    results, started = [], time.time()
    for case in targets:
        t0 = time.time()
        got, tokens = None, Counter()
        prev = cases.get(case.get("previous"))
        try:
            got, usage = decompose(case["question"], prev and (prev["question"], prev["expected"]), args.model, args.effort, today=TODAY)
            tokens.update(input=usage.input_tokens, cached=usage.input_tokens_details.cached_tokens,
                          output=usage.output_tokens, reasoning=usage.output_tokens_details.reasoning_tokens)
            problems = compare(case["expected"], got)
        except (json.JSONDecodeError, OpenAIError) as error:
            problems = [f"오류: {error}"]
        ok, seconds = not problems, time.time() - t0
        print(f"{'✅' if ok else '❌'} {case['id']} ({seconds:.1f}s) {case['question']}", flush=True)
        print("".join(f"    - {p}\n" for p in problems), end="")
        results.append({"id": case["id"], "question": case["question"], "ok": ok, "seconds": seconds, "tokens": tokens,
                        "problems": problems, "got": got})

    passed = sum(r["ok"] for r in results)
    total_tokens = sum((r["tokens"] for r in results), Counter())
    print(f"\n모델 {args.model}: {passed}/{len(results)} 정답, 총 {time.time() - started:.0f}초")
    print(f"  토큰 {dict(total_tokens)}")
    totals = Counter(r["id"][0] for r in results)
    wins = Counter(r["id"][0] for r in results if r["ok"])
    for prefix in sorted(totals):
        print(f"  {SET_LABELS.get(prefix, prefix)} {wins[prefix]}/{totals[prefix]}")
    if args.out:
        Path(args.out).write_text(to_json(results), encoding="utf-8")


if __name__ == "__main__":
    main()
