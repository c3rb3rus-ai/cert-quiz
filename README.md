# secplus-quiz

A private CompTIA Security+ SY0-701 practice-question partner that runs on your own local LLMs.

- One local model writes multiple-choice questions on the official SY0-701 objectives, weighted like the real exam.
- A second model answers each question on its own. If it disagrees with the answer key or calls the question flawed, the question is marked **DISPUTED** and left out of your score.
- Answer options are shuffled locally; the next question is generated while you answer the current one.
- History, stats, weak-objective mode and a review queue for missed questions.

Standard library Python 3.10+, OpenAI-compatible endpoints (e.g. llama.cpp `llama-server`). Configure with
`JSAI_<NAME>_URL` and `JSAI_<NAME>_API_KEY` (default providers: `x3` writes, `desktop` checks).

Not affiliated with or endorsed by CompTIA. Model-written questions can be wrong; check disputed items against official material.
