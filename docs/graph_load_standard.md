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
| Meta | `data_version`, `master_version`(표 내용 해시), `base_date`(데이터 기준일. 검색 기준일은 실제 오늘이라 여기 값을 안 씀), `source`, `loaded_at`, `embedding_model` |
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

### RDS 직접 읽기와 변경 감지 (#132)

`python -m graph_load.load --live --base-date YYYY-MM-DD --uri <대상> --yes`

- `--live`는 CSV 대신 RDS를 읽는다. 접속 정보는 libpq 환경변수(`PGHOST`, `PGDATABASE`, `PGUSER`, `PGPASSWORD`)로만 받고, 하나의 `REPEATABLE READ` 읽기 전용 트랜잭션이라 jev 워커가 쓰는 중에도 표끼리 시점이 같다
- DB 값은 CSV 경로와 같은 글자로 바꿔서(`stringify`: NULL은 빈 글자, boolean은 `t`/`f`, 날짜는 `YYYY-MM-DD`) 같은 데이터면 CSV든 live든 같은 `data_version`이 나온다
- 적재 전에 지금 그래프의 `Meta`(`data_version`, `master_version`, `base_date`, `embedding_model`)와 비교해 모두 같으면 건너뛴다. 임베딩 도입 전에 적재한 그래프는 `embedding_model`이 없어서 한 번은 다시 적재된다. `data_version`은 표 내용 해시라 RDS가 안 바뀌면 그래프를 건드리지 않는다. `base_date`는 해시에 안 들어가서 따로 비교한다. `--force`로 무시할 수 있다. 버전 비교는 RDS 데이터와 임베딩 모델만 보므로, 적재 규칙(`rules.py`)이나 스키마를 바꾼 배포 뒤에는 `--force`로 한 번 돌린다
- 수동 Job(`--outbox` 없이)은 이벤트(`ops.outbox`)를 읽지 않고 표 해시로 전체 교체 여부만 정한다. outbox에는 participation, person_tech만 있고 person, project, master 변경이 없으며 `WORKED_WITH`, `IN_PROGRAM.order`는 파생값이라 전체 교체가 안전하다. 이 방식은 RDS 쓰기 권한이 필요 없다
- CronJob은 `--outbox`로 돈다(아래 "ops.outbox 반영"). `ops.outbox` 갱신 권한(`UPDATE` 일부 열)을 `graph_reader`에 주기 전에는 경고만 남기고 위와 같이 표 해시로 판단하니, 권한 부여 전에 배포해도 동작은 같다
- 클러스터에서는 두 가지. 둘 다 매니페스트는 deploy.yml이 적용하지 않는 수동 적용이다. CronJob의 이미지만 deploy.yml이 search-agent 배포 뒤 `kubectl set image`로 맞춘다 (`suspend` 같은 운영 값은 건드리지 않음)
  - `k8s/graph-reload-job.yaml`: 수동 Job. 첫 검증과 일회성 재적재용. 첫 실행은 매니페스트 상단의 `--dry-run` 명령으로 건수부터 본다. CronJob을 켜 둔 상태에서 수동 Job을 돌리면 겹칠 수 있어서(`Forbid`는 CronJob끼리만 막음) 먼저 CronJob을 끄고, 이미 시작된 Job이 끝났는지(`ACTIVE`가 `<none>`) 확인한다. 끈 뒤에도 이미 돌던 Job은 계속 돈다
  - `k8s/graph-reload-cronjob.yaml`: 5분 주기 CronJob(`concurrencyPolicy: Forbid`, 실패해도 그래프는 한 트랜잭션이라 유지). 파일 기본값은 운영 중인 상태인 `suspend: false`다. 새로 만들 때 정지로 시작하려면 `suspend: true`로 바꿔 한 번에 적용하고(명령은 매니페스트 상단), 수동 Job으로 건수를 확인한 뒤 `kubectl patch`로 켠다. 데이터를 올리는 동안에는 다시 끌 수 있다
    - 매니페스트를 다시 apply하면 `suspend`가 파일 값(false)으로 덮인다. 정지 상태를 유지해야 하면 apply 후에 끄지 말고(그 사이 스케줄이 오면 Job이 생김) 매니페스트 상단의 `suspend: true` 치환 명령으로 한 번에 적용한다. 정지한 CronJob을 켤 때는 아래 명령
      ```sh
      kubectl -n p2-3 patch cronjob jeve-graph-reload --type merge -p '{"spec":{"suspend":false}}'
      ```
