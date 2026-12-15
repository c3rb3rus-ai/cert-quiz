"""Editor picker for terminal labs.

A lab may list the editors it supports ("editors": ["nvim", "vim", "vi"]). The chosen
editor reaches the lab shell as $EDITOR and $VISUAL. The name comes from the browser,
so only names on a fixed allowlist are accepted: it ends up in a container command line.
"""
import json

import pytest

import cq_core as core
import cq_lab as lab


def test_known_editors_map_to_commands():
    assert lab.EDITORS["nvim"] == "nvim"
    assert lab.EDITORS["vi"] == "vim.tiny"     # Ubuntu's minimal default vi
    assert set(lab.EDITORS) == {"nvim", "vim", "vi", "nano"}


def test_default_is_the_labs_first_editor():
    assert lab.resolve_editor({"editors": ["vim", "nvim"]}, None) == "vim"


def test_lab_without_editors_has_no_editor():
    assert lab.resolve_editor({}, None) is None


def test_choice_must_be_one_the_lab_offers():
    assert lab.resolve_editor({"editors": ["nvim", "vim"]}, "nvim") == "nvim"
    with pytest.raises(lab.LabError):
        lab.resolve_editor({"editors": ["nvim", "vim"]}, "nano")


@pytest.mark.parametrize("evil", ["vim; rm -rf /", "nvim --cmd '!id'", "", "../nvim", 5])
def test_anything_else_is_refused(evil):
    with pytest.raises(lab.LabError):
        lab.resolve_editor({"editors": ["nvim"]}, evil)


def test_editor_env_sets_editor_and_visual():
    assert lab.editor_env("vi") == ["-e", "EDITOR=vim.tiny", "-e", "VISUAL=vim.tiny"]
    assert lab.editor_env(None) == []


def test_pack_with_unknown_editor_is_rejected(tmp_path):
    pack = {"id": "t", "name": "T", "domains": {"1": {"name": "D", "weight": 100}},
            "objectives": {"1.1": "Obj"},
            "terminal_labs": [{"id": "x", "objective": "1.1", "editors": ["emacs"],
                               "tasks": [{"prompt": "p", "check": "true"}]}]}
    f = tmp_path / "p.json"
    f.write_text(json.dumps(pack))
    with pytest.raises(core.PackError):
        core.load_pack(str(f))


def test_lab_list_shows_editors():
    core.load_pack("editors")
    labs = {x["id"]: x for x in core.lab_list([])}
    assert labs["ed-modes"]["editors"] == ["nvim", "vim", "vi"]
