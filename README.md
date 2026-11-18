# cert-quiz

A private certification-exam quiz partner that runs on **your own local LLMs**. Nothing leaves your network.

It ships with a CompTIA Security+ SY0-701 pack. Other exams are just another JSON file in `packs/`.

## How it works

- **Two models, cross-checked.** One model writes a multiple-choice question for a specific exam topic. A second model answers the same question on its own. If it disagrees with the answer key, or calls the question flawed, the question is marked **DISPUTED** and left out of your score. Different model families rarely make the same mistake, so a disagreement is a signal to check the source.
- **Covers the whole syllabus.** Each question targets one topic from the pack (385 topics in the SY0-701 pack), unseen and recently-missed topics first.
- **Adapts to you.** Mastery per objective is recency-weighted (7-day half-life). Weak objectives come up 3–4x as often as mastered ones while keeping the exam's domain weighting. Difficulty is set per objective (easy < 50%, exam level 50–85%, hard > 85%).
- **Spaced review.** Missed questions come back after 1, 3 and 7 days and retire after three correct reviews.
- **Honest scoring.** After a correct answer you can mark it as a guess. A guess counts half, goes into the review queue, and resets a review cycle.
- **No answer-position bias.** Options are shuffled locally, because models put the right answer in the same slot far too often.
- **No waiting.** The next question is generated (and checked) while you answer the current one. After each answer you can ask the tutor follow-up questions.

## Requirements

- Python 3.10+ (standard library only)
- Two OpenAI-compatible chat endpoints, e.g. [llama.cpp](https://github.com/ggml-org/llama.cpp) `llama-server` (one is enough with `--verify none`, but you lose the cross-check)

## Setup

```bash
git clone <this repo> ~/Projects/cert-quiz
ln -s ~/Projects/cert-quiz/cert_quiz.py ~/.local/bin/cert-quiz
```

Providers are named; each name maps to environment variables:

| Variable | Meaning |
|---|---|
| `JSAI_<NAME>_URL` | Base URL, e.g. `http://<host>:8080` (with or without `/v1`) |
| `JSAI_<NAME>_API_KEY` | API key. Never pass keys as command-line arguments (`ps` and shell history expose them) |
| `JSAI_<NAME>_API_KEY_FILE` | Optional: read the key from a file instead |
| `JSAI_<NAME>_MODEL` | Optional model id/alias |
| `CERT_QUIZ_WRITER` / `CERT_QUIZ_CHECKER` | Provider names (default `x3` and `desktop`) |
| `CERT_QUIZ_PACK` | Default pack (default `sy0-701`) |

Load a key for the current shell without echoing it or saving it to history:

```bash
read -rs JSAI_X3_API_KEY && export JSAI_X3_API_KEY
```

## Usage

| Command | What it does |
|---|---|
| `cert-quiz --check` | Test both endpoints |
| `cert-quiz` | 10 adaptive questions |
| `cert-quiz -n 25` | 25 adaptive questions |
| `cert-quiz --mode exam -n 90` | Mock exam: pure exam weighting, no adaptation |
| `cert-quiz --mode weak -n 15` | Mostly your weakest objectives |
| `cert-quiz --domain 5` / `--objective 5.2` | Limit to a domain or drill one objective |
| `cert-quiz --difficulty hard` | Force a difficulty (default `auto`) |
| `cert-quiz --review 20` | Missed/guessed questions due today (`--all` to review early) |
| `cert-quiz --stats` | Mastery per objective, next difficulty, weakest topics, review queue, coverage |
| `cert-quiz --list-packs` / `--pack NAME` | List or choose exam packs |
| `cert-quiz --fast` | Turn off model "thinking" (faster, less careful) |

During a quiz: `A`–`D` answers, `s` skips, `q` quits. After a correct answer press Enter if you knew it, `g` if you guessed.

History is stored per pack in `~/.local/share/cert-quiz/<pack>/history.jsonl` (mode 600).

## Exam packs

A pack is a JSON file in `packs/`:

```json
{
  "id": "sy0-701",
  "name": "CompTIA Security+ SY0-701",
  "short_name": "Security+",
  "style": "Guidance for the question writer about exam style and terminology.",
  "domains": {"1": {"name": "General Security Concepts", "weight": 12}},
  "objectives": {"1.1": "Compare and contrast various types of security controls."},
  "topics": {"1.1": ["technical controls", "preventive controls"]}
}
```

Objective ids are `<domain>.<n>`. Weights are the exam's domain percentages. Topics are optional; without them the objective text is used.

## Limits

- Questions are model-written: useful for recall and weak-spot finding, **not** calibrated to the real exam, and no performance-based questions. Use a human-written timed practice exam before booking.
- The cross-check catches some bad questions, not all. When a keyed answer contradicts official material, trust the official material.
- API keys go over plain HTTP if your endpoint is plain HTTP. Put TLS in front of the server if the network isn't yours.

## Attribution

The SY0-701 pack's domain names, weights, objective titles and condensed topic terms follow CompTIA's published exam objectives. This project is not affiliated with or endorsed by CompTIA. CompTIA and Security+ are trademarks of CompTIA, Inc.

## License

MIT
