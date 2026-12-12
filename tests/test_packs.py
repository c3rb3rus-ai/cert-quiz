"""Pack loading: every shipped pack loads, and a broken pack fails with PackError."""
import json

import pytest

import cq_core as core


@pytest.mark.parametrize("pack", [p["id"] for p in core.list_packs()])
def test_every_shipped_pack_loads(pack):
    core.load_pack(pack)
    assert core.OBJECTIVES
    for o in core.OBJECTIVES:
        assert core.TOPICS[o], f"objective {o} has no topics"


def write(tmp_path, data):
    f = tmp_path / "bad.json"
    f.write_text(json.dumps(data) if not isinstance(data, str) else data)
    return str(f)


GOOD = {"id": "t", "name": "T", "domains": {"1": {"name": "D", "weight": 100}},
        "objectives": {"1.1": "Obj"}}


@pytest.mark.parametrize("data", [
    "{not json",
    {},                                                              # no domains or objectives
    {**GOOD, "objectives": {"2.1": "Obj"}},                          # objective without a domain
    {**GOOD, "terminal_labs": [{"id": "x", "objective": "9.9", "tasks": [1]}]},
    {**GOOD, "terminal_labs": [{"id": "x", "objective": "1.1", "tasks": []}]},
])
def test_broken_pack_raises_pack_error(tmp_path, data):
    with pytest.raises(core.PackError):
        core.load_pack(write(tmp_path, data))
