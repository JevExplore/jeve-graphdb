"""RDS 테이블 읽기 (#31). 지금은 임시 파드에서 받은 CSV 폴더를 읽는다.

RDS는 클러스터 안에서만 접속돼서 읽기 전용 임시 파드로 테이블을 CSV로 받는다 (12/01 RDS·Neo4j 가이드 3-2 A).
파일 이름은 TABLES의 키 + .csv. person.csv에는 실명이 있어 레포 밖에 두고 적재가 끝나면 지운다.

    pod=pg-read-$(openssl rand -hex 4)   # 가이드 2절대로 띄운 뒤
    DIR=$(mktemp -d)                      # 매번 빈 새 폴더
    for t in $(python -m graph_load.rds); do
      kubectl -n p2-3 exec "$pod" -- sh -c 'PGOPTIONS="-c default_transaction_read_only=on" \
        psql -X -q -v ON_ERROR_STOP=1 -h "$PGHOST" -d "$PGDATABASE" -U "$PGUSER" \
        -c "\\copy ($1) TO STDOUT WITH (FORMAT csv, HEADER)"' \
        sh "$(python -m graph_load.rds "$t")" > "$DIR/$t.part" || { echo "$t 실패"; break; }
      mv "$DIR/$t.part" "$DIR/$t.csv"   # 다 받은 표만 .csv로. 중간에 멈추면 read_csv_dir가 빠진 표로 잡는다
    done
    kubectl -n p2-3 delete pod "$pod"

받다가 실패해 비거나 잘린 파일은 read_csv_dir가 헤더, 칸 수를 보고 멈춘다.
표마다 따로 받아서 받는 사이에 RDS가 바뀌면 표끼리 시점이 어긋날 수 있다. 클러스터 안(Job)에서는 read_live가 RDS를
하나의 읽기 전용 스냅샷(REPEATABLE READ)으로 직접 읽어 이 문제가 없다.
"""
import csv
import sys
from pathlib import Path

# 파일 이름 → 읽는 SQL. 적재에 쓰는 칸만 받는다
TABLES = {
    "person": "SELECT person_id, person_name, start_year, ax_start_year, revision FROM identity.person",
    "project": "SELECT project_id, name, client_id, domain_id, program_id, contract_start, contract_end, revision FROM master.project",
    "client": "SELECT client_id, name, display_name, abbr, dart_code, domain_id FROM master.client",
    "domain": "SELECT domain_id, name FROM master.domain",
    "program": "SELECT program_id, name, client_id, type FROM master.program",
    "tech": "SELECT tech_id, name, category FROM master.tech",
    "role": "SELECT role_id, name, role_group, full_name, ko_name FROM master.role",
    "participation": "SELECT participation_id, person_id, pre_hire, project_id, program_id, client_id, domain_id, "
                     "period_start, period_end, duration_months, period_end_type, publish_revision FROM final.participation",
    "participation_segment": "SELECT row_id, participation_id, segment_no, performed_project_name, period_start, period_end, "
                             "duration_months, period_end_type FROM final.participation_segment",
    "segment_role": "SELECT row_id, role_id FROM final.segment_role",
    "segment_tech": "SELECT row_id, tech_id FROM final.segment_tech",
    "person_tech": "SELECT person_id, tech_id, proficiency, project_count, declared, publish_revision FROM final.person_tech",
}


def columns(sql):
    """'SELECT a, b FROM t' → ['a', 'b']."""
    return [c.strip() for c in sql[len("SELECT "):sql.index(" FROM ")].split(",")]


def read_csv_dir(folder):
    """CSV 폴더 → {표 이름: [행 dict]}. 파일이 없거나, 헤더가 TABLES의 칸과 다르거나, 칸 수가 안 맞는 줄이 있으면 멈춘다."""
    folder = Path(folder).expanduser()
    missing = [t for t in TABLES if not (folder / f"{t}.csv").exists()]
    if missing:
        raise SystemExit(f"{folder}에 없는 CSV: {', '.join(missing)}")
    out = {}
    for name, sql in TABLES.items():
        with open(folder / f"{name}.csv", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f, strict=True)
            if reader.fieldnames != columns(sql):
                raise SystemExit(f"{name}.csv 헤더가 다름 (받다가 실패했을 수 있음): {reader.fieldnames}")
            rows = list(reader)
        if bad := next((i for i, row in enumerate(rows, start=2) if None in row or None in row.values()), None):
            raise SystemExit(f"{name}.csv {bad}번째 줄 칸 수가 다름")
        out[name] = rows
    return out


def stringify(value):
    """DB 값 → psql \\copy CSV와 같은 글자 (NULL은 빈 글자, boolean은 t/f, 날짜는 YYYY-MM-DD).
    CSV 경로와 같은 입력을 rules.py와 version() 해시가 보게 해서, 두 경로로 적재해도 같은 데이터면 같은 data_version이 나온다."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "t" if value else "f"
    return str(value)


def read_live_from(conn):
    """열린 연결 하나로 TABLES를 모두 읽는다. 연결이 이미 한 스냅샷(읽기 전용)이어야 표끼리 시점이 같다."""
    out = {}
    for name, sql in TABLES.items():
        names = columns(sql)
        with conn.cursor() as cur:
            cur.execute(sql)
            out[name] = [dict(zip(names, map(stringify, row))) for row in cur.fetchall()]
    return out


def read_live(conninfo=""):
    """RDS를 직접 읽는다. 접속 정보는 libpq 환경변수(PGHOST, PGDATABASE, PGUSER, PGPASSWORD)에서 받아 코드, 로그에 안 남는다.
    REPEATABLE READ + 읽기 전용 한 트랜잭션이라 jev 워커가 쓰는 중에도 표끼리 어긋나지 않는다."""
    import psycopg
    from psycopg import IsolationLevel

    with psycopg.connect(conninfo, options="-c default_transaction_read_only=on") as conn:
        conn.isolation_level = IsolationLevel.REPEATABLE_READ
        conn.read_only = True
        return read_live_from(conn)


if __name__ == "__main__":  # 인자 없으면 표 이름 목록, 있으면 그 표의 SQL (위 셸 예시에서 씀)
    print(TABLES[sys.argv[1]] if len(sys.argv) > 1 else "\n".join(TABLES))
