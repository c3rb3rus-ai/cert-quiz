"""Content checks for Obolus skill maps (obolus/content/*.json).

Python is the authoring pipeline: these tests gate every map before the browser engine
(obolus/engine/skillmap.mjs) ever loads it. The engine re-checks the graph at load time.
"""

import json
import re
from pathlib import Path

import pytest

CONTENT = Path(__file__).resolve().parent.parent / "obolus" / "content"
MAPS = sorted(CONTENT.glob("*.json"))
HINT_RUNGS = 4


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture(params=MAPS, ids=lambda p: p.stem)
def skill_map(request):
    return load(request.param)


def test_there_is_at_least_one_map():
    assert MAPS


def test_ids_are_unique_and_milestones_match_lessons(skill_map):
    lessons = {l["id"]: l for l in skill_map["lessons"]}
    assert len(lessons) == len(skill_map["lessons"])
    for m in skill_map["milestones"]:
        for lid in m["lessons"]:
            assert lessons[lid]["milestone"] == m["id"], lid
        if m["status"] == "ready":
            assert m["lessons"], f"{m['id']} is ready but has no lessons"
    for l in skill_map["lessons"]:
        owner = [m for m in skill_map["milestones"] if l["id"] in m["lessons"]]
        assert len(owner) == 1, f"{l['id']} must belong to exactly one milestone"


def test_prerequisites_exist_and_form_no_cycle(skill_map):
    lessons = {l["id"]: l for l in skill_map["lessons"]}
    for l in lessons.values():
        for p in l["prereqs"]["hard"] + l["prereqs"]["soft"]:
            assert p in lessons, f"{l['id']}: unknown prerequisite {p}"
    done, visiting = set(), set()

    def visit(lid):
        if lid in done:
            return
        assert lid not in visiting, f"prerequisite cycle at {lid}"
        visiting.add(lid)
        for p in lessons[lid]["prereqs"]["hard"] + lessons[lid]["prereqs"]["soft"]:
            visit(p)
        visiting.discard(lid)
        done.add(lid)

    for lid in lessons:
        visit(lid)


def test_every_lesson_says_what_you_need_and_what_you_get(skill_map):
    for l in skill_map["lessons"]:
        assert l["before"].strip() and l["after"].strip(), l["id"]
        assert l["notes"], l["id"]


def test_every_lab_has_a_full_hint_ladder_ending_in_the_answer(skill_map):
    for l in skill_map["lessons"]:
        hints = l["lab"]["hints"]
        assert len(hints) == HINT_RUNGS, l["id"]
        assert hints[-1].startswith("Full answer:"), l["id"]
        assert not any(h.startswith("Full answer:") for h in hints[:-1]), l["id"]


def test_quiz_items_are_well_formed(skill_map):
    for l in skill_map["lessons"]:
        assert len(l["quiz"]) >= 3, l["id"]
        for item in l["quiz"]:
            assert 0 <= item["answer"] < len(item["options"]), item["q"]
            assert len(set(item["options"])) == len(item["options"]), item["q"]
            assert item["why"].strip(), item["q"]


def test_placement_never_offers_a_no_test_out_lesson(skill_map):
    lessons = {l["id"]: l for l in skill_map["lessons"]}
    placement = skill_map["placement"]
    for item in placement["items"]:
        assert item["lesson"] in lessons
        assert not lessons[item["lesson"]].get("no_test_out"), item["lesson"]
        assert 0 <= item["answer"] < len(item["options"])
    for lid in placement["lab"]["covers"]:
        assert not lessons[lid].get("no_test_out"), lid
    # Every lesson the lab covers needs at least two items, so one lucky guess can't test out.
    for lid in placement["lab"]["covers"]:
        assert sum(i["lesson"] == lid for i in placement["items"]) >= 2, lid


def test_safety_lessons_cannot_be_tested_out():
    linux = load(CONTENT / "linux.json")
    lessons = {l["id"]: l for l in linux["lessons"]}
    assert lessons["l5-read-before-you-run"].get("no_test_out") is True


def lab_scripts(skill_map):
    for l in skill_map["lessons"]:
        yield l["id"], l["lab"]["setup"]
        yield l["id"], l["lab"]["check"]
    yield "placement", skill_map["placement"]["lab"]["setup"]
    yield "placement", skill_map["placement"]["lab"]["check"]


def test_lab_scripts_only_remove_files_inside_the_lab_folder(skill_map):
    # Labs run in the learner's own browser VM, but content is still held to the habit it
    # teaches: nothing deletes outside the lab folder, nothing downloads or escalates.
    # Text inside single quotes is data written into lab files (the "pasted commands" lab
    # shows dangerous commands on purpose), so it is left out of the check.
    root = skill_map["lab_root"]
    for owner, raw in lab_scripts(skill_map):
        script = re.sub(r"'[^']*'", "''", raw)
        for target in re.findall(r"\brm\s+(?:-\w+\s+)*(\S+)", script):
            assert target.startswith(root + "/"), f"{owner}: rm outside {root}: {target}"
        for banned in ("curl", "wget", "sudo", "chmod", "| sh", "|sh"):
            assert banned not in script, f"{owner}: {banned!r} in a lab script"
