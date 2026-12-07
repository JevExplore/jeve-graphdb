# 검색 방식 비교 질문셋

우리 검색(질의 정규화 + 그래프)과 현업 검색 방식(Hybrid RAG, `jeve-rag`)을 같은 질문 파일로 비교하기 위한 질문셋 기준. 질문셋은 `tests/search_compare_cases.json`, 비교 실행은 JevExplore/jeve-jev#83, 이 작업은 #171.

`tests/text2cypher_cases.json`(#16)은 Text2Cypher 단위 평가용으로 그대로 둔다. 그 파일은 입력이 조건 블록이라 원문만 받는 RAG에는 맞지 않고, 30개 전부 블록으로 못 담는 질문이라 비교에 쓰면 우리가 가장 약한 경로끼리만 비교하게 된다.

## 1. 커버리지

검색이 갈라지는 지점(`docs/condition_block_format.md`)을 단계별 칸으로 나누고, 칸마다 질문을 최대 2개 둔다. 질문의 `covers` 첫 태그가 그 질문의 칸이다. 뒤 태그는 같이 걸리는 조건이다.

| 단계 | 보는 것 | 칸 (`covers` 태그) |
|---|---|---|
| L1 조건 하나 | 조건 하나로 사람 찾기 | `participation.client`, `participation.project`, `participation.program`, `has_skill.tech`, `participation.role`, `participation.domain`, `hire_period`, `pre_hire` |
| L2 블록 안 조합 | 한 블록 안에서 조건 여러 개 | `participation.client`+다른 칸, `match.all`, `match.any`, `period.year`, `period.current` |
| L3 블록끼리 조합 | 서로 다른 조건 묶기 | `blocks.and`, `negate`, `or_group`, `worked_with`, `worked_with.scope`, `program_all_stages`, `compare` |
| L4 답 모양 | 같은 조건에 다른 답 | `answer.count`, `answer.top_n` |
| L5 이름 해석 | 질문 속 표현을 실제 대상으로 맞추기 | `name.abbr`(약칭), `name.alias`(다른 표기), `name.typo`(띄어쓰기, 오타), `name.vector`(master에 없는 프로젝트 표현) |
| L6 블록 밖 | Text2Cypher로 넘어가는 질문 | `fallback.PATH`, `fallback.ORDER`, `fallback.COMPARE`, `fallback.AGG` |
| L7 원천에만 있는 정보 | 그래프에 싣지 않은 원천 정보 | `raw.certificate`(자격증), `raw.award`(포상), `raw.activity`(사내외 활동), `raw.job_profile`(직무, 등급), `raw.team`(지금 소속 팀), `raw.work_detail`(프로젝트 업무 내용) |

- L2의 첫 칸은 L1 태그를 다시 쓴다. 칸 이름은 `participation.client`지만 같이 붙은 `participation.tech`, `participation.role`이 이 단계에서 보는 것이다
- L6은 `text2cypher_cases.json`에서 사람이 답이고 정답이 60명 이하인 케이스를 골라 옮긴다. `source`에 원래 id를 적는다
- L7은 RAG만 답할 수 있는 질문이다. 원천 프로필의 `certifications`, `awards`, `expert_activities`, `job_profile`, `career_history`, `project[].achievement`는 그래프에 싣지 않는다. 우리 검색은 이런 조건을 `NO_DATA`로 안내하고 끝난다 (`prompts/decompose_system.md`)
- 모든 질문은 정답이 1~60명이 되게 골랐다. 0명이면 비교가 안 되고, 60명을 넘으면 RAG 후보 상한에 걸린다

## 2. 넣지 않는 것

| 빼는 것 | 이유 |
|---|---|
| 재질의 ("그중에", "7년으로 올려서") | RAG는 질문 하나씩만 받는다 |
| `group_count`, `aggregate` | 답이 사람 목록이 아니라 같은 채점기로 못 잰다 |
| 답이 고객사, 프로젝트, 기술인 질문 (T11, T14~T16, T27~T30) | RAG는 사람만 돌려준다 |
| 정답이 60명을 넘는 질문 (T01, T03, T04, T06, T13, T23) | RAG가 후보를 60명까지만 판단해서 재현율이 처음부터 막힌다 |

## 3. 케이스 형식

```json
{"id": "S17", "level": "L2", "covers": ["participation.client", "participation.tech"], "side": "both",
 "answer_shape": "find", "question": "SKT 프로젝트에서 Kafka 써 본 사람",
 "interpretation": "고객사 SKT 프로젝트 참여 중 그 참여에 Kafka를 쓴 사람", "source": null,
 "expected": {"ids": ["V0025", ...], "names": ["김상철", ...], "evidence": {"V0025": ["V0025-004", "V0025-016"], ...}}}
```

| 칸 | 값 |
|---|---|
| `id` | `S01`부터. 채점은 id로만 한다 |
| `level`, `covers` | 1절 단계와 태그 |
| `side` | `both` 둘 다 답할 수 있음, `graph` 그래프 구조나 계산이 필요해 우리 쪽이 유리, `rag` 그래프에 없는 정보라 RAG만 답할 수 있음 |
| `answer_shape` | `find`, `count`, `top_n` |
| `question` | 두 방식에 똑같이 넣는 원문 |
| `interpretation` | 정답을 뽑은 해석. 기준일, 본인 포함 여부, 기간 계산 같은 애매한 점을 여기서 정한다 |
| `source` | 다른 케이스 파일에서 옮겼으면 원래 id (`T02`), 아니면 `null` |
| `note` | 확인할 것이 남았을 때만 |
| `expected.ids` | 정답 사람 ID (`V0001`). `top_n`은 순위 순서, 나머지는 ID 순 |
| `expected.names` | `ids`와 같은 순서의 이름. 동명이인도 사람 수만큼 둔다 (4절 이름 채점) |
| `expected.count` | `count` 질문의 정답 숫자 |
| `expected.n` | `top_n` 질문의 n |
| `expected.evidence` | 사람별 근거. 원천 행 ID(`V0005-006`) 또는 사람 속성으로 맞은 칸 이름(`held_tech`, `ax_start_year`, `certifications`, `awards`, `expert_activities`, `job_profile`, `career_history`). L6은 비어 있다 |

파일 위의 `data_version`, `as_of`는 정답을 뽑은 데이터와 기준일(2026-12-01, 그래프 `Meta.base_date`)이다. 그래프 쪽 검토 대기 카드 수도 결과 표에 같이 적는다.

## 4. 채점

#83 실행기는 두 방식 결과를 같은 모양(질문 id, 사람 ID 목록, 근거 행, 걸린 시간, LLM 호출 수, 토큰)으로 받는다.

| 답 모양 | 채점 |
|---|---|
| `find` | 사람 ID 집합으로 정밀도, 재현율, F1 |
| `count` | 숫자 일치, 사람 목록은 `find`와 같이 |
| `top_n` | 순서까지 일치, 순서 무시한 겹침도 같이 기록 |

- 채점은 사람 ID로 한다. 그래프 답은 ID라 그대로 비교한다
- RAG 답은 사람 ID나 근거 행이 있으면 그것으로 사람을 정한다 (행 ID 앞부분 `V0015-003` → V0015)
- 이름만 있으면 정답 ID를 원천 이름표(`person_id` → `person_name`)로 이름 목록으로 바꿔 이름끼리 비교한다. 같은 이름이 정답에 둘이면 목록에도 두 번 두고, 답의 이름 한 줄은 그중 하나하고만 짝짓는다
- 우리 검색이 되묻기(`Ready`)나 `NO_DATA`로 끝나면 빼지 않고 "답 없음"으로 센다
- 근거 일치는 정답 사람마다 `expected.evidence` 행 중 하나라도 돌려줬는지로 본다
- 단계(`level`), `side`별로 따로 집계한다. 전체 평균만 보면 L6, L7처럼 한쪽만 되는 질문이 서로 상쇄된다

## 5. 정답 뽑기

정답은 그래프가 아니라 n_data에서 계산한다. 그래프는 우리 정규화 결과라 그걸로 정답을 만들면 정규화 오류가 정답에 섞여 우리 쪽만 유리해진다.

```bash
DATA_DIR=<n_data 폴더> .venv/bin/python scripts/search_compare_expected.py           # 지금 값과 다른 케이스만 출력
DATA_DIR=<n_data 폴더> .venv/bin/python scripts/search_compare_expected.py --write   # expected, data_version, as_of를 고쳐 씀
```

| 단계 | 계산 |
|---|---|
| L1~L5 | 스크립트의 `QUERIES`에 케이스마다 조건 블록(코드)을 두고 `tests/reference.py`로 정규화 정답(`n_nor`, `n_master`)에서 계산 |
| L6 | `scripts/text2cypher_expected.py`의 케이스 규칙(`t02` 등)을 `n_nor` 이력에 돌림. `text2cypher_cases.json` 정답은 그래프에서 뽑은 값이라 이 파일 정답과 다를 수 있다 |
| L7 | 원천(`n_raw`)의 `certifications`, `awards`, `expert_activities`, `job_profile`, `career_history`, `project[].achievement`에서 바로 봄 |

- 원천은 팀 공유본 `d_raw`(12/03)가 최신이다. `d_raw`는 n_data(11/25) `n_raw`의 329행(고객사, 기술, 역할, 프로젝트 이름)에 오타를 넣은 판이고 행 ID, 사람, 자격증 등 나머지는 같다. 정규화 정답은 오타와 상관없이 같아서 `n_nor`로 계산한다
- 질문을 바꾸면 `interpretation`과 스크립트 `QUERIES`(또는 `RAW_RULES`)를 같이 고치고 `--write`로 다시 뽑는다

## 6. 진행 상태

- 질문 초안 72개 (L1 16, L2 10, L3 14, L4 4, L5 8, L6 8, L7 12). `side`는 `both` 45, `graph` 15, `rag` 12. 김영환, 박세현과 같이 확정한다
- 정답 72개 모두 채움 (1~60명)
- RAG가 S3에 적재한 원천이 `d_raw`(오타 판)인지 확인 필요. 결과 해석이 달라진다
