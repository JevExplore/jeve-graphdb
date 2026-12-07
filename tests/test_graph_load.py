"""RDS 행 → 그래프 규칙 (graph_load). DB 없이 돈다."""
from datetime import date

import pytest

from graph_load import load, outbox, rules
from graph_load.compare import diff, save, to_file
from graph_load.rds import TABLES, columns, read_csv_dir, read_live_from, stringify


def part(pid="V0001-001", person="V0001", project="P0001", start="2024-01-01", end="2024-03-31", pre_hire="f",
         client="C0001", months="3", end_type="recorded"):
    return {"participation_id": pid, "person_id": person, "pre_hire": pre_hire, "project_id": project, "program_id": "",
            "client_id": client, "domain_id": "D0001", "period_start": start, "period_end": end,
            "duration_months": months, "period_end_type": end_type, "publish_revision": "1"}


def seg(row_id, pid="V0001-001", no=1, start="2024-01-01", end="2024-03-31"):
    return {"row_id": row_id, "participation_id": pid, "segment_no": str(no), "performed_project_name": "",
            "period_start": start, "period_end": end, "duration_months": "", "period_end_type": "recorded"}


def test_participation_segments_in_order():
    segments = [seg("V0001-002", no=2, start="2024-02-01"), seg("V0001-001", no=1, end="2024-01-31")]
    e = rules.participation(part(), segments, {"V0001-001": ["R0003"], "V0001-002": ["R0013", "R0003"]},
                            {"V0001-002": ["S0002", "S0001"]})
    assert (e["type"], e["source"], e["target"]) == ("PARTICIPATED_IN", "V0001", "P0001")
    p = e["props"]
    assert p["seg_row_ids"] == p["source_row_ids"] == ["V0001-001", "V0001-002"]
    assert p["seg_starts"] == [date(2024, 1, 1), date(2024, 2, 1)]
    assert p["seg_role_ids"] == ["R0003", "R0003,R0013"] and p["seg_tech_ids"] == ["", "S0001,S0002"]
    assert p["role_ids"] == ["R0003", "R0013"] and p["tech_ids"] == ["S0001", "S0002"]
    assert p["days"] == 91 and p["segment_count"] == 2
    assert "duration_months" not in p  # 날짜가 있으면 개월 수는 안 넣는다


def test_undated_participation_keeps_months_only():
    e = rules.participation(part(start="", end="", months="18"), [seg("V0001-001", start="", end="")], {}, {})
    p = e["props"]
    assert p["duration_months"] == 18
    assert not {"start", "end", "days", "seg_starts", "seg_ends"} & p.keys()


def test_one_undated_segment_drops_segment_dates():
    segments = [seg("V0001-001"), seg("V0001-002", no=2, start="", end="")]
    p = rules.participation(part(), segments, {}, {})["props"]
    assert "seg_starts" not in p and "seg_ends" not in p and p["start"] == date(2024, 1, 1)


def test_pre_hire_goes_to_client_with_domain():
    e = rules.participation(part(pre_hire="t", project=""), [seg("V0001-001")], {}, {})
    assert (e["type"], e["target"], e["props"]["domain_id"]) == ("PRE_HIRE_SERVED", "C0001", "D0001")


def test_participation_without_target_is_skipped():
    got = rules.build({**empty_tables(), "participation": [part(project="")], "participation_segment": []})
    assert got["skipped"] == [{"participation_id": "V0001-001", "why": "이을 프로젝트·고객사 없음"}]


def test_worked_with_overlap_and_same_project_twice():
    rows = [part("V0001-001", "V0001", start="2024-01-01", end="2024-01-10"),
            part("V0001-002", "V0001", start="2024-01-08", end="2024-01-20"),
            part("V0002-001", "V0002", start="2024-01-05", end="2024-01-31"),
            part("V0003-001", "V0003", start="2024-02-01", end="2024-02-10"),
            part("V0004-001", "V0004", start="", end="")]
    joins = [rules.participation(r, [], {}, {}) for r in rows]
    [w] = rules.worked_with(joins)
    assert (w["source"], w["target"]) == ("V0001", "V0002")
    assert w["props"] == {"project_ids": ["P0001"], "starts": [date(2024, 1, 5)], "ends": [date(2024, 1, 20)],
                          "shared_project_count": 1, "overlap_days": 16}


def test_in_program_order_by_contract_start_then_code():
    projects = [{"project_id": "P0003", "program_id": "B0001", "contract_start": "2021-01-01"},
                {"project_id": "P0002", "program_id": "B0001", "contract_start": "2020-01-01"},
                {"project_id": "P0001", "program_id": "B0001", "contract_start": "2021-01-01"},
                {"project_id": "P0004", "program_id": "", "contract_start": "2019-01-01"}]
    got = [(e["source"], e["props"]["order"]) for e in rules.in_program(projects)]
    assert got == [("P0002", 1), ("P0001", 2), ("P0003", 3)]


def test_client_names_and_empty_values():
    n = rules.client({"client_id": "C0002", "name": "에스케이브로드밴드", "display_name": "SK브로드밴드",
                      "abbr": "", "dart_code": "00243988", "domain_id": "D0001"})
    assert n["props"] == {"id": "C0002", "name": "에스케이브로드밴드", "official_name": "SK브로드밴드", "dart_code": "00243988"}


