"""추천순 계산 (#215). 특정 데이터의 결과가 아니라, 어떤 데이터에서도 지켜야 하는 것을 본다."""
import random
import time

import pytest

from agent import ranking
from agent.ranking import MONTH, Condition, Line, Ranking, Settings, Table, experience, months
from scripts import check_ranking
from tests.fixtures import synthetic

UNTIL = 740_000  # 오늘의 다음 날
PM, KAFKA = ("role", "PM"), ("tech", "Kafka")


def ago(value):
    return UNTIL - round(value * MONTH)


def done(person, longest, latest, work, *values):
    """longest개월 전부터 latest개월 전까지 한 일."""
    return Line(person, ago(longest), ago(latest), work, frozenset(values))


def ranked(lines, *values, people=None, config=None):
    """[(사람, 점수)]. people이 없으면 모든 값에 맞는 사람."""
    table = Table(lines)
    conditions = [Condition(str(v), table.people(table.by[v], UNTIL)) for v in values]
    people = people or set.intersection(*(set(c.people) for c in conditions))
    return [(s.person, s.value) for s in Ranking(conditions, UNTIL, config or Settings()).order(people)]


def names(scores):
    return [person for person, _ in scores]


@pytest.mark.parametrize("better, worse", [
    # 앞이 위여야 한다. (몇 개월 전부터, 몇 개월 전까지)
    pytest.param((24, 0), (156, 96), id="최근 2년 > 8년 전에 끝난 5년"),
    pytest.param((12, 0), (156, 96), id="최근 1년 > 8년 전에 끝난 5년"),
    pytest.param((60, 36), (1, 0), id="3년 전에 끝난 2년 > 막 시작한 1개월"),
    pytest.param((48, 36), (1, 0), id="3년 전에 끝난 1년 > 막 시작한 1개월"),
    pytest.param((84, 60), (1, 0), id="5년 전에 끝난 2년 > 막 시작한 1개월"),
    pytest.param((48, 12), (6, 0), id="1년 전에 끝난 3년 > 최근 6개월"),
    pytest.param((6, 0), (144, 120), id="최근 6개월 > 10년 전에 끝난 2년"),
    pytest.param((156, 96), (3, 0), id="8년 전에 끝난 5년 > 막 시작한 3개월"),
])
def test_long_and_recent_come_first(better, worse):
    lines = [done("앞", *better, "a", PM), done("뒤", *worse, "b", PM)]
    assert names(ranked(lines, PM)) == ["앞", "뒤"]


def test_four_people():
    """"PM 해 봤고 Kafka 써 본 사람". 최근에 한 일에서 둘 다 한 사람이 위, 한쪽만 깊은 사람은 아래."""
    lines = [
        done("예전에 오래", 155, 95, "a1", PM), done("예전에 오래", 143, 95, "a2", KAFKA),
        done("최근, 따로", 29, 5, "b1", PM), done("최근, 따로", 23, 5, "b2", KAFKA),
        done("한쪽만", 7, 5, "c1", PM), done("한쪽만", 77, 5, "c2", KAFKA),
        done("최근, 같이", 23, 5, "d1", PM, KAFKA),
    ]
    scores = dict(ranked(lines, PM, KAFKA))
    assert list(scores) == ["최근, 같이", "최근, 따로", "예전에 오래", "한쪽만"]
    assert [round(v, 2) for v in scores.values()] == [0.66, 0.55, 0.38, 0.33]


def world(rng, people=30, lines=8):
    """무작위 이력. 하루짜리부터 몇 년짜리까지 섞는다."""
    out = []
    for p in range(people):
        for n in range(rng.randint(1, lines)):
            start = UNTIL - rng.randint(30, 5000)
            values = {("a", rng.choice("ABC")), *(("b", t) for t in rng.sample("KLMNOP", rng.randint(1, 4)))}
            out.append(Line(f"p{p:02}", start, min(start + rng.randint(1, 900), UNTIL), f"{p}-{n}", frozenset(values)))
    return out


A, K = ("a", "A"), ("b", "K")
SEEDS = range(40)


def close(left, right):
    left, right = dict(left), dict(right)
    return left.keys() == right.keys() and all(left[p] == pytest.approx(right[p]) for p in left)


