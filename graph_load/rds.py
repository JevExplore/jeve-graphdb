"""RDS 테이블 읽기 (#31). 지금은 임시 파드에서 받은 CSV 폴더를 읽는다.

RDS는 클러스터 안에서만 접속돼서 읽기 전용 임시 파드로 테이블을 CSV로 받는다 (12/01 RDS·Neo4j 가이드 3-2 A).
파일 이름은 TABLES의 키 + .csv. person.csv에는 실명이 있어 레포 밖에 두고 적재가 끝나면 지운다.

    pod=pg-read-$(openssl rand -hex 4)   # 가이드 2절대로 띄운 뒤
    for t in $(python -m graph_load.rds); do
      kubectl -n p2-3 exec "$pod" -- sh -c 'PGOPTIONS="-c default_transaction_read_only=on" \
        psql -X -q -h "$PGHOST" -d "$PGDATABASE" -U "$PGUSER" -c "\\copy ($1) TO STDOUT WITH (FORMAT csv, HEADER)"' \
        sh "$(python -m graph_load.rds "$t")" > "$DIR/$t.csv"
    done
    kubectl -n p2-3 delete pod "$pod"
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


def read_csv_dir(folder):
    """CSV 폴더 → {표 이름: [행 dict]}. 빠진 파일이 있으면 멈춘다."""
    folder = Path(folder).expanduser()
    missing = [t for t in TABLES if not (folder / f"{t}.csv").exists()]
    if missing:
        raise SystemExit(f"{folder}에 없는 CSV: {', '.join(missing)}")
    out = {}
    for name in TABLES:
        with open(folder / f"{name}.csv", encoding="utf-8", newline="") as f:
            out[name] = list(csv.DictReader(f))
    return out


if __name__ == "__main__":  # 인자 없으면 표 이름 목록, 있으면 그 표의 SQL (위 셸 예시에서 씀)
    print(TABLES[sys.argv[1]] if len(sys.argv) > 1 else "\n".join(TABLES))