def test_diff_ignores_code_order_but_not_values():
    def graph(roles, seg_roles, projects, starts):
        return {"nodes": [{"label": "Person", "props": {"id": "V0001"}}],
                "edges": [{"type": "PARTICIPATED_IN", "source": "V0001", "target": "P0001",
                           "props": {"participation_id": "V0001-001", "role_ids": roles, "seg_role_ids": seg_roles}},
                          {"type": "WORKED_WITH", "source": "V0001", "target": "V0002",
                           "props": {"project_ids": projects, "starts": starts, "ends": starts}}]}
    a = graph(["R2", "R1"], ["R2,R1"], ["P2", "P1"], ["2020-02-01", "2020-01-01"])
    assert diff(a, graph(["R1", "R2"], ["R1,R2"], ["P1", "P2"], ["2020-01-01", "2020-02-01"])) == []
    assert diff(a, graph(["R1", "R2"], ["R1,R2"], ["P1", "P2"], ["2020-02-01", "2020-01-01"]))


def test_to_file_turns_dates_into_text():
    got = to_file({"nodes": [rules.person({"person_id": "V0001", "person_name": "가", "start_year": "20000403",
                                           "ax_start_year": "2010-01-04"})], "edges": []})
    assert got["nodes"][0]["props"] == {"id": "V0001", "name": "가", "start_year": {"$date": "2000-04-03"},
                                        "ax_start_year": {"$date": "2010-01-04"}}


def test_diff_catches_text_dates_duplicates_and_uneven_arrays():
    def graph(start, skills=1, ends=("2020-01-31",)):
        return {"nodes": [{"label": "Person", "props": {"id": "V0001", "start_year": start}}],
                "edges": [{"type": "HAS_SKILL", "source": "V0001", "target": "S0001", "props": {}}] * skills
                         + [{"type": "WORKED_WITH", "source": "V0001", "target": "V0002",
                             "props": {"project_ids": ["P1"], "starts": ["2020-01-01"], "ends": list(ends)}}]}
    base = graph({"$date": "2000-01-01"})
    assert diff(base, graph("2000-01-01"))  # 날짜와 같은 글자
    assert diff(base, graph({"$date": "2000-01-01"}, skills=2))
    assert diff(base, graph({"$date": "2000-01-01"}, ends=("2020-01-31", "2020-02-01")))


def test_diff_hides_person_values():
    a = {"nodes": [{"label": "Person", "props": {"id": "V0001", "name": "홍길동"}}], "edges": []}
    b = {"nodes": [{"label": "Person", "props": {"id": "V0001", "name": "김철수"}}], "edges": []}
    lines = diff(a, b)
    assert lines and not any("홍길동" in line or "김철수" in line for line in lines)


def write_csvs(folder, override=None):
    for name, sql in TABLES.items():
        text = (override or {}).get(name, ",".join(columns(sql)) + "\n")
        (folder / f"{name}.csv").write_text(text, encoding="utf-8")


def test_read_csv_dir_stops_on_broken_files(tmp_path):
    write_csvs(tmp_path)
    assert read_csv_dir(tmp_path)["person"] == []
    write_csvs(tmp_path, {"person": ""})  # 받다가 실패해 빈 파일
    with pytest.raises(SystemExit):
        read_csv_dir(tmp_path)
    write_csvs(tmp_path, {"domain": "domain_id,name\nD0001\n"})  # 칸이 모자란 줄
    with pytest.raises(SystemExit):
        read_csv_dir(tmp_path)


class FakeTx:
    def __init__(self, crossing=0, missing_endpoints=0, other_graph_endpoints=0, missing_ids=(), blocked_people=()):
        self.crossing, self.missing_endpoints, self.other_graph_endpoints = crossing, missing_endpoints, other_graph_endpoints
        self.blocked_people = set(blocked_people)  # 실험 그래프와 이어진 사람 (patch가 건너뜀)
        self.missing_ids = set(missing_ids)  # 지정하면 이 id만 그래프에 없는 것으로 (missing_endpoints는 모든 조회에서 하나씩 빠짐)
        self.cyphers, self.calls, self.endpoint_checks, self._last = [], [], [], {"n": crossing}

    def run(self, cypher, **params):
        self.cyphers.append(cypher)
        self.calls.append((cypher, params))
        if "RETURN DISTINCT p.id AS id" in cypher:  # 실험 그래프와 이어진 사람 조회
            self._rows = [{"id": i} for i in params.get("ids", []) if i in self.blocked_people]
            return self
        if "AS found" in cypher:  # 부분 적재의 끝점 확인: (라벨, 찾을 id들)
            ids = params.get("ids", [])
            self.endpoint_checks.append((cypher.split(")")[0].split(":")[-1], ids))
            found = max(0, len(set(ids) - self.missing_ids) - self.missing_endpoints)
            self._last = {"found": found, "managed": found - self.other_graph_endpoints}
        else:
            self._last = {"n": self.crossing}
        return self

    def single(self):
        return self._last

    def __iter__(self):
        return iter(self._rows)

    def consume(self):
        pass


class FakeSession(FakeTx):
    def __init__(self, tx):
        super().__init__()
        self.tx = tx

    def execute_write(self, work, *args):
        return work(self.tx, *args)


def test_write_replaces_in_one_transaction():
    tx = FakeTx()
    session = FakeSession(tx)
    graph = {"nodes": [rules.domain({"domain_id": "D0001", "name": "통신"})], "edges": []}
    load.write(session, graph, {"base_date": "2026-12-01"}, None)
    assert session.cyphers == load.SCHEMA  # 세션에서 바로 도는 건 제약, 색인뿐
    assert "DELETE r" in tx.cyphers[1] and "DELETE n" in tx.cyphers[2] and "CREATE (m:Meta" in tx.cyphers[-1]
    assert not any("DETACH" in c for c in tx.cyphers)  # 남은 선이 있으면 노드 삭제가 실패해 롤백되게


