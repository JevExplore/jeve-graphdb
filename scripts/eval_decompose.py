import argparse
import json
import time
from collections import Counter
from pathlib import Path

from openai import OpenAIError

from query_normalization.decompose import MODEL, ROOT, decompose, to_json
from query_normalization.masking import leaked_names, lookup_key, mask, unmask

CASE_FILES = [ROOT / "tests/decompose_cases.json", ROOT / "tests/decompose_cases_realistic.json"]
SET_LABELS = {"D": "기능 확인용", "R": "실사용형"}


def load_cases():
    return {c["id"]: c for path in CASE_FILES for c in json.loads(path.read_text(encoding="utf-8"))["cases"]}


def canonical_block(block):
    out = dict(block)
    for key, value in out.items():
        if isinstance(value, dict) and "texts" in value:
            texts = sorted(map(lookup_key, value["texts"]))
            out[key] = {"match": value.get("match") if len(texts) > 1 else None, "texts": texts}
        elif key in ("project", "program", "person"):
            out[key] = lookup_key(value)
    return json.dumps(out, ensure_ascii=False, sort_keys=True)


class LeakError(Exception):
    pass


def swap(node, table):
    if isinstance(node, list):
        return [swap(n, table) for n in node]
    if isinstance(node, dict):
        return {k: swap(v, table) for k, v in node.items()}
    return table.get(node, node) if isinstance(node, str) else node


def as_texts(node):
    """되돌린 값 객체를 분해 출력 모양(text)으로 바꿔 정답과 비교한다."""
    if isinstance(node, list):
        return [as_texts(n) for n in node]
    if not isinstance(node, dict):
        return node
    if "codes" in node:
        return node["text"]
    if "values" in node:
        return {"match": node["match"], "texts": node.get("texts", []) + [v["text"] for v in node["values"]]}
    return {k: as_texts(v) for k, v in node.items()}


def masked_call(case, prev, model, effort):
    previous, names = None, {}
    if prev:
        question, names = mask(prev["question"])
        previous = question, swap(prev["expected"], {n["text"]: tag for tag, n in names.items()})
    question, names = mask(case["question"], names)
    if leaked := leaked_names(question):
        raise LeakError(f"이름 남음 {leaked}")
    got, usage = decompose(question, previous, model, effort)
    return question, as_texts(unmask(got, names)), usage


def fallback_key(fallback):
    fallback = fallback or {}
    return fallback.get("reason"), sorted(map(lookup_key, fallback.get("missing") or []))


def compare(expected, got):
    checks = {
        "mode": (expected["mode"], got.get("mode")),
        "answer_shape": (expected["answer_shape"], got.get("answer_shape")),
        "fallback": (fallback_key(expected["fallback"]), fallback_key(got.get("fallback"))),
        "blocks": (sorted(map(canonical_block, expected["blocks"])),
                   sorted(map(canonical_block, got.get("blocks") or []))),
    }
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
        got, masked, tokens = None, None, Counter()
        try:
            masked, got, usage = masked_call(case, cases.get(case.get("previous")), args.model, args.effort)
            tokens.update(input=usage.input_tokens, cached=usage.input_tokens_details.cached_tokens,
                          output=usage.output_tokens, reasoning=usage.output_tokens_details.reasoning_tokens)
            problems = compare(case["expected"], got)
        except (json.JSONDecodeError, OpenAIError, LeakError) as error:
            problems = [f"오류: {error}"]
        ok, seconds = not problems, time.time() - t0
        print(f"{'✅' if ok else '❌'} {case['id']} ({seconds:.1f}s) {masked or case['question']}", flush=True)
        print("".join(f"    - {p}\n" for p in problems), end="")
        results.append({"id": case["id"], "masked": masked, "ok": ok, "seconds": seconds, "tokens": tokens, "problems": problems, "got": got})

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
