# Obolus (first build)

Obolus teaches Linux, self-hosting and the tools people get told to install, with the security
steps the tutorials skip. This folder is its first slice: the skill map engine plus
Milestone 1 of the Linux track ("Move around and read files without breaking anything").
It shares this repository with cert-quiz for now; the planned layout is one engine with two
apps, Styxpass (certifications) and Obolus (skills).

## Run it

```bash
python3 obolus/serve.py          # http://127.0.0.1:8766/
scripts/fetch-v86.sh             # optional: the in-browser lab computer (about 12 MB, every file hash-checked)
```

Without the v86 files the app still works: labs fall back to self-checked, and placement can't
test anything out (it needs a checked lab).

## What's here

| Path | What it is |
|---|---|
| `engine/skillmap.mjs` | Pure functions: map validation, mastery, hint credit, placement, routes, carry-over on a goal change. Runs in the browser now and in a Worker later. |
| `content/linux.json` | The Linux skill map: 4 milestones (1 ready, 3 planned), 5 lessons, placement. |
| `web/` | The app: skill map, goal and route choice, placement, lessons (notes with read-aloud, lab with hint ladder, quiz). Progress stays in the browser. |
| `web/lab.mjs` | Browser lab: v86 Linux VM with no network, driven over its serial port. |
| `serve.py` | Local dev server: 127.0.0.1 only, allow-listed folders, strict CSP. |

## Rules the engine enforces

- A lesson is **mastered** with 80%+ on its quiz and a lab finished without the full answer.
  Using the full answer (hint 4) means it comes back for review instead.
- **Hard** prerequisites lock a lesson; **soft** ones only shape the keep-open route.
- **Placement** tests out a lesson only if every placement item for it was right *and* the
  placement lab passed. Safety lessons (`no_test_out`) are never tested out.
- Changing your goal recalculates the route and shows which finished lessons carry over.

## Tests

```bash
node --test 'obolus/**/*.test.mjs'                  # engine
python3 -m pytest tests/test_obolus_content.py      # content checks (the authoring gate)
```
