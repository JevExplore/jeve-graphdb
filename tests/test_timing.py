import pytest

from query_normalization import timing


def test_measure_does_nothing_without_collect():
    with timing.measure("decompose"):
        pass
    assert timing._current.get() is None


def test_collect_sums_repeats_and_resets():
    with timing.collect(True) as got:
        for _ in range(2):
            with timing.measure("decompose"):
                pass
        with timing.measure("interpret"):
            with timing.measure("decompose"):
                pass
    assert got["decompose"][1] == 3 and got["total"][1] == 1
    assert timing._current.get() is None
    summary = timing.summary(got)
    assert summary["decompose_calls"] == 3 and summary["normalize"] >= 0 and summary["query"] == 0


def test_collect_off_gives_none():
    with timing.collect(False) as got:
        with timing.measure("query"):
            pass
    assert got is None and timing._current.get() is None


def test_error_is_raised_and_still_counted():
    with timing.collect(True) as got:
        with pytest.raises(ValueError):
            with timing.measure("query"):
                raise ValueError
    assert got["query"][1] == 1 and timing._current.get() is None
