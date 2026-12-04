# 프로젝트·사업 벡터 검색

질문 속 프로젝트·사업 이름을 마스터 코드로 바꿀 때 임베딩(벡터 색인)으로 후보를 찾는 경로를 정리함. 코드는 `query_normalization/projects.py`(검색), `graph_load/embed.py`(적재).

## 한눈에

- 임베딩은 **후보를 좁히는 데만** 씀. 최종 선택은 Jev(LLM)가 후보 중에서 고름 (`J1`, 기준 0.55)
- 질문 쪽 표현만 그 자리에서 OpenAI(`text-embedding-3-large`, 3072차원)로 임베딩하고, 후보 벡터는 Neo4j 색인 `project_vector`에서 읽음
- 이름이 마스터와 정확히 맞아 이미 `confirmed`인 표현은 임베딩을 거치지 않음
- 벡터는 별도 벡터 DB가 아니라 **Neo4j**(`ProjectEmbedding` 노드 + `project_vector` 색인)에 있음. 예전에는 에이전트 파일 캐시(볼륨)였고 #135, #136에서 Neo4j로 옮김

## 검색 경로

1. 질문 분해에서 참여 블록에 사업·프로젝트 표현(`program`/`project` 칸)이 나옴
2. `pipeline.resolve_projects`가 `participation` 블록과 Text2Cypher `names`의 사업·프로젝트 표현마다 `projects.resolve`를 부름. 아래는 **건너뜀**
   - 표현이 이미 `confirmed`(마스터 이름·별칭 일치. 단일 사업이 별칭으로 확정되면 벡터와 J1을 건너뛰고 J2부터)
   - `known`: 이어 묻기에서 칸·표현·범위·고객사 코드가 같고 이번 질문에 표현을 다시 쓰지 않았을 때 앞 판정을 재사용
   - `settled`: 같은 칸·표현·범위의 참여 블록 하나에 대응하고 질문에 표현이 한 번만 나온 Text2Cypher `names`는 그 블록의 값을 복사
   - `program_all_stages`("사업을 처음부터 끝까지 다 한") 블록은 마스터에서 이름이 확정되면 건너뛰고, 확정이 안 되면 같은 후보 조회를 태움. `known`·`settled`는 프로젝트로 좁힌 값일 수 있어 쓰지 않음
