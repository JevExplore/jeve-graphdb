# 조건 블록 JSON 형식

- 작성일: 2026-11-16, 수정: 2026-11-18
- 상태: 합의 완료 (2026-11-16). 8절 결정 확정. fallback 처리는 Text2Cypher 담당과 협의 중
- 관련 이슈: #2 (자연어 질문을 조건 블록으로 분해), 부모 #1
- 흐름: User1 질문 → **질문 분해** (LLM) → **질의 정규화** (코드 매칭) → Cypher 변환

---

## 1. 핵심 규칙

1. **블록 하나 = 이력 한 줄의 조건.** 한 블록 안의 조건은 같은 이력 선(같은 프로젝트 참여)에서 함께 맞아야 한다.
   예: "SKT 프로젝트에서 k8s 쓴 사람"은 참여 블록 하나다. SKT 프로젝트와 k8s를 쓴 프로젝트가 같아야 한다.
2. **블록 여러 개 = 같은 사람에게 모두 해당 (AND).** 블록마다 다른 프로젝트여도 된다.
   예: "SKT 프로젝트를 했고 Redis를 보유한 사람"은 참여 블록 + 기술 보유 블록이다.
   예: "KT 프로젝트에서 PL 해본 사람 중에 오라클 써본 사람"처럼 "중에"로 이어지면 블록 둘이다. 오라클은 KT 프로젝트가 아니어도 된다. (2026-11-16 결정)
   단, `or_group` 번호가 같은 블록끼리는 하나라도 맞으면 된다 (OR). 그 묶음이 다른 블록과 AND로 묶인다 (3절, #142).
3. **값은 원문 표현 + 코드 칸.** 질문 분해는 `text`만 채운다. 질의 정규화가 `codes`, `status`, `method`를 채운다.
4. **오늘 날짜에 따라 바뀌는 값은 그대로 넘긴다.** "최근 3년", "입사 10년 이상"은 날짜로 바꾸지 않는다. Cypher 단계에서 `date()`로 계산한다.
5. **코드 확정은 질의 정규화 안에서 끝낸다.** 사전과 master로 못 찾으면 Jev가 master 후보 중에서 고르고, 기준 확률보다 낮으면 못 찾은 값을 모두 모아 안내하고 끝낸다. 되묻기는 하지 않는다 (2026-12-01). 그래서 Cypher 변환이 받는 값은 모두 `status: confirmed`다.

---

## 2. 전체 모양

```json
{
  "query_id": "q-0001",
  "mode": "new",
  "previous_query_id": null,
  "question": "최근 3년 SKT 프로젝트에서 k8s 쓴 사람 몇 명?",
  "previous_question": null,
  "names": [],
  "blocks": [ ... ],
  "answer_shape": {"type": "count"},
  "fallback": null
}
```

| 칸 | 값 | 뜻 |
|---|---|---|
| `query_id` | 문자열 | 질문 하나의 ID |
| `mode` | `new` / `continue` | 새 검색인지, 이전 검색에 이어서인지 (재질의) |
| `previous_query_id` | 문자열 또는 `null` | `continue`일 때 이어 붙일 이전 질문 |
| `question` | 문자열 | User1 원문 질문 |
| `previous_question` | 문자열 또는 `null` | `continue`일 때 이전 질문. 맥락 참고용이고 조건은 `blocks`가 기준이다 |
| `names` | 값 객체 목록 | fallback 질문에 나온 사람, 고객사, 사업, 프로젝트 이름 (6절). fallback이 아니면 빈 목록 |
| `blocks` | 블록 목록 | 3절 |
| `answer_shape` | 객체 | 5절 |
| `fallback` | `null` 또는 객체 | 6절. 블록으로 표현할 수 없는 질문 |

질문 분해(LLM)는 `mode`, `blocks`, `names`, `answer_shape`, `fallback`만 낸다 (스키마 `schemas/decompose_output.schema.json`). 나머지 칸은 코드가 붙인다. 사내에서만 쓰는 서비스라 이름을 가리지 않고 원문 질문을 그대로 넘긴다 (2026-12-01, #69).

못 찾은 값이 하나라도 있으면 위 결과 대신 end로 끝내고 검색하지 않는다. 바로 끝내지 않고 모든 단계에서 못 찾은 값을 모아 한 번에 안내한다 (2026-12-01, #74). 예: "LG전자 프로젝트에서 몽고 쓴 사람"

```json
{
  "status": "end",
  "message": "고객사 목록에서 'LG전자'에 맞는 회사를 찾지 못해 검색할 수 없어요.\n'몽고'에 맞는 항목이 목록에 없어서 검색할 수 없어요. 다른 표현으로 다시 질문해 주세요.",
  "not_found": [
    {"field": "client", "text": "LG전자", "spans": [{"start": 0, "end": 4}]},
    {"field": "tech", "text": "몽고", "spans": [{"start": 12, "end": 14}]}
  ]
}
```

`spans`는 질문에서 그 표현이 나온 자리다. 원문 질문의 유니코드 코드 포인트 기준이고 0부터 세며 `end`는 포함하지 않는다. 자바스크립트에서는 `Array.from(question).slice(start, end)`로 잘라야 이모지가 앞에 있어도 맞는다. 띄어쓰기, 대소문자만 달라도 찾고, 여러 번 나오면 모두 넣는다. 영문으로 시작하거나 끝나는 표현은 다른 영문 단어 안("Food"의 "Foo")에서는 찾지 않는다. 분해가 표현을 바꿔 적어서 질문에 없거나 표현이 비어 있으면 빈 목록이다.

검색 에이전트는 이 `not_found`를 end 응답에 그대로 넘긴다 (`{"status": "end", "guide": message, "not_found": [...]}`). 프런트가 질문에서 못 찾은 단어를 따로 보여 주는 데 쓴다. 다른 이유로 끝난 end는 빈 목록이다.

---

## 3. 블록 공통 칸

**`min_`, `max_` 칸은 경계를 포함한다 (2026-11-16 결정).** `min_`은 이상, `max_`는 이하다.

- 질문이 "미만", "안 된"이면: 횟수, 개수처럼 정수인 칸은 N-1로 바꾼다 ("3개 미만" → `max_project_count: 2`). 연수(`min_years`, `max_years`)는 그대로 N을 쓴다 ("3년 안 된" → `max_years: 3`). 연수는 날 단위라 경계에 딱 맞는 경우가 거의 없다.
- 질문이 "초과", "넘게"여도 연수는 그대로 N을 쓴다 ("3년 넘게" → `min_years: 3`). 정수 칸은 N+1로 바꾼다 ("3번 넘게" → `min_count: 4`).

```json
{"type": "participation", "negate": false, ...블록별 칸}
```

| 칸 | 값 | 뜻 |
|---|---|---|
| `type` | 4절의 8종 중 하나 | 블록 종류 |
| `negate` | `true` / `false` | NOT. "~하지 않은 사람" |
| `or_group` | 1 이상의 정수 (없으면 생략) | 번호가 같은 블록끼리 OR. "PM이나 자바 해본 사람"처럼 종류가 다른 조건을 "또는"으로 묶을 때 쓴다 |

`or_group` 규칙 (#142)

- 예: "SKT 해본 사람 중에 PM이나 자바 해본 사람" → SKT(번호 없음), PM(`or_group: 1`), 자바(`or_group: 1`) → SKT AND (PM OR 자바)
- 번호가 같은 블록이 하나뿐이면 묶을 게 없어 AND로 본다.
- 같은 종류끼리 "또는"("SKT나 KT")은 지금처럼 한 블록 안 `match: any`로 쓴다.
- `top_n`, `group_count`, `aggregate`에는 쓰지 않는다. 재는 대상 블록(맨 앞 블록)이 묶음에 들면 다른 쪽으로 답한 사람도 그 블록 기준으로 재게 되어 Cypher 변환이 막는다. 이런 질문은 Text2Cypher로 보낸다.
- 화면 위쪽 `context`(고객사, 사업, 기간)는 묶음 밖 블록만 본다.

### 값 객체

블록 안에서 코드로 바꿔야 하는 표현은 모두 이 모양이다. 질문 분해 출력에서 사람은 `text` 문자열만 쓴다 (`"person": "홍길동"`). 사업과 프로젝트는 `project` 칸 하나에 `{"text": "VEKTA 2차", "conditions": "2차"}`만 쓴다. 질의 정규화가 이 모양으로 펼치고, 사업과 프로젝트는 master로 찾은 쪽 칸(`program`, `project`)에 넣는다 (#70).

```json
{"text": "SKT", "codes": ["C0001"], "status": "confirmed", "method": "abbr"}
```

| 칸 | 값 | 뜻 |
|---|---|---|
| `text` | 문자열 | 찾을 때 쓴 표현. 분해는 이름 뒤의 "님", "씨", "사업", "프로젝트"를 떼서 넘기지만, 붙여 오면 매칭이 받은 글자로 먼저 찾고 없을 때만 끝에서 하나씩 뗀다. "KEPLA 사업 2차"처럼 가운데 낀 말은 찾을 때만 떼고 text에는 남겨서, 질문 속 위치(`spans`)를 찾을 수 있다 (#80) |
| `conditions` | 문자열 | 사업, 프로젝트만. 그 사업 안에서 범위를 좁히는 말을 질문에서 떼어 낸 그대로 ("2차", "1~2차", "22년", "처음 구축"). 없으면 칸을 뺀다. 연도는 `period`에도 들어간다 |
| `codes` | 코드 목록 | 확정된 코드. 역할 묶음("관리 역할")처럼 여러 코드로 펼쳐질 수 있어 목록이다 |
| `status` | `pending` / `confirmed` / `not_found` | 사전에 없는 기술, 역할, 도메인, 고객사는 Jev 판정 전까지 `pending`. `not_found`는 목록에서 못 찾은 이름(사람, 사업, 프로젝트), 사전이 정할 수 없다고 한 역할, Jev도 정하지 못한 값이다. 모아서 안내하고 끝낸다 (2절). 다음 단계로 넘길 때는 모두 `confirmed` |
| `method` | `name` / `full_name` / `ko_name` / `display_name` / `abbr` / `dictionary` / `loose` / `version` / `suffix` / `jev` / `all_candidates` / `given_name` / `group` | 어떻게 확정했는지. `group`은 역할 묶음 이름("관리 역할")이라 소속 역할을 모두 넣었거나, 이름에 그 말이 들어간 도메인을 모두 넣은("금융" → 제1금융, 제2금융) 값이다. `given_name`은 성 없이 이름만("서연님", "민수") 받아 그 글자로 끝나는 이름에서 찾은 사람이다. `all_candidates`는 후보가 여럿인 이름(동명이인)에 후보를 모두 넣은 값이다. master에서 찾으면 일치한 칸 이름("SKT" → `abbr`). 나머지는 jeve-jev 정규화 코드의 방법 이름과 맞춘다 |

### 값 목록

값이 여러 개일 수 있는 칸은 이 모양이다. 질문 분해 출력에서는 `values` 대신 `texts`에 문자열만 쓴다 (`{"match": "all", "texts": ["AWS", "Redis"]}`).

```json
{"match": "all", "values": [값 객체, 값 객체]}
```

- `match: all` 모두 (AND). "Java와 Spring 둘 다"
- `match: any` 하나라도 (OR). "Java나 Kotlin"

고객사 칸에 고객사 목록에 없는 도메인 이름이 오면 ("제1금융 프로젝트"), 질의 정규화가 도메인 칸으로 옮긴다 (2026-11-25).

"SKT나 제1금융 프로젝트"처럼 고객사와 "또는"으로 묶였으면 옮긴 뒤 "그리고"가 된다 (드물어서 둔다). 도메인은 이름에 그 말이 들어간 도메인을 모두 넣고("금융" → 제1금융, 제2금융), 없으면("은행") Jev 판정으로 가서 못 정하면 안내하고 끝낸다. 이렇게 찾은 도메인은 `notes`로 알린다 (#130).

고객사 칸에 사업, 프로젝트 이름이 오면 ("SOFA 프로젝트") 찾은 칸으로 옮긴다. 사업, 프로젝트 칸은 값이 하나라 이미 차 있으면 같은 블록을 하나 더 만든다 ("SOFA랑 KEPLA 둘 다"). "SKT나 SOFA", "SOFA나 KEPLA"처럼 "또는"으로 묶인 값을 옮기면 "그리고"가 되므로, 이때는 안내하고 끝낸다 (2026-12-01, #69).

어느 목록에도 없는 고객사("SK텔래콤", "유플")는 Jev로 한 번 더 찾고, 찾으면 `notes`로 알린다. 예: "'유플'에 맞는 고객사를 찾았어요: LG유플러스" (#71).

분해의 `project` 칸은 프로젝트 → 사업 → 고객사 순으로 찾는다. 전 단계 참여 블록만 사업부터 찾는다 (#70). 사업 이름과 같은 프로젝트 17개(소속 프로젝트가 하나뿐인 사업)는 프로젝트로 잡히는데, 검색 결과는 같다.

참여 블록의 사업·프로젝트는 Jev로 한 번 더 정한다 (#76, `query_normalization/projects.py`). master에서 프로젝트로 찾았으면 그대로 둔다.

- master에서 사업으로 찾았으면 J2부터: 사업 전체를 말한 건지 noul로 묻고, 아니면 소속 프로젝트마다 noul(J3)로 묻는다. `conditions`("2차", "22년")는 여기서 쓴다
- master에 없으면 J1부터: 질의("고객사명 표현")를 임베딩해 Neo4j `project_vector` 색인(프로젝트 1,064개 + 사업 51개, #135)에서 가까운 순위로 보기를 만들어 choice로 고른다. 보기는 사업(질의 고객사의 사업 + 프로젝트 상위 20개 안의 소속 프로젝트가 속한 사업 + 사업·프로젝트 상위 20개 안의 사업)과 사업 밖 프로젝트 상위 20개다. 사업을 고르면 J2로 간다
  - 색인이 없거나 비어 있으면 J1을 건너뛰고 `not_found`로 둔다. 조회 시간 초과는 다른 조회처럼 오류로 끝난다
- 기준은 모두 0.5. 사업 전체면(J3가 소속을 모두 골라도) `program`, 일부나 단일 프로젝트면 `project` 칸(코드 여러 개)에 넣는다. 못 정하면 `not_found`로 남겨 모아서 안내한다
- 사업은 찾았지만 맞는 소속 프로젝트가 없으면 `program` 칸에 사업 코드를 둔 채 `not_found`다. 안내는 사업 이름을 넣어 따로 한다. 예: "2030년 KEPLA 참여자" → "SK하이닉스 KEPLA 수요 공급 계획 고도화 사업에 '2030년'에 맞는 프로젝트가 없어서 검색할 수 없어요." `not_found` 항목 모양(`field`, `text`, `spans`)은 같다
- Jev로 정한 사업·프로젝트는 `notes`로 알린다. 예: "'KEPLA', '22년'에 맞는 프로젝트를 찾았어요: SK하이닉스 KEPLA 수요 공급 계획 고도화 1차". 프로젝트가 4개 이상이면 이름은 3개만 쓰고 "외 N개"로 줄인다. master에서 바로 찾고 사업 전체로 정한 값은 알리지 않는다

### 기간

```json
{"kind": "recent_years", "value": 3}
{"kind": "range", "from": "2020-01-01", "to": "2023-12-31"}
{"kind": "current"}
```

- `range`의 `from`, `to`는 하나만 있어도 된다 ("2020년 이후").
- 참여 기간이 이 기간과 하루라도 겹치면 맞는 것으로 본다.
- `current`는 기준일에 진행 중인 참여다 ("지금 진행 중인 프로젝트 참여자"). 시작일 ≤ 기준일 < 종료일이고, 기준일은 그래프 `Meta.base_date`다. 종료일이 없는 줄은 진행 중으로 본다. 다른 칸은 없다 (#99)
- `current`는 사내 참여(`participation`) 블록에서만 쓴다. 입사 전 이력(`pre_hire`), 입사 시기(`hire_period`)에서는 블록 검사에서 막는다

---

## 4. 블록 8종

질문에 없는 칸은 뺀다 (없는 칸은 `null`과 같다). 모든 칸이 선택이지만, 블록마다 최소 하나는 있어야 한다.

### 4-1. `participation` 참여 (사내 이력)

그래프: `(Person)-[:PARTICIPATED_IN]->(Project)`, 프로젝트의 고객사, 도메인, 사업

| 칸 | 모양 | 예 |
|---|---|---|
| `project` | 값 객체 | "차세대 정보계 구축" (master에서 프로젝트로 찾음) |
| `program` | 값 객체 | "SOFA" (master에서 사업으로 찾음) |
| `client` | 값 목록 | "SKT" |
| `domain` | 값 목록 | "공공" |
| `role` | 값 목록 | "PM" |
| `tech` | 값 목록 | "k8s" (그 프로젝트에서 쓴 기술) |
| `period` | 기간 | "최근 3년" |
| `min_count` | 숫자 | "3번 이상" → 3. 조건에 맞는 서로 다른 프로젝트가 몇 개 이상. 입사 전 이력 포함 |
| `min_years`, `max_years` | 숫자 | "자바 최소 5년" → `tech: Java`, `min_years: 5`. 조건에 맞는 이력의 기간 합 |

대상 없이 역할만 있어도 된다. 예: "PM 해 본 사람"은 `role`만 있다.

`min_years`, `max_years`, `min_count` 계산 기준 (2026-11-16 결정, `min_count`는 2026-11-23):

- **실제 달력 기간으로 센다.** 프로젝트 수와는 별개다. 같은 기간에 조건에 맞는 프로젝트 두 개를 했으면 그 기간은 한 번만 센다 (기간을 합집합으로 합친 뒤 날수를 센다).
- **입사 전 이력을 포함한다.** `PARTICIPATED_IN`과 `PRE_HIRE_SERVED` 선 모두에서 조건(`client`, `domain`, `role`, `tech`)에 맞는 행의 기간을 합친다. `project`, `program` 조건이 있으면 입사 전 행은 맞을 수 없다 (사내 프로젝트가 아니므로).
- 1년은 365일로 본다. (합의 필요 시 조정)

### 4-2. `has_skill` 기술 보유

그래프: `(Person)-[:HAS_SKILL]->(Skill)`

| 칸 | 모양 | 예 |
|---|---|---|
| `tech` | 값 목록 | "Redis" |
| `min_proficiency` | `상` / `중` / `하` | "Redis 잘하는" → `중` (8절) |
| `max_proficiency` | `상` / `중` / `하` | "Redis 조금 해 본" → `하` |
| `min_project_count` | 숫자 | "Redis를 5개 프로젝트 이상 쓴" → 5 |
| `max_project_count` | 숫자 | "Redis를 2개 프로젝트 이하로 쓴" → 2 |

"프로젝트에서 쓴 기술"은 참여 블록의 `tech`, "보유한 기술"은 이 블록이다.

숙련도 기준 (팀 결정 2026-11-11): 그 기술을 쓴 서로 다른 프로젝트 수로 매긴다. 본인 신고 숙련도는 쓰지 않는다.

| 숙련도 | 프로젝트 수 | 보유 선 3,277개 중 |
|---|---|---|
| 상 | 7개 이상 | 261 (8%) |
| 중 | 3~6개 | 1,081 (33%) |
| 하 | 0~2개 (본인 목록에만 있고 프로젝트에 안 나온 기술은 0개) | 1,935 (59%) |

- 출처: `skeleton/README.md`, `팀 공유 데이터 안내.md`, jeve-jev `normalizer/constants.py`의 `PROFICIENCY_LEVELS`
- 그래프 `HAS_SKILL`에 `proficiency`, `proficiency_rank` (상 3, 중 2, 하 1), `project_count`가 있다.
- "하 이상"은 보유 전체와 같아서 조건으로 쓰지 않는다.

### 4-3. `worked_with` 함께 일함

그래프: `(Person)-[:WORKED_WITH]-(Person)`

| 칸 | 모양 | 예 |
|---|---|---|
| `person` | 값 객체 | "김민수" → 사람 코드 |
| `project`, `program`, `client`, `domain`, `tech` | 참여 블록과 같음 | "하이닉스에서 같이 일한", "자바 프로젝트 같이 한". 같이 한 프로젝트 중 하나가 모두 맞아야 하고, 기술은 찾는 사람이 그 프로젝트에서 쓴 것이다 |
| `min_shared_projects` | 숫자 | "2번 이상 같이 한". 위 칸이 있으면 거기 맞는 프로젝트만 센다 |

"같이 일한 사람 중에 하이닉스 해본"처럼 따로 쌓은 경험이면 참여 블록을 나눈다. `shared_project_count` 순위도 위 칸에 맞는 프로젝트만 센다.

동명이인이면 후보를 모두 넣는다 (`method: all_candidates`).

### 4-4. `program_all_stages` 전 단계 참여

그래프: `(Project)-[:IN_PROGRAM]->(Program)`의 모든 프로젝트

| 칸 | 모양 | 예 |
|---|---|---|
| `program` | 값 객체 | "KEPLA 사업 처음부터 끝까지 한 사람". 분해 출력에서는 `project` 칸에 적는다 |

### 4-5. `pre_hire` 입사 전 수행

그래프: `(Person)-[:PRE_HIRE_SERVED]->(Client)`

| 칸 | 모양 | 예 |
|---|---|---|
| `client` | 값 목록 | "입사 전에 삼성전자 일 해 본" |
| `domain` | 값 목록 | |
| `role` | 값 목록 | |
| `tech` | 값 목록 | |
| `period` | 기간 | |

### 4-6. `person` 사람

그래프: Person `name`

| 칸 | 모양 | 예 |
|---|---|---|
| `person` | 값 객체 | "김민수 이력 보여 줘" |

### 4-7. `hire_period` 입사 시기

그래프: Person `ax_start_year` (입사일), `start_year` (경력 시작일)

| 칸 | 모양 | 예 |
|---|---|---|
| `basis` | `hire` / `career` | 입사일 기준인지 경력 시작 기준인지. "경력 N년", "연차 N년"은 `career` (총 경력) |
| `period` | 기간 (`kind: range`) | "2020년 이후 입사" |
| `min_years`, `max_years` | 숫자 | "입사 10년 이상" → `min_years: 10` |

### 4-8. `compare` 두 경험 비교

그래프: 참여 블록(4-1)의 기간 합, 프로젝트 수와 같은 이력 (입사 전 포함)

| 칸 | 모양 | 예 |
|---|---|---|
| `left`, `right` | 참여 조건 | "자바보다 파이썬을 더 오래" → `left` 파이썬, `right` 자바 |
| `metric` | `days` / `count` | "더 오래"는 `days`, "더 많이"는 `count` |

```json
{"type": "compare", "negate": false, "metric": "days",
 "left":  {"tech": {"match": "all", "values": [값 객체]}},
 "right": {"tech": {"match": "all", "values": [값 객체]}}}
```

- `left`가 `right`보다 큰 사람이다 (같으면 빠진다). `right` 경험이 없으면 0으로 계산해서 포함한다
- `left`, `right`에는 참여 블록의 `project`, `program`, `client`, `domain`, `role`, `tech`, `period` 칸만 온다
- `days`는 `min_years`, `count`는 `min_count`와 같은 기준으로 센다
- `left`, `right`는 한 칸 이상 있어야 한다. 비어 있으면 이력 전체를 비교하게 되어 Cypher 변환이 멈춘다
- `top_n`, `group_count`, `aggregate`가 재는 대상이 되지 않는다. 잴 경험은 참여 블록으로 맨 앞에 둔다 ("파이썬 제일 오래 한 3명")
- 근거 그래프에는 `left`, `right` 이력을 둘 다 그린다. 화면 위쪽 고객사·사업·기간 표시는 `left`만 본다 (`right` 이력은 없을 수 있음)
- "강수정보다 Java 경력이 긴"처럼 사람끼리 비교하거나 "만큼", "2배"처럼 크다·작다가 아닌 비교는 `fallback: COMPARE`다

---

## 5. 답 모양 `answer_shape`

블록은 누구를 고를지(`MATCH`, `WHERE`), 답 모양은 무엇을 보여 줄지(`RETURN`)다. 질의 정규화는 손대지 않고 그대로 넘긴다.

| `type` | 추가 칸 | 질문 예 |
|---|---|---|
| `find` | 없음 | "누구야?" |
| `count` | 없음 | "몇 명?" |
| `group_count` | `by`: `role` / `client` / `domain` / `tech` / `program` | "역할별로 몇 명?" |
| `top_n` | `n`, `by`: `project_count` / `days` / `shared_project_count` | "가장 많이 한 3명" |
| `aggregate` | `func`: `avg` / `sum`, `field`: `days` | "평균 참여 기간" |

`top_n`에서 질문에 순서 기준이 없으면 ("레디스 잘하는 사람 3명만") `by: project_count` (그 기술을 쓴 프로젝트 수가 많은 순)를 쓴다. 숙련도를 매기는 기준과 같아서다. `project_count`가 같으면 그 기술을 가장 최근에 쓴 사람이 앞이다 (Cypher 변환에서 `ORDER BY`에 둘째 기준으로 넣는다).

재는 대상 (2026-11-23 결정, Cypher 변환 담당 합의):

- `top_n`, `group_count`, `aggregate`는 맨 앞 블록의 이력을 잰다. 질문 분해는 재는 대상 블록을 맨 앞에 두고, 그 블록에는 `negate`를 두지 않는다.
- 그 밖의 답 모양에서 블록은 질문에 나온 순서대로 둔다.
- `shared_project_count`는 `worked_with` 블록의 사람과 같이 한 프로젝트 수다. `negate`가 아닌 `worked_with` 블록이 없으면 `fallback: AGG`로 넘긴다.
- 입사 전 이력은 모든 계산(기간, 사람 수, 프로젝트 수)에 포함한다. `by: program`은 사내 이력만 센다 (입사 전 이력에는 사업이 없다).
- 그래서 재는 기준이 참여 블록이면 그 블록은 입사 전 이력만 있어도 맞는다 (#150). "HP-UX 제일 오래 한 3명"에 입사 전에만 HP-UX를 쓴 사람도 든다. 일반 검색(`find`, `count`)의 참여 블록은 지금처럼 사내 이력이 있어야 맞는다. `by: shared_project_count` 순위도 같다. 재는 건 `worked_with` 선이고 참여 블록은 거르기만 한다

재는 대상을 고르는 기준 (2026-11-25 검색 파트 결정, Cypher 변환 담당에 공유 예정):

- 질문에 재는 대상이 없으면 재는 말의 동사와 짝이 맞는 조건을 대상으로 본다. 짝을 정할 수 없으면 재는 말에 가장 가까운 조건이다. 예: "SKT 해 본 사람 중 Redis 잘하는 사람, 오래 한 순 3명"은 "오래 한"이 "해 본"과 짝이라 SKT 블록이 맨 앞이다 ("잘하는"은 숙련도라 짝이 아니다). 평가에서 모델이 4번 모두 이렇게 읽어서 "가장 가까운 조건"에서 바꿨다.
- `group_count`는 `by`에 적은 칸을 가질 수 있는 블록을 잰다. 예: `by: role`이면 `participation`이나 `pre_hire` 블록.

---

## 6. 블록에 맞지 않는 질문 `fallback`

```json
"fallback": {"reason": "PATH"}
```

| `reason` | 뜻 | 예 |
|---|---|---|
| `ORDER` | 순서, 연속 | "SOFA 끝나고 바로 KEPLA" |
| `COMPARE` | 사람끼리 비교, `compare` 블록(4-8)으로 못 나타내는 비교 | "A와 B 중 누가 더", "2배 이상 오래" |
| `AGG` | 답 모양으로 못 하는 계산 | "역할별 참여 기간 중앙값", "평균 프로젝트 수" (기간이 아닌 평균·합계), 상대 없는 "같이 한 프로젝트가 많은 3명" (5절) |
| `PATH` | 여러 단계 연결 | "정우성이랑 일한 사람들이 같이 일했던 사람" |
| `OTHER` | 사람이 아닌 것을 묻는 질문 | "인원이 제일 많은 프로젝트" |
| `NO_DATA` | 데이터에 없는 정보가 조건 | "서울 사는 개발자" → `missing: ["거주지"]` |

`fallback`이 있으면 Text2Cypher로 넘긴다. 이때 `blocks`에는 알아낸 만큼 채우고 정규화까지 마친다. Text2Cypher는 그 코드를 쓰고, 원문 질문(`question`, 재질의면 `previous_question`도)과 블록의 코드를 보고 블록에 못 담은 조건만 만든다 (2절). 프롬프트는 Cypher 변환 담당이 만든다.

fallback 질문은 `names`에 질문에 나온 사람, 고객사, 사업, 프로젝트 이름을 블록에 넣었든 아니든 모두 담는다 (#91). "강수정보다 Java 경력이 긴 사람"의 강수정(비교 기준), "KEPLA 4차 팀원들이랑 일해 본 사람"의 KEPLA 4차(출발점)는 답의 조건이 아니라 넣을 블록이 없어서, `names`로만 코드를 넘긴다. 어떻게 쓸지는 Text2Cypher가 질문을 보고 정한다.

```json
"names": [{"field": "person", "text": "강수정", "codes": ["V0038"], "status": "confirmed", "method": "name"}]
```

- `field`는 `person`, `client`, `program`, `project`. 칸 뒤 값은 3절 값 객체와 같고 사업·프로젝트는 `conditions`도 붙는다
- 이어지는 질문에서 fallback이 이어지면 이전 `names`를 그대로 두고 바꾸거나 뺀 이름만 고친다. "강수정보다 Java 경력이 긴 사람" 다음 "그중에 몇 명이야?"에도 강수정이 남는다
- 블록 값과 똑같이 매칭, Jev, 프로젝트 판정을 거친다. 블록에 같은 표현·범위의 사업·프로젝트가 하나 있으면 따로 판정하지 않고 그 블록 값을 그대로 쓴다 (블록은 고객사를 보고 정하므로 같은 이름이 다른 범위로 갈리지 않게). 못 찾은 이름이 있으면 end로 끝나서 ready에는 코드를 찾은 이름만 온다. 동명이인은 후보를 모두 넣는다 (`all_candidates`)
- 질문에 나온 순서로 둔다. Text2Cypher가 `$person1`, `$person2`처럼 순서대로 번호를 붙인다

질문에 나온 master·사전 이름(사람, 고객사, 사업, 프로젝트, 기술)이 분해 결과에 없으면, 빠진 이름을 알려 주며 한 번 더 나누고 그래도 없으면 "질문에 나온 'SKT' 조건을 반영하지 못했어요." 안내로 끝낸다 (#91). fallback이 아닌 질문은 `blocks`만, fallback 질문은 `blocks`와 `names`를 본다. 값 표현 하나에 이름이 둘 이상 섞여 오면("Java와 Python") 코드로만 본다. 이어지는 질문에서 앞 질문에 있던 이름은 다른 표기여도 안 본다 ("SKT" 다음 "SK텔레콤 말고 KT로").

`NO_DATA`는 Text2Cypher로 넘기지 않는다. 검색해도 찾을 수 없어서다. `blocks`는 비우고, `missing`에 없는 정보 이름을 담아 User1에게 바로 안내한다: "거주지 정보는 데이터에 없어요. 프로젝트 이력, 고객사, 역할, 기술, 입사일로 찾을 수 있어요." 자격증은 곧 데이터에 추가될 예정이라, 추가되면 블록으로 옮긴다.

---

## 7. 예시

### 7-1. 블록 하나 + 세기

"최근 3년 SKT 프로젝트에서 k8s 쓴 사람 몇 명?"

분해 직후 (LLM 출력):

```json
{
  "mode": "new",
  "blocks": [
    {"type": "participation", "negate": false,
     "client": {"match": "any", "texts": ["SKT"]},
     "tech": {"match": "all", "texts": ["k8s"]},
     "period": {"kind": "recent_years", "value": 3}}
  ],
  "answer_shape": {"type": "count"},
  "fallback": null
}
```

질의 정규화 뒤 (`texts`가 값 객체로 펼쳐진 칸만):

```json
"client": {"match": "any", "values": [{"text": "SKT", "codes": ["C0001"], "status": "confirmed", "method": "abbr"}]},
"tech":   {"match": "all", "values": [{"text": "k8s", "codes": ["S0116"], "status": "confirmed", "method": "dictionary"}]}
```

### 7-2. 블록 둘 + NOT

"SOFA 사업에 참여했고 Redis는 보유하지 않은 사람"

```json
"blocks": [
  {"type": "participation", "negate": false, "project": {"text": "SOFA"}},
  {"type": "has_skill", "negate": true, "tech": {"match": "all", "texts": ["Redis"]}}
],
"answer_shape": {"type": "find"}
```

### 7-3. 재질의

이전 질문 7-1 뒤에 "그중에 PM만"

```json
{
  "query_id": "q-0002",
  "mode": "continue",
  "previous_query_id": "q-0001",
  "question": "그중에 PM만",
  "previous_question": "최근 3년 SKT 프로젝트에서 k8s 쓴 사람 몇 명?",
  "blocks": [ 7-1의 참여 블록에 "role": {"match": "any", "texts": ["PM"]} 추가 ],
  "answer_shape": {"type": "count"},
  "fallback": null
}
```

`continue`면 이전 블록을 고친 결과 전체를 다시 보낸다. 바뀐 부분만 보내지 않는다.

---

## 8. 결정과 합의할 것

| 항목 | 제안 | 상태 |
|---|---|---|
| 블록 안 = 같은 이력 선, 블록끼리 = 같은 사람 | 1절 그대로 | 확정 (2026-11-16) |
| 종류가 다른 조건의 "또는" | 블록에 `or_group` 번호를 붙여 같은 번호끼리 OR (3절). 순위, 항목별 세기, 계산 질문은 Text2Cypher | 확정 (2026-12-04, #141, #142) |
| 되묻기 | 하지 않는다. 후보가 여럿인 이름은 모두 넣고, Jev가 못 정한 값은 안내하고 끝낸다. Cypher 변환은 `confirmed` 값만 받는다 (1절 5) | 확정 (2026-11-16), 되묻기 제거 (2026-12-01) |
| 기간 겹침 기준 | 하루라도 겹치면 맞음 | 확정 (2026-11-16) |
| "잘하는"의 숙련도 기준 | `중` 이상 (3개 이상, 보유 선의 41%). `상`만(7개 이상, 8%)이면 결과가 0명인 질문이 늘 수 있다 | 확정 (2026-11-16), 팀 확인 (2026-11-19, 우선 적용) |
| "조금 해 본", "경험 적은"의 기준 | `하`만 (`max_proficiency: 하`, 0~2개) | 확정 (2026-11-16), **팀 확인용 공유** |
| `fallback`일 때 `blocks` | 알아낸 만큼 채움. 질의 정규화로 확정한 코드를 Text2Cypher가 그대로 쓰고, 블록에 못 담은 조건(순서 등)만 만든다. 코드 확정은 질의 정규화에서 끝낸 뒤 넘긴다 | 확정 (2026-11-16), Cypher 변환 담당 확인 완료 |
| 칸 이름 | 영어 snake_case (normalized 데이터, 그래프 속성, jeve-jev 코드와 같은 모양) | 확정 (2026-11-16) |
| `top_n` 순서 기준이 없을 때 | 그 기술을 쓴 프로젝트 수가 많은 순. 같으면 최근에 쓴 사람이 앞 (5절) | 확정 (2026-11-18) |
| "연차"의 기준 | 총 경력 (`basis: career`). "~제외", "~빼고"는 `negate: true` | 확정 (2026-11-18) |
| 연결선과 노드 이름 | 로컬 적재 기준 (`graph_load_standard.md`: `PARTICIPATED_IN`, `Skill`, `FOR_CLIENT`, `IN_PROGRAM`) | 확정 (2026-11-18) |
| 데이터에 없는 정보 | `fallback: NO_DATA` + `missing`. Text2Cypher로 넘기지 않고 User1에게 안내 (6절) | 확정 (2026-11-17) |
| 재질의 | 이전 조건과 합치는 일은 질문 분해(우리 쪽)에서 끝내고, 고친 결과 전체를 다시 보낸다. Cypher 변환은 새 질문과 똑같이 처리한다 | 확정 (2026-11-16) |
| Text2Cypher 입력 | 원문 질문, 재질의면 이전 질문, `blocks`. 조건은 `blocks` 기준, 이전 질문은 맥락 참고용. 프롬프트는 Cypher 변환 담당이 만든다 (6절) | 확정 (2026-11-20), 마스킹 제거로 원문 질문으로 바꿈 (2026-12-01, Cypher 변환 담당에 요청 예정) |
| ORDER | 블록으로 넘긴다. `participation` 블록끼리, 앞 블록과 뒤 블록 모두 `negate`가 없을 때만이고 나머지는 `fallback: ORDER` | 합의 (2026-11-20), 적용 전. 지금은 `fallback` |
| COMPARE | 두 경험 비교는 `compare` 블록, 나머지 비교는 `fallback: COMPARE` (4-8) | 합의 (2026-11-20), 적용 (2026-12-03, #129) |
| COMPARE 기준 | `days`는 `min_years`와 같은 기준 (겹친 기간은 한 번, 입사 전 이력 포함), `count`는 서로 다른 프로젝트 수 (입사 전 이력 포함) | 합의 (2026-11-20), `count`는 2026-11-23 변경, 적용 (#129) |
| 재는 대상 블록 | 맨 앞 블록. 상대 없는 `shared_project_count`는 `fallback: AGG` (5절) | 확정 (2026-11-23), Cypher 변환 담당 합의 |
| 재는 대상을 고르는 기준 | 대상이 없으면 재는 말의 동사와 짝인 조건, 짝이 없으면 가장 가까운 조건. `group_count`는 `by` 칸을 가진 블록 (5절) | 검색 파트 결정 (2026-11-25), **공유 예정** |
| 입사 전 이력 | 기간, 사람 수, 프로젝트 수, 숙련도 모두 포함. `by: program`만 사내 이력 (5절) | 확정 (2026-11-23), Cypher 변환 담당 합의 |
