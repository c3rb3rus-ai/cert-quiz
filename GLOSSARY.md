# Glossary

The words cert-quiz's code, tests and docs use, each with one meaning.
These terms cover every pack (Security+, Linux, Python). Facts that belong to one
pack, such as SY0-701 domain names and weights, stay in that pack's JSON file.

Settled 2026-12-07 (glossary round 1).

## Content

- **Pack**: one JSON file in `packs/` describing a course: its domains, objectives, topics, resources and labs.
- **Domain**: a top-level area of a pack (for example, SY0-701 Domain 2).
- **Objective**: a numbered goal inside a domain (for example, 1.4). Mastery is tracked per objective.
- **Topic**: one testable fact or skill listed under an objective. The Writer draws items from topics.
- **Item**: one generated, checked question: multiple choice, multi-select or PBQ. "Question" is fine in the UI; code and tests say item.
- **Command item**: an item answered by typing a command (packs opt in with `item_types`). Graded against an accepted list after normalizing spaces; case and quotes count.
- **Spot-the-bug item**: a multiple-choice item that shows a short code snippet (in ``` fences) and asks which line is the flaw or which change fixes it.
- **Related exam objective**: a link from a pack objective to an objective in another exam (for example Python 5.2 to Security+ 2.4), shown in the study guide. Packs set it in `related`.
- **PBQ**: performance-based item (ordering, matching, table, multi-part). It can earn partial credit.
- **Study guide**: the per-objective notes, resources and labs shown in the Study guide tab or with `--guide`.

## Using it

- **Home-screen app**: the browser version installed to a phone's home screen or as a desktop app (a PWA). Same server and login; it keeps its own copy of the session token.

## Labs

- **Host lab**: a written exercise you do on your own machine. Nothing checks it automatically.
- **Sandbox lab**: an auto-checked terminal lab that runs in the isolated container (`cq_lab.py`).
- Avoid: bare "lab" where the kind matters.

## Scoring

- **Item score**: 0 to 1 for one answered item. PBQs can score in between.
- **Mastery**: per objective, 0 to 1, weighted toward recent answers, and it decays over time.
- **Readiness**: an exam-weighted percentage across domains, capped by the weakest domain.
- Avoid: bare "score". Say which of the three you mean.

## Confidence

- **Understanding rating**: your 1 to 5 self-rating after each answer. Rating 1 is "Guessed".
- **Data confidence**: low, medium or high. It says how much answer history backs a readiness or time-to-ready number.
- Avoid: bare "confidence". The Checker's own confidence in its answer is part of a Disputed note, not a user-facing term.

## Models

- **Writer**: the model that generates items.
- **Checker**: a second model that answers each item independently and critiques it.
- **Disputed**: an item where the Writer and the Checker disagree. It is excluded from sessions.

## Running the quiz

- **Session**: one run of N items in one mode (adaptive, weak, review, domain).
- **Mock exam**: a saved, full-length, non-adaptive exam you can retake (`--prepare-exam`, `--exam-sim`).
- **Outside practice exam**: a score from a human-written practice exam (for example MeasureUp), logged by hand. Shown next to Readiness; never changes it.
- **Review queue**: items due again under spaced review (1, 3 and 7 days).