- 변경이 없으면 매 주기 "변경 없음"으로 끝나 그래프를 건드리지 않는다. 변경이 있으면 다음 주기(최대 5분)에 반영된다
- `--base-date`는 jev의 `JEVE_AS_OF`와 같은 날짜로 맞춘다. 두 매니페스트와 jev 배포(`k8s/deployment.yaml`)에 각각 적혀 있어서 기준일을 바꿀 때 같이 고친다. jev는 `20261201`, 여기는 `2026-12-01` 형식인데, `--base-date`는 둘 다 받아 `YYYY-MM-DD`로 통일해 저장한다 (Meta와 비교가 어긋나 매번 재적재되는 일이 없다)
- 필수 표(`person`, 마스터 6개, `participation`)가 하나라도 비어 있으면 적재하지 않는다. 접속 정보가 빈 DB나 게시가 덜 끝난 DB를 가리켜도 공용 그래프를 비우지 않게 하는 안전장치다. `--live`는 `--dry-run`에서도 같은 검사를 해서 첫 확인 때 바로 드러난다
- 표는 한 스냅샷(`REPEATABLE READ`)이고, jev는 한 사람의 `final.participation`과 `final.person_tech`를 같은 연결(`rds_sync.sync_final_participations`)에서 반영해서 한 사람 안에서 둘이 어긋나지 않는다. 사람마다 따로 반영되므로 스냅샷에 일부 사람만 새 값일 수 있는데, 다음 주기에 `data_version`이 바뀌어 바로잡힌다
- Neo4j 데이터베이스는 `NEO4J_DATABASE`가 있으면 그것을, 없으면 드라이버 기본값을 쓴다. 검색 에이전트(`cypher_conversion/run.py`)도 `database`를 지정하지 않아 같은 곳을 읽고 쓴다
- Secret `graph-load-rds`에는 `PGSSLMODE`도 넣는다. RDS 읽기 트랜잭션은 이 연결에만 걸려서, 이 Secret의 계정에 쓰기 권한이 있으면 Job이 RDS를 바꿀 수도 있다. 그래서 **전용 계정**(표 `SELECT`만, `--outbox`를 쓰면 `ops.outbox`의 일부 열 `UPDATE` 추가)을 만들어 쓴다 (관리자 계정으로 `psql`에서 한 번):

  ```sql
  CREATE ROLE graph_reader LOGIN PASSWORD '<비밀번호는 Secret에만>';
  GRANT USAGE ON SCHEMA identity, master, final TO graph_reader;
  GRANT SELECT ON identity.person, master.project, master.client, master.domain, master.program, master.tech, master.role,
                  final.participation, final.participation_segment, final.segment_role, final.segment_tech, final.person_tech
    TO graph_reader;
  ```

  `TABLES`가 읽는 12개 표만 준다. Secret 만드는 법과 첫 `--dry-run` 확인용 임시 방법은 `k8s/graph-reload-job.yaml` 상단

### ops.outbox 반영 (#163)