def test_write_needs_embeddings_argument():
    """임베딩을 빠뜨린 호출은 바로 실패한다. 조용히 적재되면 새 프로젝트를 벡터로 못 찾는다 (#135)."""
    with pytest.raises(TypeError):
        load.write(FakeSession(FakeTx()), {"nodes": [], "edges": []}, {"base_date": "2026-12-01"})


def test_write_stops_on_edge_without_node():
    tx = FakeTx()
    graph = {"nodes": [rules.person({"person_id": "V0001", "person_name": "가", "start_year": "", "ax_start_year": ""})],
             "edges": [rules.edge("PARTICIPATED_IN", "V0001", "P9999")]}
    with pytest.raises(load.Broken):
        load.write(FakeSession(tx), graph, {"base_date": "2026-12-01"}, None)
    assert tx.cyphers == []


def test_write_stops_when_other_graph_is_attached():
    tx = FakeTx(crossing=3)
    with pytest.raises(load.Crossing):
        load.write(FakeSession(tx), {"nodes": [], "edges": []}, {"base_date": "2026-12-01"}, None)
    assert not any("DELETE" in c for c in tx.cyphers)


def test_save_is_owner_only(tmp_path):
    path = tmp_path / "graph.json"
    path.write_text("{}")
    path.chmod(0o644)
    save(path, {"nodes": [], "edges": []})
    assert path.stat().st_mode & 0o777 == 0o600


def empty_tables():
    return {k: [] for k in ("person", "project", "client", "domain", "program", "tech", "role", "participation",
                            "participation_segment", "segment_role", "segment_tech", "person_tech")}


def test_stringify_matches_psql_csv_text():
    assert [stringify(v) for v in (None, True, False, date(2024, 1, 2), 12, "가")] == ["", "t", "f", "2024-01-02", "12", "가"]


class FakeCursor:
    def __init__(self, rows):
        self.rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def execute(self, sql):
        self.sql = sql

    def fetchall(self):
        return self.rows[self.sql]


class FakeConn:
    def __init__(self, rows):
        self.rows = rows

    def cursor(self):
        return FakeCursor(self.rows)


def test_read_live_gives_same_tables_as_csv(tmp_path):
    rows = {sql: [] for sql in TABLES.values()}
    rows[TABLES["domain"]] = [("D0001", "통신")]
    rows[TABLES["participation"]] = [("V0001-001", "V0001", False, "P0001", None, "C0001", "D0001",
                                      date(2024, 1, 1), date(2024, 3, 31), None, "recorded", 3)]
    live = read_live_from(FakeConn(rows))
    write_csvs(tmp_path, {
        "domain": "domain_id,name\nD0001,통신\n",
        "participation": ",".join(columns(TABLES["participation"])) + "\n"
                         "V0001-001,V0001,f,P0001,,C0001,D0001,2024-01-01,2024-03-31,,recorded,3\n",
    })
    from_csv = read_csv_dir(tmp_path)
    assert live == from_csv  # 값이 CSV와 같아야 같은 data_version
    assert load.version(live, load.DATA_TABLES) == load.version(from_csv, load.DATA_TABLES)


class MetaSession(FakeSession):
    def __init__(self, tx, meta):
        super().__init__(tx)
        self.meta = meta

    def run(self, cypher, **params):
        self.cyphers.append(cypher)
        self.last = cypher
        return self

    def single(self):
        return self.meta


INFO = {"data_version": "d1", "master_version": "m1", "person_version": "p1", "base_date": "2026-12-01"}


SAME = {"data": "d1", "master": "m1", "person": "p1", "base": "2026-12-01", "model": load.embed.EMBED_MODEL}


def test_needs_load_false_when_meta_is_same():
    assert load.needs_load(MetaSession(FakeTx(), SAME), INFO) is False


def test_needs_load_when_any_version_differs_or_meta_missing_or_forced():
    for meta in ({**SAME, "data": "d2"},
                 {**SAME, "master": "m2"},
                 {**SAME, "base": "2026-12-02"},  # base_date는 해시에 없어서 따로 봐야 함
                 {**SAME, "data": None, "master": None},  # 버전 없는 옛 적재
                 {**SAME, "model": None},  # 임베딩 도입 전에 적재한 그래프 (버전은 같지만 벡터가 없음)
                 {**SAME, "model": "other-model"},
                 None):
        assert load.needs_load(MetaSession(FakeTx(), meta), INFO) is True
    assert load.needs_load(MetaSession(FakeTx(), SAME), INFO, force=True) is True


def run_main(monkeypatch, *args):
    monkeypatch.setattr("sys.argv", ["load", *args])
    load.main()


def test_main_stops_on_empty_required_tables_before_touching_neo4j(tmp_path, monkeypatch):
    write_csvs(tmp_path)  # 표는 다 있지만 행이 없음 (빈 DB를 가리킨 경우와 같다)
    with pytest.raises(SystemExit) as stop:
        run_main(monkeypatch, str(tmp_path), "--base-date", "2026-12-01", "--uri", "bolt://x", "--yes")
    assert "필수 표가 비어" in str(stop.value) and "person" in str(stop.value) and "participation" in str(stop.value)


def test_live_dry_run_also_stops_on_empty_participation(tmp_path, monkeypatch):
    write_csvs(tmp_path)
    tables = read_csv_dir(tmp_path)
    tables["person"] = [{"person_id": "V0001", "person_name": "a", "start_year": "", "ax_start_year": "", "revision": "1"}]
    monkeypatch.setattr(load, "read_live", lambda: tables)  # 인물만 있고 확정 이력이 없는 RDS
    with pytest.raises(SystemExit) as stop:
        run_main(monkeypatch, "--live", "--base-date", "2026-12-01", "--dry-run")
    assert "participation" in str(stop.value)