@pytest.mark.parametrize("seed", SEEDS)
def test_holds_on_any_data(seed):
    rng = random.Random(seed)
    lines = world(rng)
    base = ranked(lines, A, K)
    if len(base) < 3:
        pytest.skip("맞는 사람이 적은 무작위 데이터")

    pieces = []  # 한 건을 여러 줄로 나눠 적어도 같은 점수
    for line in lines:
        cuts = sorted({line.start, line.end, *(rng.randint(line.start, line.end) for _ in range(rng.randint(0, 2)))})
        pieces += [line._replace(start=a, end=b) for a, b in zip(cuts, cuts[1:])]
    assert close(ranked(pieces, A, K), base)

    others = [Line(f"p{rng.randint(0, 29):02}", UNTIL - 400, UNTIL - 10, f"x{i}", frozenset({("b", "Z"), ("a", "Q")})) for i in range(20)]
    assert ranked(lines + others, A, K) == base  # 조건과 관계없는 이력은 영향 없음

    rename = {line.person: f"q{rng.random()}" for line in lines}  # 사람 코드를 바꿔도 같은 점수
    assert close([(rename[p], v) for p, v in base], ranked([line._replace(person=rename[line.person]) for line in lines], A, K))

    assert close(ranked(lines, K, A), base)  # 조건을 말한 순서도 상관없음

    kept = set(rng.sample(names(base), len(base) // 2))  # 사람을 더 걸러도 남은 사람끼리 순서는 그대로
    assert names(ranked(lines, A, K, people=kept)) == [p for p in names(base) if p in kept]

    lucky, start = rng.choice(names(base)), UNTIL - rng.randint(100, 3000)  # 맞는 이력이 늘면 순위가 내려가지 않음
    more = Line(lucky, start, start + rng.randint(1, 99), "new", frozenset({A, K} if rng.random() < 0.5 else {rng.choice((A, K))}))
    assert names(ranked([*lines, more], A, K)).index(lucky) <= names(base).index(lucky)


@pytest.mark.parametrize("seed", SEEDS[:10])
def test_works_without_dates(seed):
    """날짜가 하나도 없으면 맞는 이력이 많은 사람부터."""
    lines = [line._replace(start=None, end=None) for line in world(random.Random(seed))]
    counts = {p: sum(line.person == p and K in line.values for line in lines) for p in {line.person for line in lines}}
    assert [counts[p] for p in names(ranked(lines, K))] == sorted(filter(None, counts.values()), reverse=True)


def test_same_scale_for_day_long_records():
    """프로젝트 길이가 아주 짧은 데이터여도 순서와 점수가 거의 같다. 정해 둔 개월 수와 비교하지 않는다."""
    lines = world(random.Random(1))
    # 같은 이력을 모두 1/30 길이로. 끝난 날은 그대로라 최근성은 거의 안 바뀐다
    short = [line._replace(start=line.end - max(1, (line.end - line.start) // 30)) for line in lines]
    spread = [v for _, v in ranked(short, K)]
    assert 0.2 < spread[len(spread) // 2] < 0.8 and spread[0] - spread[-1] > 0.2


def test_unusual_lines():
    lines = [done("a", 12, 2, "w1", PM), Line("b", ago(6), None, "w2", frozenset({PM})),
             Line("c", UNTIL + 30, UNTIL + 300, "w3", frozenset({PM})), Line("d", ago(6), UNTIL + 300, "w4", frozenset({PM}))]
    table = Table(lines)
    people = table.people(table.by[PM], UNTIL)
    assert "c" not in people  # 아직 시작 안 한 일은 세지 않는다
    assert months(people["b"]["w2"]) == months(people["d"]["w4"]) == pytest.approx(6, abs=0.1)  # 진행 중이면 오늘까지
    # 조건에는 맞지만 이력이 없는 사람(보유로만 등록)은 맨 뒤이고, 점수를 못 매겨 빠지지는 않는다
    assert names(ranked(lines, PM, people={"a", "b", "없음"})) == ["a", "b", "없음"]


def test_months_without_dates_use_possible_range():
    """개월 수만 알면 있었을 수 있는 범위에 고르게 편다. 최근에 있었을 수 있는 사람이 위, 고른 기간에는 겹친 만큼만 센다."""
    lines = [Line(p, None, None, p, frozenset({PM}), months=6, room=room)
             for p, room in (("예전", (ago(120), ago(96))), ("최근", (ago(24), ago(0))))]
    table = Table(lines)
    works = table.people(table.by[PM], UNTIL)
    assert months(works["예전"]["예전"]) == months(works["최근"]["최근"]) == pytest.approx(6, abs=0.1)
    assert names(ranked(lines, PM)) == ["최근", "예전"]
    assert months(table.people(table.by[PM], UNTIL, (ago(12), UNTIL))["최근"]["최근"]) == pytest.approx(3, abs=0.1)
    # 하던 달만 세면 날짜를 아는 6개월보다 많이 치지 않는다
    assert experience(works["최근"]["최근"], UNTIL, 1.0) < experience([ranking.Span(ago(6), UNTIL)], UNTIL, 1.0)


def test_same_work_written_in_two_lines():
    """한 프로젝트를 역할 줄과 기술 줄로 나눠 적은 데이터에서도 같이 한 것으로 본다. 같은 때가 아니면 아니다."""
    together = [done("a", 20, 8, "w", PM), done("a", 20, 8, "w", KAFKA), done("b", 20, 8, "x", PM, KAFKA)]
    assert close(ranked(together, PM, KAFKA), [("a", dict(ranked(together, PM, KAFKA))["b"]), ("b", dict(ranked(together, PM, KAFKA))["b"])])
    apart = [done("a", 20, 14, "w", PM), done("a", 14, 8, "w", KAFKA), done("b", 20, 14, "x", PM), done("b", 14, 8, "y", KAFKA)]
    scores = dict(ranked(apart, PM, KAFKA))
    assert scores["a"] == pytest.approx(scores["b"])


def test_count_order():
    """점검에서 건수순이 더 나은 데이터면 RANK_BY=count로 바꾼다."""
    lines = [done("길게", 60, 1, "a", PM), done("여러 번", 5, 4, "b1", PM), done("여러 번", 3, 2, "b2", PM)]
    assert names(ranked(lines, PM)) == ["길게", "여러 번"]
    assert names(ranked(lines, PM, config=Settings(by="count"))) == ["여러 번", "길게"]


def test_settings(monkeypatch):
    names = ("RANK_BY", "RANK_RECENT_YEARS", "RANK_TOGETHER", "RANK_UNSEEN")
    for name in names:
        monkeypatch.delenv(name, raising=False)
    read = ranking.settings.__wrapped__
    assert read() == Settings()
    for name, value in zip(names, ("count", "2", "0", "0.1")):
        monkeypatch.setenv(name, value)
    assert read() == Settings("count", 2.0, 0.0, 0.1)
    for name, value in (("RANK_BY", "점수"), ("RANK_RECENT_YEARS", "0"), ("RANK_TOGETHER", "-1"), ("RANK_UNSEEN", "nan")):
        with monkeypatch.context() as m:
            m.setenv(name, value)
            with pytest.raises(ValueError):
                read()


@pytest.fixture(scope="module")
def synthetic_history():
    return check_ranking.from_tables(synthetic.rds_tables(synthetic.World()))


def test_fast_enough(synthetic_history):
    """200명, 이력 3,800줄에서 가장 넓은 조건 둘도 0.1초 안에 끝난다. 추천 때문에 검색이 느려지면 안 된다."""
    lines = synthetic_history.table.lines
    lines = [line._replace(work=f"{line.work}-{n}") for n in range(3800 // len(lines) + 1) for line in lines][:3800]
    table = Table(lines)
    widest = sorted((v for v in table.by if v[0] in ("role", "tech")), key=lambda v: -len(table.by[v]))[:2]
    took = []
    for _ in range(3):
        started = time.perf_counter()
        found = [Condition("", table.people(table.by[v], UNTIL)) for v in widest]
        Ranking(found, UNTIL, Settings()).order(table.of)
        took.append(time.perf_counter() - started)
    assert len(table.of) >= 190 and min(took) < 0.1


def test_check_script(synthetic_history):
    """점검 스크립트가 끝까지 돌고, 방식마다 숫자가 나온다."""
    out, _ = check_ranking.report(synthetic_history)
    text = "\n".join(out)
    assert all(way in text for way in check_ranking.WAYS) and "시험할 조건이 없음" not in text
    assert all(0 < rate <= 1 for rate in check_ranking.filled(synthetic_history.table).values())