jev는 확정 참여·사람 기술이 바뀔 때 같은 트랜잭션에서 RDS `ops.outbox`에 `UPSERT`/`DELETE` 이벤트를 쌓는다 (jeve-jev#66부터 대기열은 이것 하나). CronJob은 `--outbox`로 이 이벤트를 읽는다 (`graph_load/outbox.py`).

1. `pending`(또는 lease 15분이 지난 `sending`) 이벤트를 `sending`으로 잡고 커밋
2. 그 뒤 RDS 스냅샷을 읽음. 잡은 이벤트는 이미 커밋된 것이라 변경이 스냅샷에 다 들어 있음
3. 이번에 고칠 사람을 모음 (`load.people_to_apply`). 아래 셋의 합이다
   - 잡은 이벤트의 사람
   - `failed` 이벤트(재시도 5번을 넘겨 다시 안 잡히는 것)의 사람. Neo4j 장애가 길어져 상한에 닿은 이벤트도 장애가 끝난 뒤 같이 반영됨
   - 스냅샷을 읽은 뒤에도 이 실행이 잡지 않은 `pending`·`sending` 이벤트의 사람. 이벤트를 잡은 뒤 스냅샷을 읽기 전에 게시된 변경은 스냅샷에는 있어도 이벤트는 못 잡았을 수 있어서, 안 고치면 그 사람의 선과 협업 상대의 `WORKED_WITH`가 한 주기 어긋남. 그 이벤트는 `pending`으로 남아 다음 실행이 다시 잡고, 같은 사람을 두 번 고쳐도 결과가 같음
4. 무엇을 할지 고름 (`load.plan`)

| 상황 | 하는 일 |
|---|---|
| Meta 없음, `--force`, 마스터·기준일·임베딩 모델이 바뀜 | 전체 교체 (지금과 같음) |
| 사람만 고친 뒤 마지막 전체 교체가 `--full-every-hours`(기본 24시간)보다 오래됨 | 전체 교체 (이벤트를 안 남기는 변경 바로잡기). 실험 그래프 연결(`Crossing`)로 막히면 주기 전체 교체만 미루고 아래 부분 반영·건너뜀으로 진행 |
| 데이터가 같고 마지막 적재가 전체 적재였음 | 그래프 그대로, 이벤트만 `sent` (장애 복구 중 수동 Job으로 이미 최신 전체 적재를 했으면 `failed` 이벤트가 남아 있어도 다시 교체하지 않음) |
| 데이터가 같고 마지막 적재가 부분 적재였으며 고칠 사람이 있음 | 그 사람들을 다시 고친 뒤 `sent` (앞선 부분 적재의 해시에 다른 사람의 변경이 들어 있을 수 있음) |
| 데이터가 같고 마지막 적재가 부분 적재였으며 고칠 사람이 없음 | 전체 교체 간격(`--full-every-hours`)이 지나기 전까지 그래프 그대로 |
| 데이터가 바뀌었고 고칠 사람이 있음 | 그 사람들만 고침: Person 노드, 그 사람의 `PARTICIPATED_IN`·`PRE_HIRE_SERVED`·`HAS_SKILL`, 그 사람에게 닿은 `WORKED_WITH`. RDS에서 사라진 사람은 노드도 지움 |
| 데이터가 바뀌었는데 고칠 사람이 없음 | 전체 교체 (예: 이름만 바뀐 사람, 놓친 이벤트) |
| Person 노드 값(이름 등)이 바뀜, 이벤트가 있어도 | 전체 교체 (이름 정정은 이벤트가 없어서 다른 사람의 부분 적재에 가려지지 않게. `Meta.person_version`이 없는 옛 그래프는 data·master·기준일·모델 버전이 다 지금과 같으면 전체 교체 없이 해시만 기록하고, 다르면 한 번 전체 교체) |

5. Neo4j에 커밋한 뒤 잡은 이벤트와 이번에 같이 고친 `failed` 이벤트를 `sent`로 (`failed`는 그 사이 다시 잡히지 않은 것만). 실패하면 잡은 이벤트를 `pending`으로 되돌리고 `last_error`에 오류 이름, 5번 넘게 실패하면 `failed`. `failed` 이벤트는 그대로 두고 다음 실행이 다시 반영함
   - 작업이 15분 제한으로 끊겨 `sent`·`pending`으로 못 돌린 이벤트는 `sending`에 남고 lease가 끝나면 다시 잡힘. 이미 5번 잡힌 것은 다시 잡지 않고 `failed`(`last_error=LeaseExpired`)로 바뀜
   - **실험 그래프와 이어진 사람은 건너뜀.** 팀 실험 그래프(JevLab 등)의 노드·관계가 붙은 Person은 지우면 그쪽 선도 같이 사라져서 고치지 않고, 나머지 사람은 그대로 반영함. 건너뛴 사람과 닿는 `WORKED_WITH`도 생성·삭제 양쪽에서 건드리지 않고, 건너뛴 사람의 이벤트는 `sent`로 바꾸지 않음(잡은 것은 `pending`, `last_error=Crossing`으로 되돌리고 `failed`는 그대로). 연결을 정리하면 다음 실행이 반영함. 한 사람 때문에 다른 사람의 반영이 막히지 않음
     - 건너뛴 사람과 맺은 `WORKED_WITH`는 만들지도 지우지도 않고 그대로 둠. 그래서 건너뛴 사람의 연결을 정리하기 전에는 그 쌍의 협업 관계가 상대 쪽 변경(참여 삭제 등)을 반영하지 못할 수 있고, 정리한 뒤 남아 있는 이벤트로 다시 맞춰짐. 건너뛴 사람이 이번 배치에 이벤트가 없으면 건너뛰지 않으니(조회 대상이 아님) 이 경우에 해당하지 않음
   - 새로 이을 상대(협업 상대 Person 포함)가 그래프에 없으면 롤백하고 전체 교체로 넘어감. 새로 이을 끝점에 다른 그래프 라벨이 붙어 있으면 선을 만들지 않고 이번 실행 전체를 멈춤(전체 교체도 같은 이유로 멈추니 연결을 정리해야 함)

- 이벤트 내용(payload)은 쓰지 않고 "누가 바뀌었는지"만 본다. 그 사람의 지금 값은 스냅샷에서 `rules`로 다시 만들어서, 이벤트 순서가 섞이거나 같은 이벤트를 두 번 봐도 결과가 같다
- 사람만 고칠 때 Meta의 `data_version`을 새 값으로, `patched_at`을 지금으로 바꾼다. 전체 교체 때는 Meta를 새로 만들어 `patched_at`이 없어진다
- `graph-load-rds` 계정 권한 (관리자 계정으로 한 번). 없으면 경고만 찍고 전체 교체 방식으로 돈다

  ```sql
  GRANT USAGE ON SCHEMA ops TO graph_reader;
  GRANT SELECT (event_id, person_id, status, attempt_count, created_at, lease_token, lease_expires_at),
        UPDATE (status, attempt_count, locked_by, lease_token, lease_expires_at, last_error, sent_at)
    ON ops.outbox TO graph_reader;
  ```

- 수동 Job(`k8s/graph-reload-job.yaml`)은 `--outbox` 없이 전체 교체만 한다

## 기준값 (2026-12-03 RDS)

| 항목 | 값 |
|---|---|
| Person / Project / Client / Program / Skill / Domain / Role | 200 / 1,064 / 60 / 51 / 150 / 10 / 20 |
| PARTICIPATED_IN / PRE_HIRE_SERVED | 3,720 / 62 |
| HAS_SKILL / WORKED_WITH | 3,277 / 5,661 |
| FOR_CLIENT / IN_DOMAIN / IN_PROGRAM | 1,115 / 1,124 / 191 |
| 날짜 없는 참여 / 예정 종료 | 258 / 180 |
