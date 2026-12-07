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
- L7 질문은 원천 200명 기준으로 정답이 1~60명인 값만 골랐다 (정보처리기사 49명, 올해의 PL 6명 등). 원천은 팀 공유본 `d_raw`(12/03)이고, RAG가 적재한 S3 `n_data/n_raw`와 같은지 확인이 남았다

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
 "expected": {"ids": [], "evidence": {}}}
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
| `expected.ids` | 정답 사람 ID (`V0001`) |
| `expected.evidence` | 사람별 근거 원천 행 ID. `{"V0001": ["row_id", ...]}` |

파일 위의 `data_version`, `as_of`는 정답을 뽑은 데이터와 기준일이다. RAG 적재본(`n_data/n_raw`)과 같은 시점으로 맞추고, 그래프 쪽 검토 대기 카드 수도 결과 표에 같이 적는다.

## 4. 채점

#83 실행기는 두 방식 결과를 같은 모양(질문 id, 사람 ID 목록, 근거 행, 걸린 시간, LLM 호출 수, 토큰)으로 받는다.

| 답 모양 | 채점 |
|---|---|
| `find` | 사람 ID 집합으로 정밀도, 재현율, F1 |
| `count` | 숫자 일치, 사람 목록은 `find`와 같이 |
| `top_n` | 순서까지 일치, 순서 무시한 겹침도 같이 기록 |

- 우리 검색이 되묻기(`Ready`)나 `NO_DATA`로 끝나면 빼지 않고 "답 없음"으로 센다
- 근거 일치는 정답 사람마다 `expected.evidence` 행 중 하나라도 돌려줬는지로 본다
- 단계(`level`), `side`별로 따로 집계한다. 전체 평균만 보면 L6, L7처럼 한쪽만 되는 질문이 서로 상쇄된다

## 5. 정답 뽑기

`scripts/text2cypher_expected.py`를 넓혀 이 파일 정답도 같은 방식(그래프 이력 줄을 읽어 `interpretation`대로 계산)으로 뽑는다. 정답 값을 두 파일에서 따로 고치지 않게 하려는 것이다. L6 케이스는 `source` 케이스와 정답이 같아야 한다.

L7은 그래프에 없는 정보라 원천 프로필 JSON에서 바로 계산한다. 근거 행은 원천의 `row_id`(`V0005-001`)를 쓴다. 자격증, 포상처럼 프로젝트 행이 아닌 칸은 근거 행 없이 사람 ID만 채점한다.

## 6. 진행 상태

- 질문 초안 72개 (L1 16, L2 10, L3 14, L4 4, L5 8, L6 8, L7 12). `side`는 `both` 45, `graph` 15, `rag` 12. 김영환, 박세현과 같이 확정한다
- 정답, 근거 행은 아직 비어 있다