def test_csv_dry_run_allows_partial_tables(tmp_path, monkeypatch, capsys):
    write_csvs(tmp_path)
    run_main(monkeypatch, str(tmp_path), "--base-date", "2026-12-01", "--dry-run")  # 건수 확인은 일부 표만 있어도 된다
    assert "Meta" in capsys.readouterr().out


def test_base_date_accepts_jev_format_and_is_stored_as_iso(tmp_path, monkeypatch, capsys):
    write_csvs(tmp_path)
    run_main(monkeypatch, str(tmp_path), "--base-date", "20261201", "--dry-run")  # jev의 JEVE_AS_OF 형식
    assert "'base_date': '2026-12-01'" in capsys.readouterr().out


def full_tables(project_client="C0001"):
    """필수 표가 다 차 있는 최소 입력. project_client를 없는 고객사로 주면 양 끝 노드가 없는 선이 생긴다."""
    tables = empty_tables()
    tables["person"] = [{"person_id": "V0001", "person_name": "가", "start_year": "2015-01-01", "ax_start_year": "", "revision": "1"}]
    tables["client"] = [{"client_id": "C0001", "name": "c", "display_name": "", "abbr": "", "dart_code": "", "domain_id": "D0001"}]
    tables["domain"] = [{"domain_id": "D0001", "name": "d"}]
    tables["program"] = [{"program_id": "G0001", "name": "g", "client_id": "C0001", "type": "x"}]
    tables["tech"] = [{"tech_id": "T0001", "name": "t", "category": "c"}]
    tables["role"] = [{"role_id": "R0001", "name": "r", "role_group": "g", "full_name": "", "ko_name": ""}]
    tables["project"] = [{"project_id": "P0001", "name": "n", "client_id": project_client, "domain_id": "D0001", "program_id": "",
                          "contract_start": "2024-01-01", "contract_end": "2024-12-31", "revision": "1"}]
    tables["participation"] = [part()]
    return tables


def test_live_dry_run_passes_with_full_tables(monkeypatch, capsys):
    monkeypatch.setattr(load, "read_live", lambda: full_tables())
    run_main(monkeypatch, "--live", "--base-date", "2026-12-01", "--dry-run")
    assert "Meta" in capsys.readouterr().out


def test_live_dry_run_fails_on_broken_edge_like_a_real_load(tmp_path, monkeypatch):
    monkeypatch.setattr(load, "read_live", lambda: full_tables(project_client="C9999"))
    out = tmp_path / "built.json"
    with pytest.raises(load.Broken):
        run_main(monkeypatch, "--live", "--base-date", "2026-12-01", "--dry-run", "--out", str(out))
    assert not out.exists()  # 실패하면 실명이 든 파일을 남기지 않는다


# ---------------------------------------------------------------- ops.outbox 반영 (#163)

FULL_META = {**SAME, "stale": False, "partial": False}


def test_plan_patches_people_only_when_data_changed_with_events():
    changed = {**FULL_META, "data": "old"}
    assert load.plan(changed, INFO, {"V0001"}) == "people"
    assert load.plan(changed, INFO, set()) == "full"  # 이벤트 없이 바뀐 데이터는 전체로 맞춤
    assert load.plan(changed, INFO, None) == "full"   # outbox를 못 읽은 경우
    assert load.plan(FULL_META, INFO, {"V0001"}) == "none"  # 전체 적재 직후 동일 해시 (이벤트만 sent)


def test_plan_repatches_when_previous_load_was_partial_even_if_hash_matches():
    partial = {**FULL_META, "partial": True}
    assert load.plan(partial, INFO, {"V0002"}) == "people"  # 이전 부분 적재에 B 변경이 해시로만 포함됐을 수 있음
    assert load.plan(partial, INFO, set()) == "none"
    assert load.needs_load(MetaSession(FakeTx(), partial), INFO) is True  # 부분 적재 뒤 수동 Job은 전체 적재


def test_plan_full_when_person_values_changed_even_with_events():
    """이름 정정은 이벤트가 없다. 다른 사람의 이벤트로 부분 적재하면 data_version만 새로 기록돼 다음 주기에 가려지므로 전체로 맞춘다."""
    assert load.plan({**FULL_META, "data": "old", "person": "old"}, INFO, {"V0001"}) == "full"
    assert load.plan({**FULL_META, "person": None}, INFO, {"V0001"}) == "full"  # person_version 도입 전 적재는 한 번 전체로


def test_adopt_person_version_records_hash_only_when_graph_is_already_latest():
    """person_version 도입 전 그래프(Meta에 없음)는 다른 버전이 다 같으면 전체 교체 없이 해시만 기록한다."""
    latest = {"data": "d1", "master": "m1", "base": "2026-12-01", "model": load.embed.EMBED_MODEL, "partial": False}
    current = {**FULL_META, "person": None}
    session = MetaSession(FakeTx(), latest)
    assert load.adopt_person_version(session, current, INFO) is True
    assert current["person"] == "p1"  # 이어서 plan이 전체 교체를 고르지 않음
    assert load.plan(current, INFO, set()) == "none"
    assert any("SET m.person_version" in c for c in session.cyphers)


