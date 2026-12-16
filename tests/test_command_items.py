"""'command' items: the answer is a typed shell or editor command, graded against
an accepted list after normalizing whitespace. Packs opt in with "item_types": ["command"]."""
import pytest

import cq_core as core


def cmd_item():
    raw = {"concept": "list hidden files", "question": "Which command lists all files in /etc, hidden ones included?",
           "answer": "ls -a /etc", "accept": ["ls -la /etc", "ls --all /etc"],
           "explanation": "-a shows dotfiles.", "exam_tip": "a = all"}
    return core._build_item("command", raw)


def test_build_keeps_answer_and_accept_list():
    q = cmd_item()
    assert q["type"] == "command"
    assert q["answer"] == "ls -a /etc"
    assert "ls -la /etc" in q["accept"]


@pytest.mark.parametrize("raw", [
    {"question": "q", "answer": ""},
    {"question": "q", "answer": "x" * 301},
    {"question": "q", "answer": "ls", "accept": "not a list"},
])
def test_build_rejects_bad_command_items(raw):
    with pytest.raises((ValueError, TypeError)):
        core._build_item("command", raw)


@pytest.mark.parametrize("typed", ["ls -a /etc", "  ls   -a  /etc ", "$ ls -a /etc", "ls -la /etc", "ls --all /etc"])
def test_accepted_forms_score_full(typed):
    q = cmd_item()
    assert core.score_item(q, core.parse_response(q, typed)) == 1.0


@pytest.mark.parametrize("typed", ["ls /etc", "LS -A /etc", "ls -a /etc; rm -rf ~"])
def test_other_commands_score_zero(typed):
    q = cmd_item()
    assert core.score_item(q, core.parse_response(q, typed)) == 0.0


@pytest.mark.parametrize("typed", ["", "   ", "x" * 301, ["ls"], 3])
def test_parse_rejects_empty_or_oversized(typed):
    with pytest.raises((ValueError, TypeError)):
        core.parse_response(cmd_item(), typed)


def test_display_and_instructions():
    q = cmd_item()
    assert core.answer_letters(q, "ls -a /etc") == "ls -a /etc"
    assert "command" in core.instructions(q).lower()
    assert any("ls -la /etc" in line for line in core.explanation(q))


def test_public_view_hides_key():
    core.load_pack("linux-fundamentals")
    v = core.public_view({**cmd_item(), "objective": "1.1"})
    assert "answer" not in v and "accept" not in v


def test_only_packs_that_opt_in_get_command_items():
    core.load_pack("sy0-701")
    assert "command" not in core.plan_types(200, 0, False)
    core.load_pack("linux-fundamentals")
    kinds = core.plan_types(200, 0, False)
    assert "command" in kinds and "mcq" in kinds
