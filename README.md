<h1 align="center">jeve-graphdb</h1>

<p align="center">
  <a href="https://github.com/JevExplore/jeve-graphdb/actions/workflows/ci.yml"><img src="https://github.com/JevExplore/jeve-graphdb/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI" height="20"></a>
  <a href="https://github.com/JevExplore/jeve-graphdb/actions/workflows/deploy.yml"><img src="https://github.com/JevExplore/jeve-graphdb/actions/workflows/deploy.yml/badge.svg?branch=main" alt="Deploy" height="20"></a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python%203.11-3776AB?style=flat&amp;logoColor=white&amp;logo=python" alt="Python 3.11" height="20">
  <img src="https://img.shields.io/badge/FastAPI-009688?style=flat&amp;logoColor=white&amp;logo=fastapi" alt="FastAPI" height="20">
  <img src="https://img.shields.io/badge/Neo4j%205.26-4581C3?style=flat&amp;logoColor=white&amp;logo=neo4j" alt="Neo4j 5.26" height="20">
  <img src="https://img.shields.io/badge/Redis%207.2-FF4438?style=flat&amp;logoColor=white&amp;logo=redis" alt="Redis 7.2" height="20">
  <br>
  <img src="https://img.shields.io/badge/OpenAI%20gpt--6--luna-412991?style=flat&amp;logoColor=white" alt="OpenAI gpt-6-luna" height="20">
  <img src="https://img.shields.io/badge/text--embedding--3--large-412991?style=flat&amp;logoColor=white" alt="text-embedding-3-large" height="20">
  <img src="https://img.shields.io/badge/Jev%20(System%20One)-1F2937?style=flat&amp;logoColor=white" alt="Jev" height="20">
  <img src="https://img.shields.io/badge/PostgreSQL%2018-4169E1?style=flat&amp;logoColor=white&amp;logo=postgresql" alt="PostgreSQL 18" height="20">
</p>

정규화가 끝난 참여 이력을 Neo4j 인재 지식 그래프로 적재하고, 자연어 질문으로 그 그래프에서 사람을 찾는 검색 에이전트입니다. "국민은행 프로젝트를 수주했는데, 그 회사와 협업해 본 클라우드 개발자"처럼 물으면 질문을 조건 블록으로 나누고, 표현을 표준 코드로 맞춘 뒤 Cypher로 조회합니다. 결과에는 조건을 만족한 실제 그래프 경로가 근거로 붙습니다.

JevE는 엔티티 정규화 Agent와 관계형 인재 지식 그래프를 결정 모델(Jev) 기반으로 만든 서비스입니다. LLM은 주로 질문을 나누는 데 쓰고, 사람을 고르는 일은 그래프 조회가 합니다. 그래서 같은 질문에는 같은 답이 나옵니다.