def test_adopt_person_version_does_nothing_when_graph_is_not_latest_or_has_it():
    latest = {"data": "d1", "master": "m1", "base": "2026-12-01", "model": load.embed.EMBED_MODEL, "partial": False}
    behind = MetaSession(FakeTx(), {**latest, "data": "old"})
    current = {**FULL_META, "person": None}
    assert load.adopt_person_version(behind, current, INFO) is False and current["person"] is None  # 데이터가 다르면 전체 교체로
    assert load.plan(current, INFO, set()) == "full"
    assert load.adopt_person_version(MetaSession(FakeTx(), latest), {**FULL_META, "person": None}, INFO, force=True) is False
    assert load.adopt_person_version(MetaSession(FakeTx(), latest), {**FULL_META}, INFO) is False  # 이미 있음
    assert load.adopt_person_version(MetaSession(FakeTx(), latest), None, INFO) is False  # Meta 없음
    assert not any("SET m.person_version" in c for c in behind.cyphers)


def test_plan_applies_failed_and_unclaimed_people_like_claimed_ones():
    """failed·미확보 이벤트의 사람은 people_to_apply가 합쳐서 넘기므로 plan은 사람 집합 하나만 본다."""
    partial = {**FULL_META, "partial": True}
    assert load.plan(partial, INFO, {"V0002"}) == "people"  # 부분 적재 뒤 해시가 같아도 그 사람은 다시 고침
    assert load.plan(FULL_META, INFO, {"V0002"}) == "none"  # 수동 Job으로 이미 최신 전체 적재면 다시 교체하지 않음


def test_meta_person_version_follows_person_values_only():
    tables = two_people_tables()
    base = load.meta(tables, "2026-12-01")["person_version"]
    tables["person"][0]["revision"] = "9"  # 게시마다 오르는 값은 Person 노드에 안 쓰여서 무관
    assert load.meta(tables, "2026-12-01")["person_version"] == base
    tables["person"][1]["person_name"] = "다른이름"
    assert load.meta(tables, "2026-12-01")["person_version"] != base


def test_plan_full_when_master_base_model_meta_stale_or_forced():
    for meta in ({**FULL_META, "data": "old", "master": "m2"},
                 {**FULL_META, "data": "old", "base": "2026-12-02"},
                 {**FULL_META, "data": "old", "model": "other"},
                 {**FULL_META, "data": "old", "stale": True},
                 None):
        assert load.plan(meta, INFO, {"V0001"}) == "full"
    assert load.plan({**FULL_META, "data": "old"}, INFO, {"V0001"}, force=True) == "full"


def two_people_tables():
    tables = full_tables()
    tables["person"].append({"person_id": "V0002", "person_name": "나", "start_year": "", "ax_start_year": "", "revision": "1"})
    tables["participation"].append(part(pid="V0002-001", person="V0002", start="2024-02-01", end="2024-05-31"))
    tables["participation_segment"] = [seg("V0001-001"), seg("V0002-001", pid="V0002-001", start="2024-02-01", end="2024-05-31")]
    tables["person_tech"] = [{"person_id": "V0002", "tech_id": "T0001", "proficiency": "중", "project_count": "1",
                              "declared": "f", "publish_revision": "1"}]
    return tables


def test_person_rows_takes_their_edges_and_both_sides_of_worked_with():
    graph = rules.build(two_people_tables())
    nodes, edges = load.person_rows(graph, {"V0002"})
    assert [n["props"]["id"] for n in nodes] == ["V0002"]
    assert sorted((e["type"], e["source"], e["target"]) for e in edges) == [
        ("HAS_SKILL", "V0002", "T0001"), ("PARTICIPATED_IN", "V0002", "P0001"), ("WORKED_WITH", "V0001", "V0002")]


def test_patch_rewrites_only_given_people_in_one_transaction():
    tx = FakeTx()
    graph = rules.build(two_people_tables())
    changed, edges, blocked = load.patch(tx, graph, {"V0002", "V0009"}, INFO)  # V0009는 RDS에서 사라진 사람
    assert (changed, edges, blocked) == (1, 3, set())
    assert "OPTIONAL MATCH (p)--(o)" in tx.cyphers[0]
    assert any("DELETE r" in c for c in tx.cyphers)
    assert any("WORKED_WITH" in c for c in tx.cyphers)
    assert any("MERGE (n:Person" in c for c in tx.cyphers)
    assert any("MATCH (n:Person) WHERE n.id IN $ids DELETE n" in c for c in tx.cyphers)
    assert "m.data_version" in tx.cyphers[-1]
    assert not any("DETACH" in c for c in tx.cyphers)


def test_patch_skips_only_people_attached_to_experimental_graph():
    """V0002만 실험 그래프와 이어져 있으면 V0002와 V0001-V0002 WORKED_WITH는 건드리지 않고 V0001만 고친다."""
    tx = FakeTx(blocked_people={"V0002"})
    graph = rules.build(two_people_tables())
    changed, edges, blocked = load.patch(tx, graph, {"V0001", "V0002"}, INFO)
    assert blocked == {"V0002"}
    assert changed == 1  # V0001만
    assert edges == 1    # V0001의 PARTICIPATED_IN만 (V0001-V0002 WORKED_WITH 제외)
    # WORKED_WITH 삭제에서 건너뛴 사람(V0002)과의 선은 유지
    ww_del = next((c, p) for c, p in tx.calls if "WORKED_WITH" in c and "DELETE r" in c)
    assert "NOT (o.id IN $blocked)" in ww_del[0] and ww_del[1]["blocked"] == ["V0002"]
    # V0002는 끝점 검사·선 생성 어디에도 포함되지 않음 (V0002 자체에 실험 라벨이 있어도 V0001 배치가 막히지 않음)
    assert all("V0002" not in ids for _, ids in tx.endpoint_checks)
    assert not any("CREATE (a)-[e:WORKED_WITH]" in c for c in tx.cyphers)
    merged = [c for c in tx.cyphers if "MERGE (n:Person" in c]
    assert merged  # 나머지는 고침


