"""프로젝트 표현 → 프로젝트 ID 평가 (#76). tests/project_cases.json의 질의를 master 찾기 → Jev 세 단계로 돌려 정답과 비교한다.

    python scripts/eval_projects.py [--only A1,G4] [--out 결과.json]
"""
import argparse
import json
import time
from pathlib import Path

from query_normalization import jev, projects
from query_normalization.data import ROOT
from query_normalization.matching import name_value

CASES = ROOT / "tests/project_cases.json"


def resolved(case):
    """(받은 프로젝트 ID 목록, 칸과 방법). 사업 전체면 소속 프로젝트 전부."""
    _, programs, clients, _ = projects.masters()
    field, value = name_value("project", case["text"], case.get("conditions"))
    block = {"type": "participation", "negate": False, field: value}
    if client := case.get("client"):
        block["client"] = {"match": "any", "values": [{"text": clients[client], "codes": [client], "status": "confirmed"}]}
    projects.resolve(case["question"], block)
    value = block.get("program") or block.get("project")
    if not value or value["status"] != "confirmed":
        return [], "not_found"
    if "program" in block:
        return sorted(programs[value["codes"][0]]["project_ids"]), f"program/{value['method']}"
    return sorted(value["codes"]), f"project/{value['method']}"


def short(answers):
    """Jev 답을 짧게: choice는 고른 보기와 확률, noul은 확률."""
    if answer := answers.get("target"):
        label = answer.get("choice", "")
        return f"J1 {label.split(' ', 1)[0]} {(answer.get('probabilities') or {}).get(label, 0):.2f}"
    return " ".join(f"{qid} {a.get('noul', 0):.2f}" for qid, a in answers.items())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", help="쉼표로 구분한 케이스 ID")
    parser.add_argument("--out")
    args = parser.parse_args()
    only = set(args.only.split(",")) if args.only else None
    cases = [c for c in json.loads(CASES.read_text(encoding="utf-8"))["cases"] if not only or c["id"] in only]

    ask, log = jev.ask, []
    jev.ask = lambda state, questions: log.append(ask(state, questions)) or log[-1]
    results, started = [], time.time()
    for case in cases:
        log.clear()
        got, path = resolved(case)
        ok = got == sorted(case["expected"])
        trace = [short(answers) for answers in log]
        print(f"{'✅' if ok else '❌'} {case['id']} {path} {case['question']}  {' | '.join(trace)}", flush=True)
        if not ok:
            print(f"    기대 {case['expected']}\n    결과 {got}")
        results.append({"id": case["id"], "ok": ok, "got": got, "path": path, "trace": trace})

    print(f"\n{sum(r['ok'] for r in results)}/{len(results)} 정답, 총 {time.time() - started:.0f}초")
    if args.out:
        Path(args.out).write_text(json.dumps(results, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
