"""검색 결과 화면 기간 필터 (#184). 기간별 결과를 서버에서 다시 검색할 때 블록에 넣을 기간.

기간을 넣는 블록: 부정이 아닌 participation, pre_hire, compare의 left, right.
기간을 안 넣는 블록: 부정 블록, hire_period, has_skill, worked_with, person, program_all_stages.
질문에 기간이 이미 있으면 이번 범위 밖이라 그 질문은 기간 필터 대상에서 뺀다.
"""
import copy

from cypher_conversion.graph_format import as_date

HISTORY = {"participation", "pre_hire"}
PRESET_YEARS = {"y1": 1, "y3": 3, "y5": 5}


def targets(blocks):
    """기간을 넣을 자리. compare는 left, right 둘 다."""
    out = []
    for b in blocks:
        if b.get("negate"):
            continue
        if b.get("type") in HISTORY:
            out.append(b)
        elif b.get("type") == "compare":
            out += [b[side] for side in ("left", "right") if isinstance(b.get(side), dict)]
    return out


def asked(blocks):
    """질문에 기간이 있는 블록이 있는지. 입사 시기(hire_period)의 기간은 이력 기간이 아니라 안 본다.
    "지금 투입 중이 아닌"은 지금만 보는 조건이라, 다른 이력을 어느 기간에서 찾을지는 정하지 않는다."""
    for b in blocks:
        if b.get("type") == "hire_period" or (b.get("negate") and (b.get("period") or {}).get("kind") == "current"):
            continue
        if b.get("period"):
            return True
        if b.get("type") == "compare" and any(isinstance(b.get(s), dict) and b[s].get("period") for s in ("left", "right")):
            return True
    return False


def filterable(result):
    """기간 필터를 못 쓰는 이유. 참여 조건이 없으면 no_history, 질문에 기간이 있으면 asked_period, 대상이면 None."""
    blocks = result.get("blocks") or []
    if not targets(blocks):
        return "no_history"
    if asked(blocks):
        return "asked_period"
    return None


def with_period(result, since, until):
    """기간을 넣은 result 복사본. since, until은 'YYYY-MM-DD'. 둘 다 None이면 그대로 복사만 한다.
    "또는" 묶음 안의 블록도 각각 넣는다."""
    out = copy.deepcopy(result)
    if since is None and until is None:
        return out
    for target in targets(out.get("blocks") or []):
        if not target.get("period"):
            target["period"] = {"kind": "filter", "from": since, "to": until}
    return out


def presets(today):
    """{"all": (None, None), "y1": (from, to), ...}. 기준일 연도 - N년 1월 1일 ~ 기준일 연도 12월 31일.
    화면 recentPeriod(jeve-client graph-filter.ts)와 같은 기준."""
    year = as_date(today).year
    return {"all": (None, None),
            **{key: (f"{year - n}-01-01", f"{year}-12-31") for key, n in PRESET_YEARS.items()}}
