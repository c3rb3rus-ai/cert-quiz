"""Scores from outside practice exams (MeasureUp and similar), logged by hand."""
import pytest

import cq_core as core


@pytest.fixture(autouse=True)
def pack():
    core.load_pack("sy0-701")


def test_logged_score_is_saved_and_reported():
    core.log_practice_exam("MeasureUp", 82, questions=90)
    rows = core.load_practice_exams()
    assert rows[-1]["source"] == "MeasureUp" and rows[-1]["percent"] == 82 and rows[-1]["questions"] == 90
    r = core.readiness_report()
    assert r["practice_exams"][-1]["percent"] == 82


def test_practice_file_is_private():
    core.log_practice_exam("MeasureUp", 70)
    assert oct(core._practice_path().stat().st_mode & 0o777) == "0o600"


@pytest.mark.parametrize("source,pct,q", [("", 80, None), ("x" * 41, 80, None), ("MeasureUp", -1, None),
                                          ("MeasureUp", 101, None), ("MeasureUp", "abc", None), ("MeasureUp", 80, 0)])
def test_bad_values_are_refused(source, pct, q):
    with pytest.raises((ValueError, TypeError)):
        core.log_practice_exam(source, pct, questions=q)


def test_practice_scores_do_not_change_readiness_math():
    before = core.readiness([])["score"]
    core.log_practice_exam("MeasureUp", 99)
    assert core.readiness([])["score"] == before