3. `projects.ranked(text, client)`
   - 질의 `"{고객사 정식 이름} {표현}"`(고객사가 하나일 때만 앞에 붙임)을 임베딩
   - `CALL db.index.vector.queryNodes('project_vector', k, $vector)`로 후보 ID를 읽고 정확한 코사인으로 다시 정렬
   - `k` = 사업 수 + 사업 소속 프로젝트 수 + `TOP_K`(20) + 여유(20). 사업 밖 프로젝트가 `TOP_K`개 안 되면 색인이 바닥날 때까지 두 배씩 더 받음
   - `masters()`에 없는 ID는 뺌. 배포에서는 `/data/n_master`가 없어 Neo4j의 `Project`·`Program`·`Client`를 읽음(로컬에 `DATA_DIR/n_master`가 있으면 그 JSON). 고객사 연결(`FOR_CLIENT`)이 없는 프로젝트는 여기서 빠짐
   - 색인을 못 읽거나(`ClientError`) 비었거나 받은 후보가 모두 마스터에 없으면 오류(`ClientError`, `RuntimeError`)로 올려 HTTP 502 `UPSTREAM_FAILED`로 응답함. 못 찾음(200 `end`)으로 두면 이름이 틀린 것과 구분이 안 됐음(#154에서 고침)
   - 색인 조회의 트랜잭션 시간 초과와 OpenAI API 오류도 502 `UPSTREAM_FAILED`
4. `j1_options`가 보기를 만듦: 사업(질의 고객사의 사업 + 상위 후보 소속 사업) + 사업 밖 프로젝트 상위 `TOP_K` + 끝 보기. `program_all_stages` 블록은 후보를 사업(소속 프로젝트는 그 사업)으로 바꿔 중복을 뺀 상위 `TOP_K`개 + 질의 고객사의 사업만 줌
5. Jev `J1`이 고름(기준 0.55). 프로젝트면 `project`, 사업이면 `J2`/`J3`로 소속 프로젝트를 가려 `program`/`project` 칸에 넣음
   - 고객사가 하나인 질문에서 첫 J1이 "해당 없음"을 고르면 **한 번만** 고객사 없이 후보를 다시 뽑음(질의의 고객사 이름과 적재 텍스트의 고객사 이름이 다를 때를 위해). J1에 보낼 보기가 달라졌을 때만 다시 물음. "판단 불가"와 기준 미달은 다시 뽑지 않음(고객사 사업 중에 후보가 있었다는 뜻). 다시 뽑아 사업을 골랐으면 J2·J3도 고객사 없이 물음. 고객사 조건은 블록에 남아 `fit_client`가 봄
   - `program_all_stages` 블록은 보기에 **사업만** 줌. 사업이 정해지면 소속 프로젝트를 좁히지 않고(J2·J3 없음) 사업 코드로 전 단계 조건을 씀. 사업 보기를 확정하지 못하면 기존 못 찾음 안내로 끝남
6. OpenAI 오류, 색인 시간 초과, 요청 제한 55초 초과는 502 `UPSTREAM_FAILED`
7. 이름 조건 없이 프로젝트를 집계하는 질문, `/search/replay`(저장된 조건·Cypher 재실행), 노드 이웃·인물 프로젝트 이력 API는 벡터를 쓰지 않음 (받은 ID로 조회). `/graph/query`는 같은 파이프라인을 씀

## 설계 흐름도와 코드 대응

| 설계 흐름도 | 코드 | 비고 |
|---|---|---|
| sLLM이 JSON 반환(type, client, project, tech) | `decompose.decompose`가 OpenAI Responses API로 `gpt-6-luna` 호출(스키마 고정 출력, 시간 제한 10초, 재시도 1회) | 모델 이름은 같음. **로컬 모델이 아니라 OpenAI API 호출** |
| 프로젝트 외 노드: 사전·master로 코드화 → Jev(choice) 1개 또는 해당 없음 | `matching.term_value`/`name_value`가 사전·마스터로 확정하고 못 정한 값은 Jev가 정함 | 같음 |
| 프로젝트 노드: 임베딩으로 프로그램 없는 프로젝트 중 top-k(20~30) 추출 | `projects.ranked` + `j1_options`: 사업 밖 프로젝트 상위 `TOP_K`=20 | 같음. 20으로 고정 |
| Jev(choice)로 프로그램/프로젝트 top-k 중 1개 또는 해당 없음 | `J1`(기준 0.55). 보기 = 질의 고객사의 사업 + 상위 후보 소속 사업 + 사업 밖 프로젝트 20개 + 끝 보기 | **차이: 사업 이름도 임베딩해(#135) 사업이 후보에 오름** (흐름도에는 사업을 임베딩한다는 표시가 없음) |
| 프로젝트 매칭 | 코드가 `P…`이면 `project`로 확정(`method: jev`) | 같음 |
| 프로그램 매칭 → Jev(noul)로 전체 질문/조건 질문 판별 | `members()`의 `J2`(`whole` ≥ 0.5) | 같음 |
| 전체 질문 → 프로그램 내 전체 프로젝트 | `program` 칸에 사업 코드를 둠(프로젝트 목록으로 풀지 않음) | 조회 단계에서 사업이 프로젝트를 포괄함 |
| 조건 질문 → 차수·기간 등으로 1개 이상 선택(목록 개수만큼 noul) | `J3`이 소속 프로젝트마다 noul(≥ 0.5). 전부 고르면 사업 전체로 취급 | 같음. 조건은 값 객체의 `conditions`로 전달 |

흐름도에 없는 것: 세션 `known` 재사용, 같은 질문 `settled`, 고객사 조건과 안 맞을 때 고객사 조건을 빼는 `fit_client`, 고객사 없이 한 번 더 뽑는 재시도, 사업 전 단계 블록의 사업만 보기.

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
3. **마스터에 없는 후보 탈락**: 배포에서는 `masters()`가 Neo4j에서 읽어 임베딩과 같은 적재본임. `FOR_CLIENT`가 없는 프로젝트는 후보에서 빠짐. RDS `master.project.client_id`·`master.program.client_id`는 NOT NULL이지만 적재 코드는 빈 문자열 고객사 ID로도 `FOR_CLIENT`를 만들지 않으므로, 현재 없다는 근거는 dev 그래프 건수(`FOR_CLIENT` 1,115 = 프로젝트 1,064 + 사업 51)까지임. 테스트 fixture(`P0003`)나 손으로 만든 그래프에서만 해당. 로컬에서 오래된 `DATA_DIR/n_master`를 쓰면 새 프로젝트가 빠짐
4. **질의 임베딩 캐시 없음**: 질문의 미확정 표현마다 OpenAI 호출. 같은 세션 안 `known` 캐시만 있음
5. **테스트**: `tests/test_embed.py`는 가짜 `index` fixture. 실제 Neo4j 벡터 색인을 쓰는 테스트는 없음
6. ~~색인 장애 시 응답~~: 200 `end`였던 것을 502 `UPSTREAM_FAILED`로 고침(#154, 에이전트 테스트 `test_vector_index_failure_is_upstream_failed`)
7. **고객사 이름 불일치**: 질의에는 해석된 고객사(모회사 코드 등)의 이름을, 적재 텍스트에는 프로젝트의 실제 고객사 이름을 붙임. 평가 사례 G12("하이닉스 미국 법인 MES 사업관리")처럼 둘이 다르면 정답이 J1 보기 밖으로 밀릴 수 있음. 해당 없음일 때 고객사 없이 한 번 더 뽑는 재시도를 넣었지만(#154), 현재 데이터에서 G12가 실제로 누락되는지와 재시도로 풀리는지는 실제 OpenAI·Neo4j로 평가해 확인하지 못함
8. **재적재와 검색이 겹칠 때**: 한 요청이 기존 `masters()`를 읽은 뒤 질의 임베딩을 하는 사이 재적재가 커밋되면 새 프로젝트가 후보에서 탈락할 수 있음 (색인이 비는 구간은 없음)