def test_patch_writes_nothing_when_everyone_is_attached_to_experimental_graph():
    tx = FakeTx(blocked_people={"V0002"})
    graph = rules.build(two_people_tables())
    assert load.patch(tx, graph, {"V0002"}, INFO) == (0, 0, {"V0002"})
    assert len(tx.cyphers) == 1  # 조회만 하고 지우기, Meta 갱신은 안 함
    assert not any("DELETE" in c or "SET m." in c for c in tx.cyphers)


def test_patch_raises_missing_endpoint_when_master_node_absent():
    tx = FakeTx(missing_endpoints=1)
    graph = rules.build(two_people_tables())
    with pytest.raises(load.MissingEndpoint):
        load.patch(tx, graph, {"V0002"}, INFO)
    assert not any("DELETE" in c for c in tx.cyphers)  # 쓰기 전에 롤백·전체 적재 전환 신호


def test_patch_checks_collaborator_person_but_not_the_ones_it_writes():
    """협업 상대 Person(V0001)이 그래프에 있어야 WORKED_WITH가 만들어지므로 확인한다. 이번에 쓰는 V0002는 확인하지 않는다."""
    tx = FakeTx()
    graph = rules.build(two_people_tables())
    load.patch(tx, graph, {"V0002"}, INFO)
    assert ("Person", ["V0001"]) in tx.endpoint_checks
    assert all("V0002" not in ids for _, ids in tx.endpoint_checks)


def test_patch_raises_missing_endpoint_when_collaborator_person_is_new():
    """확보한 뒤 새로 게시된 협업 상대는 스냅샷에는 있어도 그래프에는 없다. 건너뛰지 말고 전체 적재로 넘긴다 (이벤트를 sent로 하지 않음).
    프로젝트·기술은 있고 협업 상대 Person(V0001)만 없는 경우를 따로 본다."""
    tx = FakeTx(missing_ids={"V0001"})
    graph = rules.build(two_people_tables())
    with pytest.raises(load.MissingEndpoint, match="Person 노드"):
        load.patch(tx, graph, {"V0002"}, INFO)
    assert not any("DELETE" in c for c in tx.cyphers)


def test_patch_stops_when_new_edge_would_touch_experimental_node():
    """연결할 끝점이 다른 그래프 라벨(:Project:JevLab 등)을 함께 갖고 있으면 선을 만들지 않고 멈춘다."""
    tx = FakeTx(other_graph_endpoints=1)
    graph = rules.build(two_people_tables())
    with pytest.raises(load.Crossing):
        load.patch(tx, graph, {"V0002"}, INFO)
    assert not any("DELETE" in c for c in tx.cyphers)


class FakeClaim:
    def __init__(self, people, failed=(), unclaimed=()):
        self.people, self.count, self.done = people, len(people), []
        self.failed, self.unclaimed = list(failed), set(unclaimed)  # failed: [(event_id, person_id)]

    def failed_events(self):
        return self.failed

    def unclaimed_people(self):
        return self.unclaimed

    def finish(self, ok, error=None, reconciled_failed_ids=(), skip_people=()):
        self.done.append((ok, error, list(reconciled_failed_ids), set(skip_people)))

    def close(self):
        pass


def test_outbox_needs_live(tmp_path, monkeypatch):
    write_csvs(tmp_path)
    with pytest.raises(SystemExit) as stop:
        run_main(monkeypatch, str(tmp_path), "--outbox", "--base-date", "2026-12-01", "--uri", "bolt://x", "--yes")
    assert "--outbox" in str(stop.value)


def test_outbox_events_are_released_when_load_fails(monkeypatch):
    claim = FakeClaim({"V0001"})
    monkeypatch.setattr(load.outbox, "claim", lambda: claim)
    monkeypatch.setattr(load, "read_live", lambda: full_tables(project_client="C9999"))  # 선이 깨져서 멈춤
    with pytest.raises(load.Broken):
        run_main(monkeypatch, "--live", "--outbox", "--base-date", "2026-12-01", "--uri", "bolt://x", "--yes")
    assert claim.done == [(False, "Broken", [], set())]


def test_outbox_is_not_claimed_on_dry_run(monkeypatch):
    monkeypatch.setattr(load.outbox, "claim", lambda: pytest.fail("dry-run은 RDS에 안 씀"))
    monkeypatch.setattr(load, "read_live", lambda: full_tables())
    run_main(monkeypatch, "--live", "--outbox", "--base-date", "2026-12-01", "--dry-run")


class RecordingConn:
    def __init__(self):
        self.calls = []

    def transaction(self):
        import contextlib
        return contextlib.nullcontext()

    def execute(self, sql, params=None):
        self.calls.append((sql, params))
        return self

    def fetchall(self):
        return []


def test_claim_caps_attempts_for_expired_leases_too():
    """작업이 제한 시간으로 끊겨 finish를 못 부르면 이벤트가 sending에 남는다. 상한에 닿은 건 다시 잡지 않고 failed로."""
    conn = RecordingConn()
    outbox.claim_from(conn)
    sql, params = conn.calls[0]
    assert params["max"] == outbox.MAX_ATTEMPTS
    assert "attempt_count >= %(max)s" in sql and "attempt_count < %(max)s" in sql
    assert "'failed'" in sql.split("picked AS")[0]


