# 프로젝트·사업 벡터 검색

질문 속 프로젝트·사업 이름을 마스터 코드로 바꿀 때 임베딩(벡터 색인)으로 후보를 찾는 경로를 정리함. 코드는 `query_normalization/projects.py`(검색), `graph_load/embed.py`(적재).

## 한눈에

- 임베딩은 **후보를 좁히는 데만** 씀. 최종 선택은 Jev(LLM)가 후보 중에서 고름 (`J1`, 기준 0.55)
- 질문 쪽 표현만 그 자리에서 OpenAI(`text-embedding-3-large`, 3072차원)로 임베딩하고, 후보 벡터는 Neo4j 색인 `project_vector`에서 읽음
- 이름이 마스터와 정확히 맞아 이미 `confirmed`인 표현은 임베딩을 거치지 않음

## 검색 경로

1. 질문 분해에서 참여 블록에 사업·프로젝트 표현(`program`/`project` 칸)이 나옴
2. `pipeline.resolve_projects`가 블록마다 `projects.resolve`를 부름. 아래는 **건너뜀**
   - 표현이 이미 `confirmed`(마스터 이름 일치)
   - 같은 세션에서 같은 표현·고객사 조합을 앞에서 정한 값(`known`)
   - 같은 질문에서 같은 표현을 한 블록이 이미 정한 경우(`settled`)
3. `projects.ranked(text, client)`
   - 질의 `"{고객사 정식 이름} {표현}"`(고객사가 하나일 때만 앞에 붙임)을 임베딩
   - `CALL db.index.vector.queryNodes('project_vector', k, $vector)`로 후보 ID를 읽고 정확한 코사인으로 다시 정렬
   - `k` = 사업 수 + 사업 소속 프로젝트 수 + `TOP_K`(20) + 여유(20). 사업 밖 프로젝트가 `TOP_K`개 안 되면 색인이 바닥날 때까지 두 배씩 더 받음
   - `masters()`(S3 `n_master` 파일)에 없는 ID는 뺌
   - 색인을 못 읽거나(`ClientError`) 비었으면 `None` → 그 표현만 "못 찾음"으로 두고 검색 전체는 계속함. 시간 초과(`TransactionTimedOut`)는 오류로 올림
4. `j1_options`가 보기를 만듦: 사업(질의 고객사의 사업 + 상위 후보 소속 사업) + 사업 밖 프로젝트 상위 `TOP_K` + 끝 보기
5. Jev `J1`이 고름(기준 0.55). 프로젝트면 `project`, 사업이면 `J2`/`J3`로 소속 프로젝트를 가려 `program`/`project` 칸에 넣음
6. OpenAI 오류는 `UPSTREAM_FAILED`(`openai.APIError`)로 사용자에게 알림

## 적재·갱신 경로

- `graph_load.load`가 RDS를 읽어 그래프를 교체하기 전에 `embed.prepare`가 임베딩을 만들고, 같은 트랜잭션에서 `embed.apply`로 색인에 맞춤
- 벡터는 `ProjectEmbedding {id, key, embedding}`에 둠. `key` = 모델·차원·글자 해시라 글자가 같으면 OpenAI를 부르지 않음. 바뀐 프로젝트만 새로 만들고 없어진 프로젝트는 지움
- 적재 텍스트는 `"{고객사 정식 이름(Client.name)} {프로젝트명}"`. 사업도 같은 노드·색인에 `"{고객사 정식 이름} {사업명}"`으로 둠
- 전체 적재는 `LABELS` 노드만 지우므로 `ProjectEmbedding`은 남음
- CronJob(`k8s/graph-reload-cronjob.yaml`)은 Meta 버전이 같으면 임베딩 호출 앞에서 건너뜀

## 현재 상태 (2026-12-04, dev 클러스터 읽기 전용 조회)

| 항목 | 값 |
|---|---|
| 색인 `project_vector` | ONLINE, populationPercent 100 |
| `ProjectEmbedding` | 1,115개 (프로젝트 1,064 + 사업 51), 벡터 1,115개 |
| 차원 | 3072 |
| 색인 조회 | 저장된 벡터로 `queryNodes` 정상 (자기 자신 score 1.0) |
| 에이전트 로그(24시간) | "벡터 색인" 오류 0건 |
| 에이전트 환경 | `OPENAI_API_KEY` 설정됨 |
| CronJob 첫 적재 | 임베딩 씀 0 / 지움 0 / 새로 0 (이미 맞음) |

## 확인 안 된 것

1. **실제 질문 한 건이 이 경로를 끝까지 가는 증거**: 성공 경로 로그·지표가 없고 실패만 `log.error`. 어떤 질문이 `ranked`까지 가는지, 후보가 무엇이었는지 남지 않음
2. **후보 품질**: 질의 표현과 적재 텍스트 형식이 다름("표현" 대 "프로젝트명"). #76 평가 이후 현재 RDS 데이터로 재측정한 기록 없음
3. **후보 기준 불일치**: `masters()`는 S3 `n_master` 파일, 임베딩은 RDS `master.*`. 둘이 다르면 후보가 조용히 빠짐
4. **질의 임베딩 캐시 없음**: 질문의 미확정 표현마다 OpenAI 호출. 같은 세션 안 `known` 캐시만 있음
5. **테스트**: `tests/test_embed.py`는 가짜 `index` fixture. 실제 Neo4j 벡터 색인을 쓰는 테스트는 없음
6. **색인 장애 시 안내**: `ranked()`가 `None`이면 "못 찾음"으로 안내되는데, 이름이 틀린 것으로 오해할 수 있음 (시간 초과만 오류로 올림)
