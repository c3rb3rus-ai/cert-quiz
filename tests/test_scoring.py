"""Item score, Mastery and Readiness (see GLOSSARY.md, "Scoring")."""
import datetime as dt

import pytest

import cq_core as core

NOW = dt.datetime(2026, 12, 1, 12, 0, 0)  # noqa: DTZ001 - the app stores naive local times


def mcq(answer=1):
    return {"type": "mcq", "question": "q", "options": [{"text": t} for t in "wxyz"], "answer": answer}


def multi(answer=(0, 2)):
    return {"type": "multi", "question": "q", "options": [{"text": t} for t in "wxyz"], "answer": list(answer)}


def order(answer=(2, 0, 1)):
    return {"type": "order", "question": "q", "items": ["a", "b", "c"], "answer": list(answer)}


def rec(objective="1.1", result="correct", days_ago=0, rating=None, score=None):
    r = {"objective": objective, "result": result, "ts": (NOW - dt.timedelta(days=days_ago)).isoformat()}
    if rating:
        r["rating"] = rating
    if score is not None:
        r["score"] = score
    return r


# ---- Item score ----------------------------------------------------------

def test_mcq_right_is_1_wrong_is_0():
    assert core.score_item(mcq(1), 1) == 1.0
    assert core.score_item(mcq(1), 2) == 0.0


def test_unanswered_item_scores_0():
    assert core.score_item(mcq(), None) == 0.0


def test_multi_wrong_picks_cancel_right_picks():
    q = multi((0, 2))
    assert core.score_item(q, [0, 2]) == 1.0
    assert core.score_item(q, [0, 1]) == 0.0      # one right, one wrong
    assert core.score_item(q, [1, 3]) == 0.0      # never below zero


def test_order_gets_partial_credit_per_position():
    q = order((2, 0, 1))
    assert core.score_item(q, [2, 0, 1]) == 1.0
    assert core.score_item(q, [2, 1, 0]) == pytest.approx(1 / 3)


# ---- Parsing answers -----------------------------------------------------

def test_parse_accepts_letters_case_and_spacing():
    assert core.parse_response(mcq(), " b ") == 1
    assert core.parse_response(multi(), "c, a") == [0, 2]


@pytest.mark.parametrize("text", ["", "AB", "E", "1"])
def test_parse_rejects_bad_mcq_answers(text):
    with pytest.raises(ValueError):
        core.parse_response(mcq(), text)


def test_parse_order_needs_each_letter_once():
    with pytest.raises(ValueError):
        core.parse_response(order(), "A,A,B")


# ---- Mastery -------------------------------------------------------------

def test_mastery_starts_near_half_and_rises_with_correct_answers():
    one = core.mastery([rec()], NOW)["1.1"][0]
    five = core.mastery([rec() for _ in range(5)], NOW)["1.1"][0]
    assert 0.5 < one < five < 1.0


def test_guessed_correct_answer_counts_for_less():
    sure = core.mastery([rec(rating=4)], NOW)["1.1"][0]
    guessed = core.mastery([rec(rating=1)], NOW)["1.1"][0]
    assert guessed < sure


def test_old_answers_weigh_half_after_one_half_life():
    _, weight = core.mastery([rec(days_ago=core.HALF_LIFE_DAYS)], NOW)["1.1"]
    assert weight == pytest.approx(0.5)


def test_record_without_timestamp_does_not_count_as_fresh():
    """A record with a missing or garbled timestamp must not get full weight forever."""
    bad = {"objective": "1.1", "result": "correct", "ts": "not-a-date"}
    _, weight = core.mastery([bad], NOW).get("1.1", (0.5, 0.0))
    assert weight < 0.5


# ---- Readiness -----------------------------------------------------------

def test_readiness_with_no_history_is_low_and_not_ready():
    core.load_pack("sy0-701")
    r = core.readiness([])
    assert r["score"] == pytest.approx(100 * core.UNTESTED_VALUE)
    assert r["ready"] is False


def test_readiness_needs_a_baseline_mock_exam():
    core.load_pack("sy0-701")
    hist = [rec(o) for o in core.OBJECTIVES for _ in range(30)]
    assert core.readiness(hist)["baseline_taken"] is False
    assert core.readiness(hist)["ready"] is False