def test_people_to_apply_merges_claimed_failed_and_unclaimed_people():
    """잡은 이벤트 + failed 이벤트(재시도 상한) + 스냅샷 뒤에도 안 잡힌 pending 이벤트의 사람을 한 번에 고친다."""
    claim = FakeClaim({"V0001"}, failed=[("e1", "V0002")], unclaimed={"V0003"})
    assert load.people_to_apply(claim, claim.failed) == {"V0001", "V0002", "V0003"}
    assert load.people_to_apply(FakeClaim(set()), []) == set()


def test_failed_events_are_passed_to_run_and_marked_sent_after(monkeypatch):
    """A 부분 적재 뒤 B 이벤트가 장애로 failed → 복구 뒤 실행. failed 이벤트의 사람을 run에 넘기고(전체 적재를 강제하지 않음),
    성공하면 그 이벤트를 sent로 돌린다."""
    claim = FakeClaim(set(), failed=[("e1", "V0002"), ("e2", "V0002")])
    monkeypatch.setattr(load.outbox, "claim", lambda: claim)
    seen = {}
    monkeypatch.setattr(load, "run", lambda args, claimed=None, failed=(): seen.update(force=args.force, failed=list(failed)))
    run_main(monkeypatch, "--live", "--outbox", "--base-date", "2026-12-01", "--uri", "bolt://x", "--yes")
    assert seen == {"force": False, "failed": [("e1", "V0002"), ("e2", "V0002")]}
    assert claim.done == [(True, None, ["e1", "e2"], set())]


def test_no_failed_events_keep_normal_flow(monkeypatch):
    claim = FakeClaim({"V0001"})
    monkeypatch.setattr(load.outbox, "claim", lambda: claim)
    seen = {}
    monkeypatch.setattr(load, "run", lambda args, claimed=None, failed=(): seen.update(force=args.force, failed=list(failed)))
    run_main(monkeypatch, "--live", "--outbox", "--base-date", "2026-12-01", "--uri", "bolt://x", "--yes")
    assert seen == {"force": False, "failed": []}
    assert claim.done == [(True, None, [], set())]


def test_events_of_people_skipped_for_experimental_graph_are_not_marked_sent(monkeypatch):
    """실험 그래프와 이어져 건너뛴 사람의 이벤트(잡은 것, failed인 것)는 sent로 안 바꾼다. 나머지는 바꾼다."""
    claim = FakeClaim({"V0001", "V0002"}, failed=[("e1", "V0002"), ("e2", "V0003")])
    monkeypatch.setattr(load.outbox, "claim", lambda: claim)
    monkeypatch.setattr(load, "run", lambda args, claimed=None, failed=(): {"V0002"})
    run_main(monkeypatch, "--live", "--outbox", "--base-date", "2026-12-01", "--uri", "bolt://x", "--yes")
    assert claim.done == [(True, None, ["e1", "e2"], {"V0002"})]  # finish가 skip_people로 V0002를 거른다


def test_failed_events_stay_failed_when_load_fails(monkeypatch):
    claim = FakeClaim(set(), failed=[("e1", "V0002")])
    monkeypatch.setattr(load.outbox, "claim", lambda: claim)
    monkeypatch.setattr(load, "run", lambda args, claimed=None, failed=(): (_ for _ in ()).throw(RuntimeError("neo4j down")))
    with pytest.raises(RuntimeError):
        run_main(monkeypatch, "--live", "--outbox", "--base-date", "2026-12-01", "--uri", "bolt://x", "--yes")
    assert claim.done == [(False, "RuntimeError", [], set())]  # sent로 돌리지 않는다


def test_claim_marks_reconciled_failed_events_sent_only_if_still_failed_and_not_skipped():
    conn = RecordingConn()
    outbox.Claim(conn, "token", set(), 0).finish(True, reconciled_failed_ids=["e1", "e2"], skip_people=["V0002"])
    release, sent, reconciled = conn.calls[-3:]
    assert "person_id = ANY(%(skip)s)" in release[0] and release[1]["skip"] == ["V0002"]  # 건너뛴 사람의 잡은 이벤트는 되돌림
    assert "status = 'sent'" in sent[0]
    sql, params = reconciled
    assert params == {"ids": ["e1", "e2"], "skip": ["V0002"]}
    assert "status = 'failed'" in sql and "person_id <> ALL(%(skip)s)" in sql  # 그 사이 다시 잡힌 이벤트, 건너뛴 사람은 건드리지 않는다


def test_claim_without_skipped_people_does_not_release_anything():
    conn = RecordingConn()
    outbox.Claim(conn, "token", set(), 0).finish(True)
    assert len(conn.calls) == 1 and "status = 'sent'" in conn.calls[0][0]


def test_claim_lists_failed_events_with_their_people():
    class Rows(RecordingConn):
        def fetchall(self):
            return [("e1", "V0001"), ("e2", "V0002")]
    conn = Rows()
    assert outbox.Claim(conn, "token", set(), 0).failed_events() == [("e1", "V0001"), ("e2", "V0002")]
    assert "status = 'failed'" in conn.calls[0][0]


def test_claim_lists_pending_events_it_did_not_claim():
    class Rows(RecordingConn):
        def fetchall(self):
            return [("V0007",), ("V0008",)]
    conn = Rows()
    assert outbox.Claim(conn, "token", set(), 0).unclaimed_people() == {"V0007", "V0008"}
    sql, params = conn.calls[0]
    assert "status IN ('pending', 'sending')" in sql and "lease_token IS DISTINCT FROM" in sql  # 내가 잡은 것은 뺀다
    assert params == {"token": "token"}


