"""Secure Python Dev pack: structure, related exam objectives, and the hash-pinned ruff in the lab image.

The sandbox labs themselves are driven end to end in a container before each release
(each check fails on the starting files and passes after a worked solution); that needs
podman or docker, so it isn't part of this suite.
"""
import json
import re
from pathlib import Path

import pytest

import cq_core as core
import cq_lab as lab

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def pack():
    core.load_pack("secure-python-dev")
    return core.PACK


def test_six_modules_and_weights_add_up(pack):
    assert len(pack["domains"]) == 6
    assert sum(d["weight"] for d in pack["domains"].values()) == 100


def test_every_objective_has_topics(pack):
    for o in pack["objectives"]:
        assert len(core.TOPICS[o]) >= 5, o


def test_sandbox_labs_are_well_formed(pack):
    labs = pack["terminal_labs"]
    assert len({x["id"] for x in labs}) == len(labs)
    for x in labs:
        assert x["id"].startswith("py-")
        assert x["objective"] in pack["objectives"]
        assert set(x["editors"]) <= set(lab.EDITORS)
        assert x["tasks"] and all(t["prompt"] and t["check"] and t["hint"] for t in x["tasks"])


def test_capstone_is_a_host_lab(pack):
    assert "test-first" in pack["labs"]["5.4"]


def test_related_exam_objective_shows_in_the_guide(pack):
    g = core.study_guide()
    by = {o["objective"]: o for o in g["objectives"]}
    assert by["5.2"]["related"] == "Security+ 2.4 (replay attacks)"
    assert by["1.1"]["related"] is None
    assert "Related exam objective: Security+ 2.4" in core.guide_markdown(g)


def test_related_must_point_at_this_packs_objectives(tmp_path):
    bad = {"id": "t", "name": "T", "domains": {"1": {"name": "D", "weight": 100}},
           "objectives": {"1.1": "Obj"}, "related": {"9.9": "Security+ 1.4"}}
    f = tmp_path / "p.json"
    f.write_text(json.dumps(bad))
    with pytest.raises(core.PackError):
        core.load_pack(str(f))


def test_lab_image_ruff_matches_ci_and_is_hash_pinned():
    req = (ROOT / "labs" / "ruff-requirements.txt").read_text()
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    ci_version = re.search(r'ruff==([\d.]+)', ci).group(1)
    assert f"ruff=={ci_version}" in req
    assert len(re.findall(r"--hash=sha256:[0-9a-f]{64}", req)) >= 1
    assert "--require-hashes" in (ROOT / "labs" / "Containerfile").read_text()