[검색 흐름](#검색-흐름) · [추천 알고리즘](#추천-알고리즘) · [그래프](#그래프) · [그래프 적재](#그래프-적재) · [결과](#결과) · [전체 구성](#전체-구성) · [실행](#실행)

## 검색 흐름

<p align="center">
  <img src="assets/readme/search-flow.png" alt="User1 인재 검색 흐름" width="1120">
</p>

검색 에이전트는 밖에 열지 않습니다. 화면의 질문은 [jeve-server](https://github.com/JevExplore/jeve-server)가 내부 토큰(`X-Internal-Token`)을 붙여 넘깁니다.

<div align="center">

| 단계 | 코드 | 처리 |
|:---:|:---:|:---:|
| 질문 분해 | `query_normalization/decompose.py` | `gpt-6-luna`가 질문을 조건 블록과 답 모양으로 나눔. 스키마를 고정한 출력, 응답 저장 안 함(`store=false`) |
| 코드 매칭 | `query_normalization/matching.py` | 별칭 사전과 master로 표준 코드를 정함. 사전에 없는 표현만 Jev에 물음 |
| 프로젝트 후보 | `query_normalization/projects.py` | master에 없는 프로젝트 표현은 임베딩으로 후보 20개를 추린 뒤 Jev가 고름 |
| Cypher 변환 | `cypher_conversion/build.py` | 조건 블록을 코드로 Cypher와 파라미터로 바꿈. LLM 호출 없음 |
| Text2Cypher | `text2cypher/` | 블록으로 담기 어려운 질문만 LLM이 Cypher를 쓰고, 실행 전에 검사 |
| 순서 | `agent/order.py`, `agent/ranking.py` | 찾은 사람을 [추천순](#추천-알고리즘)으로 정렬하고 이유를 붙임. LLM 호출 없음 |
| 근거 | `cypher_conversion/evidence.py` | 결과 인물마다 조건을 만족한 프로젝트·기술·고객사 경로를 그래프로 돌려줌 |

</div>

못 찾은 값이 하나라도 있으면 검색하지 않고, 어떤 표현을 못 찾았는지 안내하고 끝냅니다. 틀린 코드로 엉뚱한 사람을 돌려주지 않으려는 것입니다.

짧고 흔한 질문("PM 해 본 사람", "SKT 프로젝트에서 Kafka 쓴 사람")은 LLM을 부르지 않고 규칙으로 나눕니다(`query_normalization/simple.py`). 문장 전체가 정해 둔 틀에 맞고 이름이 목록에 글자 그대로 있을 때만 쓰고, 나머지와 이어 묻는 질문은 LLM으로 넘깁니다. `RULE_DECOMPOSE=off`로 끌 수 있고, 질문 해석 모델끼리 비교할 때는 끄고 잽니다(규칙이 답한 질문은 평가 응답의 `decompose_calls`가 0입니다).

### 조건 블록

블록은 참여(`participation`), 기술 보유(`has_skill`), 함께 일함(`worked_with`), 전 단계 참여, 입사 전 수행, 사람, 입사 시기, 두 경험 비교의 8종입니다. 블록마다 부정(`negate`)과 또는(`or_group`)을 붙일 수 있습니다. 답 모양은 사람 찾기(`find`), 인원(`count`), 묶음별 인원(`group_count`), 순위(`top_n`), 평균·합계(`aggregate`)로 나뉩니다. 형식은 [조건 블록 JSON 형식](docs/condition_block_format.md)에 있습니다.

일반 조건 조합은 코드가 Cypher를 만들어 조회가 평균 0.03초 안에 끝납니다. "KEPLA 4차에 안 들어갔는데 4차 멤버와 같이 일한 적 있는 사람"처럼 이력 흐름을 따라가는 질문만 Text2Cypher로 넘깁니다. LLM이 쓴 쿼리는 그대로 믿지 않고 아래처럼 막습니다.

- 데이터를 바꾸는 절(`CREATE`, `MERGE`, `DELETE`, `SET` 등)과 프로시저 호출이 있으면 Neo4j에 보내지 않음
- 코드값(`V0001`, `S0036`)을 문장에 직접 쓰면 막고, 질의 정규화가 확정한 파라미터만 쓰게 함
- 읽기 전용 세션, 시간 제한 3초, 결과 500행까지

### 같은 질문

LLM에 보낼 요청(프롬프트, 질문, 앞 질문과 앞 조건, 날짜)이 앞에서 보낸 것과 똑같으면 LLM을 부르지 않고 그때 받은 답을 씁니다. 검색해서 결과가 나온 답만 Redis에 하루(`LLM_ANSWER_TTL_SECONDS`, 0이면 끔) 둡니다. 0명이면 잘못 나눈 답일 수 있어 저장하지 않습니다. 조회는 매번 새로 해서 그래프가 바뀌면 결과도 바뀝니다. 모델을 재는 평가 요청은 저장한 답을 쓰지 않습니다.

### 이어 묻기

"그중에 Java 경험 있는 사람"처럼 이어 물으면 이전 질문의 조건 블록을 이어받습니다. 세션은 검색 에이전트 전용 Redis에 30분(`ASK_SESSION_TTL_SECONDS`) 둡니다. 세션에는 Jev로 정한 값도 남겨서, 같은 표현을 다시 판정하지 않습니다.

<div align="center">

| 자유 배치 | 줄 배치 | 2.5D 층 보기 |
|:---:|:---:|:---:|
| <img src="assets/readme/screen-result-free.png" alt="검색 결과 자유 배치" width="290"> | <img src="assets/readme/screen-result-line.png" alt="검색 결과 줄 배치" width="290"> | <img src="assets/readme/screen-result-layer.png" alt="검색 결과 2.5D 층 보기" width="290"> |

</div>

화면의 인물과 이력은 모두 가상 데이터입니다.

## 추천 알고리즘

조건에 맞는 사람은 검색이 이미 찾았습니다. 추천은 그 사람들을 **얼마나 오래, 얼마나 최근에, 같은 프로젝트에서 함께** 해 봤는지로 줄 세우고, 왜 앞에 왔는지 이유를 붙이는 일입니다. 사람을 더하거나 빼지 않습니다.

```mermaid
flowchart LR
  A["조건별 참여 이력<br/>(메모리)"] --> B["경험량<br/>최근 달일수록 크게"]
  B --> C["조건 점수<br/>해 본 사람들의 중앙값과 비교"]
  A --> D["함께 점수<br/>같은 프로젝트에서 겹친 기간"]
  C --> E["최종 점수"]
  D --> E
  E --> F["추천순 + 이유 두 개"]
```

<div align="center">

| 단계 | 계산 | 이렇게 한 이유 |
|:---:|:---:|:---:|
| 경험량 | 조건에 맞는 달마다 `1 / (지난 햇수 + 1)`을 더함 | 지금 1, 1년 전 0.5, 3년 전 0.25. 오래전 경험이 최근 경험을 덮지 않음 |
| 조건 점수 | `경험량 / (경험량 + 보통값)` | 보통값은 그 일을 해 본 사람들의 중앙값. "3년 이상" 같은 기준을 손으로 안 정해서 데이터가 바뀌어도 그대로 씀 |
| 함께 점수 | 두 조건이 같은 프로젝트에서 겹친 기간으로 구한 조건 점수 | Kafka 따로, PM 따로 해 본 사람보다 Kafka 프로젝트의 PM이 앞에 옴 |
| 최종 점수 | 조건 점수의 기하평균 × `(1 + 0.5 × 함께 점수)` | 한 조건만 잘하고 나머지가 약한 사람이 위로 가지 않음 |

</div>

"Kafka를 써 본 PM"을 찾았을 때, 지어낸 네 사람을 실제 코드로 계산한 값입니다(2026년 12월 기준).

<div align="center">

| 순위 | 이력 | Kafka | PM | 함께 | 최종 |
|:---:|:---:|:---:|:---:|:---:|:---:|
| 1 | 최근 1년 반, Kafka 프로젝트의 PM | 0.55 | 0.63 | 0.59 | **0.76** |
| 2 | Kafka 프로젝트의 PM을 4년, 4년 전에 끝남 | 0.44 | 0.52 | 0.48 | **0.59** |
| 3 | 최근 2년 Kafka 개발, 그 전 2년은 다른 프로젝트 PM | 0.59 | 0.48 | 0 | **0.53** |
| 4 | 최근 반년, Kafka 프로젝트의 PM | 0.28 | 0.34 | 0.31 | **0.35** |

</div>

기간만 더하면 2번이 1등이지만, 추천순은 요즘 그 일을 같이 해 본 1번을 앞에 둡니다. 점수는 순서를 정하는 데만 쓰고, 화면에는 "Kafka 52개월 (써 본 사람 보통 30개월), 진행 중"처럼 근거를 보여줍니다. 숙련도와 총 경력은 넣지 않습니다. 같은 이력을 두 번 세거나 연차 높은 사람이 늘 위로 가기 때문입니다.

LLM도 추가 조회도 없습니다. 이력을 메모리에 한 번 읽어 두고 계산해서, 200명과 이력 3,800줄이면 수십 ms 안에 끝납니다.

### 다른 추천

<div align="center">

| 추천 | 언제 | 고르는 기준 |
|:---:|:---:|:---:|
| 정렬 바꾸기 (`orders`) | 결과 2명 이상 | 투입 가능한 사람 먼저, 이름순 등 |
| 조건 더하기 (`suggestions`) | 5명 이상 | 더하면 결과가 절반에 가장 가깝게 나뉘는 역할, 기술, 고객사, 도메인 |
| 조건 빼기 (`conditions`) | 5명 미만 | 하나씩 빼거나 넓혔을 때 몇 명이 되는지 |
| 조건 하나만 안 맞는 사람 (`near`) | 5명 미만 | 조건을 하나씩 풀어 나온 사람을 추천순으로, 여섯 명까지 |
| 비슷한 인재 | 인물 상세 | 기술, 역할, 도메인, 고객사 경험의 비중을 코사인으로 비교. 누구나 해 본 값은 가볍게 봄(IDF) |

</div>

버튼을 누르면 `/search/refine`이 LLM 없이 조건 블록만 바꿔 다시 검색합니다. 예외 처리, 설정(`RANK_*`), 새 데이터를 받았을 때 돌리는 점검 스크립트는 [추천순](docs/ranking.md)에 있습니다. 추천순이 실제 적임자를 맞히는지는 투입 기록이 없어 아직 확인하지 못했습니다.

## 그래프

<div align="center">

| 노드 | 선 |
|:---:|:---:|
| Person, Project, Client, Program(사업 묶음), Domain, Skill | `PARTICIPATED_IN` (사람 → 프로젝트, 사내 이력) |
| Role (참여 선의 역할 이름 조회용) | `PRE_HIRE_SERVED` (사람 → 고객사, 입사 전 이력) |
| Meta (데이터·master 버전, 기준일) | `HAS_SKILL` (숙련도, 프로젝트 수) |
| ProjectEmbedding (3072차원 벡터) | `WORKED_WITH` (같은 프로젝트에서 참여 기간이 하루 이상 겹친 두 사람) |
| | `FOR_CLIENT`, `IN_DOMAIN`, `IN_PROGRAM` (차수 순서) |

</div>

참여 선에는 구간별 기간, 역할, 기술, 원천 `row_id`가 배열로 들어 있습니다. 근거를 보여줄 때 이 `row_id`로 원천 이력까지 거슬러 갈 수 있습니다. RDS 표와 노드·선의 대응은 [그래프 적재 기준](docs/graph_load_standard.md)에 있습니다.

## 그래프 적재

원본은 RDS이고 Neo4j는 파생본입니다. `jeve-graph-reload` CronJob이 5분마다 `python -m graph_load.load --live --outbox`를 돌립니다.

- 정규화 워커가 `ops.outbox`에 남긴 변경 이벤트를 잡고, 데이터만 바뀌었으면 그 사람의 노드와 선만 고칩니다
- master, 기준일, 임베딩 모델이 바뀌었거나, 이벤트 없이 데이터가 바뀌었거나, 마지막 전체 적재 뒤 24시간이 지나면 전체를 다시 적재합니다
- 전체 적재는 지우기부터 Meta 기록까지 한 트랜잭션이라, 중간에 실패해도 이전 그래프가 남습니다
- 표 내용 해시가 Meta와 같으면 아무것도 하지 않습니다
- 프로젝트·사업 이름 임베딩(`text-embedding-3-large`)은 이름이 바뀐 것만 새로 만듭니다

## 결과

현업에서 쓰는 Hybrid RAG(BM25 + 벡터로 후보를 고르고 LLM이 한 명씩 판정)를 같은 데이터와 같은 클러스터 자원으로 구현해, 질문 40개(L1~L6)를 3회씩 비교했습니다.

<div align="center">

| 지표 (3회 평균) | 정규화 + GraphDB | Hybrid RAG |
|:---:|:---:|:---:|
| Macro F1 | **0.961** | 0.693 |
| 완전 일치율 | **80.8%** | 21.7% |
| 3회 결과 동일 | **39 / 40** | 23 / 40 |
| 응답 시간 중앙값 / p95 | **2.61초 / 6.53초** | 14.92초 / 16.88초 |
| 질문당 LLM 호출 | **평균 1.1회** | 58.5회 |
| 1,000질문당 LLM 비용 | **약 $1.7** | 약 $243 |

</div>

F1, 완전 일치율, 응답 시간, RAG 호출 수와 비용은 [`runs.json`](https://github.com/JevExplore/jeve-agent/blob/lab-HybridRAG/lab-HybridRAG/results/runs.json)에 남은 3회 실행(2026-12-10)의 평균입니다. 회차별 F1은 0.977, 0.952, 0.952였고, 응답 시간은 워밍업 1문항을 뺀 39문항 기준입니다. 3회 결과 동일 여부와 GraphDB 쪽 비용 추정은 같은 폴더의 [`numbers.json`](https://github.com/JevExplore/jeve-agent/blob/lab-HybridRAG/lab-HybridRAG/results/numbers.json) 값입니다. 실험 기록은 [jeve-agent `lab-HybridRAG`](https://github.com/JevExplore/jeve-agent/tree/lab-HybridRAG)에, 질문셋 설계는 [검색 방식 비교 질문셋](docs/search_compare_cases.md)에 있습니다.

## 전체 구성

<p align="center">
  <img src="assets/readme/architecture.png" alt="JevE 전체 기술 아키텍처" width="1120">
</p>

<div align="center">

| 저장소 | 맡은 일 | 기술 |
|:---:|:---:|:---:|
| [jeve-client](https://github.com/JevExplore/jeve-client) | 검색 화면, 관리자 화면, 관계 그래프 | React 19, TypeScript, Vite |
| [jeve-server](https://github.com/JevExplore/jeve-server) | 로그인·권한, 기준 정보, 검색·검토 중계, 질문 기록 | Spring Boot 4.1, Java 21 |
| [jeve-jev](https://github.com/JevExplore/jeve-jev) | 프로필 이력 정규화 워커, 검토 API | FastAPI, Python 3.12 |
| **jeve-graphdb** | Neo4j 그래프 적재, 검색 에이전트 | FastAPI, Python 3.11, Neo4j 5.26 |
| [jeve-agent](https://github.com/JevExplore/jeve-agent) | 비교 실험 (Hybrid RAG, Structured Outputs) | FastAPI, pgvector |

</div>

## 실행

Python 3.11 기준입니다. `.env`에 Neo4j(`NEO4J_URI`, `NEO4J_USER`, `NEO4J_PASSWORD`), OpenAI(`OPENAI_API_KEY`), Jev(`JEV_API_KEY`), Redis(`REDIS_URL`), 데이터 폴더(`DATA_DIR`) 값을 넣습니다. 사전은 RDS(`PG*`)에서 읽고, master는 그래프에서 읽습니다. `DATA_DIR` 폴더에 `nor_dict`, `n_master`가 있으면 그 파일을 대신 쓰고, 없어도 `DATA_DIR` 값은 있어야 합니다 (배포는 `/data`).

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
uvicorn agent.server:app --port 8000
ruff check .
python -m pytest tests
```

`INTERNAL_API_TOKEN`이 비어 있으면 로컬로 보고 토큰을 확인하지 않습니다. n_data(`DATA_DIR`)나 Neo4j가 있어야 하는 테스트는 없으면 건너뜁니다.

실제 데이터가 없으면 가상 데이터로 그래프를 채웁니다. 이력은 전부 코드로 만든 무작위 값이고, 이름도 테스트 질문에 나오는 몇 명을 빼면 지어낸 것입니다. CI도 이 데이터로 그래프 테스트를 돌립니다. `load`는 그 Neo4j의 그래프를 지우고 다시 만듭니다. 그래서 이 컴퓨터의 주소만 받고, 가상 데이터가 아닌 그래프가 들어 있으면 멈춥니다. `build`도 이 명령이 만들지 않은 `rds/`, `n_data/`가 이미 있으면 멈춥니다. 나중에 실제 n_data를 받으면 이 명령이 만든 폴더를 지우고 넣습니다. 위에 덮어 두면 다음 `build`가 막지 못합니다.

```bash
python -m tests.fixtures.synthetic build /tmp/jeve-synthetic
NEO4J_PASSWORD=<로컬 비밀번호> python -m tests.fixtures.synthetic load /tmp/jeve-synthetic --uri bolt://localhost:7687
```

OpenAI, Jev 키가 없으면 실행할 때 `LLM_MODE=recorded`와 가상 데이터의 `DATA_DIR`를 줍니다. `.env`에 넣으면 실제 이름을 보는 테스트까지 가상 데이터로 돌아 실패하니 실행 명령에만 붙입니다.

```bash
LLM_MODE=recorded DATA_DIR=/tmp/jeve-synthetic/n_data uvicorn agent.server:app --port 8000
```

이 모드는 외부 모델을 부르지 않고 `tests/decompose_cases*.json`의 질문 128개를 적어 둔 정답으로 해석합니다. 이 중 97개는 검색까지 되고, 그중 10개는 가상 데이터에 맞는 사람이 없어 0명으로 나옵니다. 나머지는 데이터에 없는 정보이거나 키가 필요하다고 안내합니다. 정답을 그대로 쓰는 것이라 해석 정확도를 재는 데는 쓸 수 없습니다.

<div align="center">

| API | 내용 |
|:---:|:---:|
| `POST /search/questions` | 새 질문, 이어 묻기 |
| `POST /search/refine` | 조건 하나를 빼거나 더하거나, 정렬 기준을 바꿔 다시 검색 (LLM 안 부름) |
| `GET /search/examples` | 그래프에 있는 이름으로 만든 예시 질문 |
| `POST /search/replay` | 저장된 조회 쿼리로 지난 결과 다시 만들기 |
| `GET /graph/nodes/{node_id}/neighbors` | 노드 이웃 펼치기 |
| `POST /graph/query` | 결과 안에서 필터 조회 |
| `GET /graph/people/{person_id}/projects` | 인물 참여 이력과 지금 투입 상태 |
| `POST /graph/people/{person_id}/similar` | 경력이 비슷한 사람 5명 |
| `POST /graph/people/compare` | 고른 사람 2~5명 비교 |
| `GET /health`, `GET /ready` | 상태 확인 |

</div>

PR마다, 그리고 `main`에 머지된 뒤에 CI가 ruff와 `pytest tests`를 돌립니다. 배포는 `deploy.yml`이 검색 에이전트를 올리고 재적재 CronJob의 이미지를 맞추며, Neo4j 매니페스트는 `deploy-neo4j.yml`이 따로 적용합니다. 프로젝트 기간에는 `main`에 머지될 때마다 돌았고, 지금은 수동 실행만 남겨 뒀습니다.

<div align="center">

| 위치 | 내용 |
|:---:|:---:|
| `agent/` | FastAPI 서버, 세션, 응답 조립, 기간 필터, 추천순과 버튼, 비슷한 인재, 비교 |
| `query_normalization/` | 질문 분해, 코드 매칭, 프로젝트 후보, Jev 호출 |
| `cypher_conversion/` | 조건 블록 → Cypher, 근거 그래프 |
| `text2cypher/` | 블록 밖 질문의 Cypher 생성과 검사 |
| `graph_load/` | RDS → Neo4j 적재, outbox 처리, 임베딩 |
| `prompts/`, `schemas/` | 질문 분해·Text2Cypher 프롬프트, 분해 출력 스키마 |
| `scripts/` | 질문 분해, 프로젝트 매칭, Text2Cypher 평가, 추천순 점검 |
| `k8s/` | Neo4j StatefulSet, 에이전트, 전용 Redis, 재적재 CronJob과 수동 Job |

</div>

지금까지 만든 것과 다음에 할 일은 [인수인계 문서](https://github.com/JevExplore/jeve-server/blob/main/docs/handover.md)에 정리했습니다.

## 팀

<div align="center">

| 이름 | 역할 | 담당 |
|:---:|:---:|:---:|
| 김영환 | PM, AI/Data | 작업 조율, 가상 데이터 생성, 정규화 파이프라인 |
| 문준석 | TL, Infra | 시스템 아키텍처 설계, 클라우드 인프라 구성 |
| 박세현 | AI/Data, BE | 인재 검색 파이프라인 설계와 구현 |
| 손기훈 | FE, BE, Data | 프로젝트 기반 설계, 정규화, 화면 구상과 설계 |
| 황윤희 | AI/Data, BE | Neo4j 모델링과 적재, 그래프 탐색 기반 질의 처리 |

</div>

2026.11.02 ~ 2026.12.18
