# 그래프 적재 기준 (RDS → Neo4j)

RDS의 확정 데이터를 Neo4j 인재 그래프로 옮기는 규칙. 코드는 `graph_load/`, 규칙 함수는 `graph_load/rules.py`.
11/26 매핑 규칙 문서(준석님)에 12/02 속성 정리(date 타입, 사업 → 고객사 선, 집계 속성 삭제)를 합친 것이 지금 공용 그래프 모양이다.

## 읽는 RDS 표

| 표 | 그래프 |
|---|---|
| `identity.person` | Person |
| `master.project` | Project, FOR_CLIENT, IN_DOMAIN, IN_PROGRAM |
| `master.client` | Client, Client → Domain IN_DOMAIN |
| `master.program` | Program, Program → Client FOR_CLIENT |
| `master.domain`, `master.tech`, `master.role` | Domain, Skill, Role |
| `final.participation` | PARTICIPATED_IN (사내), PRE_HIRE_SERVED (입사 전) |
| `final.participation_segment`, `final.segment_role`, `final.segment_tech` | 참여 선의 구간 배열, `role_ids`, `tech_ids` |
| `final.person_tech` | HAS_SKILL |

읽는 SQL은 `graph_load/rds.py`의 `TABLES`.

## 노드

키는 모두 `id` (RDS 코드 그대로, 라벨마다 유일 제약). 값이 없는 속성은 넣지 않는다.

| 라벨 | 속성 |
|---|---|
| Person | `name`, `start_year`(첫 경력 시작일), `ax_start_year`(입사일). 날짜는 date |
| Project | `name`, `start`, `end` (계약 시작·종료, date) |
| Client | `name`(정식 이름, 예: 에스케이브로드밴드), `official_name`(화면 이름, 예: SK브로드밴드), `abbr`, `dart_code` |
| Program | `name`, `type` |
| Domain | `name` |
| Skill | `name`, `category` |
| Role | `name`, `group`, `full_name`, `ko_name`. 선 없음 (참여 선 `role_ids`의 이름 조회용) |
| Meta | `data_version`, `master_version`(표 내용 해시), `base_date`(데이터 기준일, 검색 기준일), `source`, `loaded_at`, `embedding_model` |
| ProjectEmbedding | `id`(프로젝트 또는 사업 ID), `key`(모델 + 글자 해시), `embedding`(3072칸). 선 없음. 아래 임베딩 절 |

## 선

| 선 | 방향 | 속성 |
|---|---|---|
| PARTICIPATED_IN | Person → Project | 아래 참여 선 |
| PRE_HIRE_SERVED | Person → Client | 참여 선 + `domain_id` |
| HAS_SKILL | Person → Skill | `proficiency`, `proficiency_rank`(상 3, 중 2, 하 1), `project_count`, `declared` |
| WORKED_WITH | Person → Person (코드 작은 쪽이 source) | `project_ids[]`, `starts[]`, `ends[]`, `shared_project_count`, `overlap_days` |
| FOR_CLIENT | Project → Client, Program → Client | 없음 |
| IN_DOMAIN | Project → Domain, Client → Domain | 없음 |
| IN_PROGRAM | Project → Program | `order` (사업 안 계약 시작일 순, 같으면 프로젝트 코드 순, 1부터) |

### 참여 선

`final.participation` 한 줄이 선 하나. 같은 사람이 같은 프로젝트에 두 번 참여하면 선도 두 개다.

| 속성 | 값 |
|---|---|
| `participation_id` | 참여 코드. 선을 찾는 키 (색인 있음) |
| `source_row_ids[]`, `seg_row_ids[]` | 구간 row_id (segment_no 순) |
| `role_ids[]`, `tech_ids[]` | 구간 값의 합집합, 코드 순 |
| `start`, `end`, `days` | 참여 기간 (date), 양 끝 포함 일수. 날짜가 없으면 안 넣음 |
| `duration_months` | 날짜가 없는 참여에만 ("2년 3개월"만 적힌 이력) |
| `period_end_type` | `recorded` / `planned`(기준일 뒤 종료 예정) |
| `segment_count` | 구간 수 |
| `seg_starts[]`, `seg_ends[]` | 구간 날짜 (date). 날짜 없는 구간이 하나라도 있으면 둘 다 안 넣음 (Neo4j 배열에 null을 못 넣음) |
| `seg_role_ids[]`, `seg_tech_ids[]` | 구간마다 코드를 쉼표로 이은 글자 (예: `"R0003,R0013"`) |

구간 배열 5개는 같은 자리끼리 같은 구간이다.

### WORKED_WITH

- 사내 참여 중 시작일, 종료일이 다 있는 것만 본다
- 같은 프로젝트에서 기간이 하루라도 겹친 두 사람마다 선 하나. 겹친 프로젝트마다 `project_ids`, `starts`, `ends`에 한 칸씩 (같은 자리끼리 짝, 프로젝트 코드 순)
- 한 사람이 같은 프로젝트에 여러 번 참여했으면 그 프로젝트의 겹친 기간을 합쳐서 센다

## 적재 순서

`python -m graph_load.load <CSV 폴더> --base-date YYYY-MM-DD --uri <대상> --yes`

1. 유일 제약, `participation_id` 색인
2. 라벨이 위 8개 중 하나뿐인 노드와 그 사이 선만 지움. 팀 실험 그래프는 남기고, 그 그래프와 이어진 선이 있으면 멈춤
   - 양 끝 노드가 없는 선이 있으면 적재하지 않음
   - 지우기부터 Meta까지 한 트랜잭션이라 실패하면 원래 그래프가 남음
3. 노드: Domain → Client → Role → Skill → Program → Project → Person
4. 선, 임베딩, Meta

적재할 때 `.env`(Job은 Secret)에 `OPENAI_API_KEY`가 있어야 한다. 그래프를 지우기 전에 임베딩부터 만들어서, OpenAI가 실패하면 아무것도 안 바뀐다.

### 임베딩 (#135)

- 프로젝트, 사업마다 `"고객사 정식 이름(Client.name) 이름"` 글자를 `text-embedding-3-large`로 임베딩해 `ProjectEmbedding`에 두고 `project_vector` 벡터 색인(3072, cosine)을 건다. 검색 에이전트는 질문만 임베딩하고 후보는 이 색인에서 읽는다
- `ProjectEmbedding`은 위 8개 라벨에 없어서 전체 교체 때 지워지지 않는다. `key`가 같은 프로젝트는 OpenAI를 다시 부르지 않는다
- 무엇을 쓰고 지울지는 그래프를 지운 뒤 같은 트랜잭션에서 그때 색인과 비교해 정한다. 적재 두 건이 겹쳐도 나중에 커밋한 그래프와 맞는다
- 다시 적재하지 않고 지금 그래프에 맞추기: `python -m graph_load.embed --uri <대상> --yes`

공용 그래프에 다시 적재할 때는 팀에 먼저 알린다. 적재 뒤에는 `graph_load.compare`로 기준 그래프와 비교한다.

## 기준값 (2026-12-03 RDS)

| 항목 | 값 |
|---|---|
| Person / Project / Client / Program / Skill / Domain / Role | 200 / 1,064 / 60 / 51 / 150 / 10 / 20 |
| PARTICIPATED_IN / PRE_HIRE_SERVED | 3,720 / 62 |
| HAS_SKILL / WORKED_WITH | 3,277 / 5,661 |
| FOR_CLIENT / IN_DOMAIN / IN_PROGRAM | 1,115 / 1,124 / 191 |
| 날짜 없는 참여 / 예정 종료 | 258 / 180 |