def _stub_neo4j(monkeypatch, session):
    """load.run()이 실제 Neo4j·dotenv 없이 FakeSession으로 돌도록 주입한다."""
    import sys
    import types

    class FakeDriver:
        def session(self, **kw):
            return self

        def __enter__(self):
            return session

        def __exit__(self, *args):
            pass

        def close(self):
            pass

    monkeypatch.setenv("NEO4J_PASSWORD", "test")
    monkeypatch.setitem(sys.modules, "dotenv", types.SimpleNamespace(load_dotenv=lambda *a, **kw: None))
    monkeypatch.setitem(
        sys.modules,
        "neo4j",
        types.SimpleNamespace(GraphDatabase=types.SimpleNamespace(driver=lambda *a, **kw: FakeDriver())),
    )


def test_stale_full_reload_crossing_falls_back_to_patch_for_unrelated_people(monkeypatch):
    """24시간 경과(stale)로 전체 적재를 시도하다 Crossing이 나도, 무관한 사람의 부분 적재는 계속하고 이벤트는 sent로 돌린다."""
    tables = two_people_tables()
    info = load.meta(tables, "2026-12-01")
    stale_meta = {
        "data": "old", "master": info["master_version"], "person": info["person_version"],
        "base": "2026-12-01", "model": load.embed.EMBED_MODEL, "partial": True, "stale": True,
    }
    tx = FakeTx(crossing=1, blocked_people={"V0002"})
    session = MetaSession(tx, stale_meta)
    claim = FakeClaim({"V0001", "V0002"})

    _stub_neo4j(monkeypatch, session)
    monkeypatch.setattr(load.outbox, "claim", lambda: claim)
    monkeypatch.setattr(load, "read_live", lambda: tables)
    monkeypatch.setattr(load.embed, "prepare", lambda s, texts: ({}, 0))
    run_main(monkeypatch, "--live", "--outbox", "--base-date", "2026-12-01", "--uri", "bolt://x", "--yes")

    # 전체 적재는 Crossing으로 중단됐지만 부분 적재로 폴백해 V0001만 반영하고 V0002만 skip_people로 남김
    assert any("MERGE (n:Person" in c for c in tx.cyphers)
    assert claim.done == [(True, None, [], {"V0002"})]


def test_stale_full_reload_crossing_defers_cleanly_when_no_changes(monkeypatch):
    """24시간 경과(stale)에 바뀐 데이터·이벤트가 없을 때 Crossing이 나면 실패하지 않고 주기 전체 적재만 미룬다."""
    tables = two_people_tables()
    info = load.meta(tables, "2026-12-01")
    stale_meta = {
        "data": info["data_version"], "master": info["master_version"], "person": info["person_version"],
        "base": "2026-12-01", "model": load.embed.EMBED_MODEL, "partial": True, "stale": True,
    }
    tx = FakeTx(crossing=1)
    session = MetaSession(tx, stale_meta)
    claim = FakeClaim(set())

    _stub_neo4j(monkeypatch, session)
    monkeypatch.setattr(load.outbox, "claim", lambda: claim)
    monkeypatch.setattr(load, "read_live", lambda: tables)
    monkeypatch.setattr(load.embed, "prepare", lambda s, texts: ({}, 0))
    run_main(monkeypatch, "--live", "--outbox", "--base-date", "2026-12-01", "--uri", "bolt://x", "--yes")

    assert not any("MERGE" in c for c in tx.cyphers)
    assert claim.done == [(True, None, [], set())]


def test_stale_full_reload_crossing_still_raises_when_master_changed(monkeypatch):
    """마스터가 바뀌어 전체 적재가 꼭 필요한 경우에는 stale이어도 Crossing을 삼키지 않는다."""
    tables = two_people_tables()
    info = load.meta(tables, "2026-12-01")
    stale_master_changed = {
        "data": "old", "master": "other-master", "person": info["person_version"],
        "base": "2026-12-01", "model": load.embed.EMBED_MODEL, "partial": True, "stale": True,
    }
    tx = FakeTx(crossing=1)
    session = MetaSession(tx, stale_master_changed)
    claim = FakeClaim({"V0001"})

    _stub_neo4j(monkeypatch, session)
    monkeypatch.setattr(load.outbox, "claim", lambda: claim)
    monkeypatch.setattr(load, "read_live", lambda: tables)
    monkeypatch.setattr(load.embed, "prepare", lambda s, texts: ({}, 0))
    with pytest.raises(load.Crossing):
        run_main(monkeypatch, "--live", "--outbox", "--base-date", "2026-12-01", "--uri", "bolt://x", "--yes")
    assert claim.done == [(False, "Crossing", [], set())]


def test_outbox_release_failure_does_not_mask_original_error(monkeypatch):
    """실패 뒤 finish(False)에서 RDS 오류가 나도 원래 예외를 덮지 않고 연결을 닫는다."""
    closed = []

    class BrokenFinishClaim(FakeClaim):
        def finish(self, ok, error=None, reconciled_failed_ids=(), skip_people=()):
            raise OSError("rds connection lost")

        def close(self):
            closed.append(True)

    monkeypatch.setattr(load.outbox, "claim", lambda: BrokenFinishClaim({"V0001"}))
    monkeypatch.setattr(load, "run", lambda args, claimed=None, failed=(): (_ for _ in ()).throw(RuntimeError("neo4j down")))
    with pytest.raises(RuntimeError, match="neo4j down"):
        run_main(monkeypatch, "--live", "--outbox", "--base-date", "2026-12-01", "--uri", "bolt://x", "--yes")
    assert closed == [True]
