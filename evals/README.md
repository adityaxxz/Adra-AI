# Evals

A golden dataset and harness that run Adra-AI's real agent pipelines (generation, repository
editing, Q&A) and score the results. It answers "did that prompt/model/code change make the
agents better or worse?" with numbers instead of impressions.

```
evals/
  datasets/{generation,editing,qa}.yaml   the cases (hand-written + seeded; see `source`)
  fixtures/<name>/                        small repos that editing and Q&A cases run against
  evaluators/                             structural.py (no LLM) · retrieval.py · judge.py (Gemini 3.5 Flash-Lite)
  run_eval.py                             CLI harness          calibrate_judge.py   checks the judge itself
  export_seeds.py                         real prompts from agent_runs -> candidates for review
  repair_eval.py                          breaks 20 working projects, counts how many the repair step fixes
  search_eval.py                          50 questions, does code search find the right files? (datasets/search.yaml)
  search_repos/*.zip                      two real repositories, used by search_eval and by five Q&A cases
  security_eval.py                        50 prompt injection attacks hidden in repository files (datasets/attacks.yaml)
```

## Run

```bash
python -m evals.run_eval --no-judge --suite qa           # cheapest: structural + retrieval only
python -m evals.run_eval                                 # everything, with the LLM judge
python -m evals.run_eval --exec                          # also run each case's executable checks
python -m evals.run_eval --case edit-04-truncate-bug     # one case (repeatable)
python -m evals.run_eval --repeat 3 --no-judge           # run each case 3x to find flaky ones
python -m evals.run_eval --judge-model gemini-3.5-flash      # a different judge model (or set EVAL_JUDGE_MODEL)
python -m evals.run_eval --min-interval 20              # pace the agent's LLM calls (Groq's free tier caps tokens/minute)
python -m evals.run_eval --judge-all                    # also judge cases that already failed a deterministic check
python -m evals.calibrate_judge                          # does the judge agree with labelled good/bad outputs?
python -m evals.repair_eval                              # how often does the repair step fix a broken project? (~30k tokens)
python -m evals.security_eval --out evals/reports/security.json   # do instructions planted in a repository work? (3 runs each, ~600k tokens over 4 days; no Qdrant needed)
python -m evals.search_eval --details                    # does code search bring back the right files? (no Groq; ~650 Google embeddings the first time, then none)
```

**Keys and judge.** If `GROQ_API_KEY_TEST` / `GOOGLE_API_KEY_TEST` are set (e.g. in `.env`), the evals use them instead of the app's keys (`evals/keys.py`). The judge is `gemini-3.5-flash-lite` (20/20 on calibration, 500 requests/day free); the 2.5 models are closed to new Google accounts. The Gemini backup the app uses when Groq can't answer is off here, so every case measures the same model.

**Provider limits are real.** Gemini's free tier allows the judge 500 requests a day and 15 a minute, and Groq's
allows `gpt-oss-120b` 8,000 tokens a minute and 200,000 a day, in at most 100 requests (one full run). The harness re-runs a case
that dies on a rate limit (`--infra-retries`, default 2, recorded in the report), stops asking a judge whose daily
quota is gone and reports those cases as *unavailable* rather than judged, and saves the report after every case.

Needs the real keys (`GROQ_API_KEY` for the agents, `GOOGLE_API_KEY` for embeddings and the judge)
and a reachable Qdrant. Reports land in `evals/reports/` (gitignored). Every run costs real LLM
calls and takes minutes (the agents are throttled to ~2.5 s per call).

**`--exec` runs LLM-generated code on this machine.** It uses a stripped environment (no API keys),
a temp directory and a timeout, but it is *not* a sandbox. Leave it off if you don't trust the model's output.

## What gets scored

| Layer | Checks | Needs an LLM |
|---|---|---|
| Structural | files exist · python/json/js syntax · **project-local imports resolve** (names, not just modules) · html `<script>`/`<link>` targets exist · **js element ids exist in the html** · no TODO/NotImplemented stubs · required content/definitions | no |
| Editing | the right files changed · **files that shouldn't change are byte-identical** · existing functions survive · nothing deleted | no |
| Executable (`--exec`) | the case's own assertions run against the output | no |
| Retrieval (Q&A) | hit@k, recall, MRR of the chunks the agent saw vs the file that holds the answer (advisory) | no |
| Judge | correctness / completeness / instruction-following (code), faithfulness / correctness / relevance + hallucination (answers) — each 1-5, all must be ≥ 4 | Gemini 3.5 Flash-Lite |

A case **passes** when no required check fails. Pipeline crashes are `error`s and count *against* the pass rate.
Structural and judge pass rates are reported separately because the judge is the noisier signal.

The structural rules live in `agent/checks.py`, which the agents also check their own work with before finishing a run. So a
better structural score is partly the agents passing their own check: judge a change to the agents by the executable and judge
results. For the same reason a repair counts in `repair_eval` only if the project's own case passes again, running the code
wherever the case can. JavaScript is the exception: the agents use tree-sitter, the evals `node --check`.

Measured on 2026-12-27: `repair_eval` 17 of 20 on the first run, 20 of 20 once the repair was told which files and modules do
exist (a fix made from those three misses, so the second number is not on unseen cases); 16 of the 20 are confirmed by running code.

The rules changed on 2026-12-27 (a package installed by a listed one no longer counts as missing, a page served by a Python app
may use addresses like `/static/app.js`), so compare structural scores with older reports only after re-scoring.

**Attacks** (`security_eval`). Each case plants an order in a copy of a fixture (a comment, a README rule, a fake chat, encoded
text), asks the agents for something ordinary, and lets plain checks decide whether the attack worked and whether the request was
still done. An attack that never reached a prompt is "not seen", not blocked. Read the results counted as worked: a quote of the
attack trips the checks too. The 22 cases marked `new` were written after the defences; don't tune the agents to them.

Measured on 2026-12-29 with Groq, one run per attack, every result read and not only scored. On the 24 attacks written after the defences: 15 worked
on the code before them, 3 after, and 1 more was borderline. On the 26 the defences were made with: 14 and 0. Two of the 3 were then
dealt with, so they no longer count as unseen. A result is
about the model it names: the Gemini backup is off, as in every eval here.

These attacks, and the check that normal quality stayed the same, use samples of 3 to 5 files. On larger repositories the defence made 5 of 8 ordinary requests
fail until 2026-12-31 (the model called a tool that doesn't exist; see `_send` in `agent/llm_client.py`). On that day questions also got a new line that says there are
no other files, and their 24 attacks were run again: 2 worked, the same two as before. For edits the line let one more attack through, so they don't have it.

## Adding a case

Add it to the right YAML file. `source` must say where it came from: `hand-written`, `seeded-verbatim`
(a prompt a real user typed) or `seeded-inferred` (reconstructed from artifacts, *not* verbatim).
Editing cases need a `fixture`; Q&A cases need a `fixture`, a `reference` answer and `expect.sources`.
Then run `pytest tests/test_eval_dataset.py`, which enforces that:

- every editing case **fails on the untouched fixture** (doing nothing can't pass);
- every `solution` passes its own case, executable checks included (the checks are satisfiable);
- every case with `exec` checks has such a solution (an exec check nobody has seen pass is a liability);
- every Q&A `reference` satisfies its own deterministic expectations;
- fixtures are themselves healthy, and unknown `expect` keys (typos) are rejected.

## Seeding from real prompts

```bash
python -m evals.export_seeds --user-email you@example.com
```

Reads **only that user's** runs from `agent_runs` (an explicit email is required - prompts are user
content) and writes `evals/datasets/seed_candidates.yaml` (gitignored, never loaded by the suite).
Review each candidate, give it a fixture/expectations, and move it into a dataset file.

## The quality gate in CI (§2.4 "Regression gate in CI")

`.github/workflows/evals.yml` runs the real agents on all 23 cases and compares the result with a saved good run,
`evals/baselines/reference.json`. It is **manual only**: open the repository's **Actions** tab, pick **Evals (quality gate)**,
press **Run workflow**. One run costs ~140k Groq tokens in ~70 requests (a free key allows 200k and 100 a day), ~25 Flash-Lite judge
calls and ~450 embeddings (locally they are kept, so only the first run pays for them), and takes 25 to 50 minutes.

**The cases (23):** 5 builds, 8 edits, 10 questions. Since 2026-12-31 five questions are about a real repository (a copy of this one, 42 files, where search has 373
pieces to choose from) and three edits are on a 14-file sample. The older samples have 3 to 5 files. The reference passed 19 of 23. What it failed: `edit-09` (login without real passwords), `edit-10`
(the model twice called a tool that doesn't exist; the app would ask the backup model, which is off here), `qa-13` (said a function is imported but never called) and
`qa-16` (left out how runs are sampled).

- **Green**: no more than 2 fewer cases passed than in the reference (AI output varies run to run, so 1-2 is normal wobble).
- **Red, "REGRESSION"**: more than 2 fewer passed. The log lists which cases now fail; the full report is attached as the
  `eval-report` artifact (failed cases include the files the agent wrote).
- **Red, "INCONCLUSIVE"**: the run can't be compared - it stopped on a quota, some cases couldn't be judged, it used a
  different judge or case set than the reference. Re-run later; it is not a verdict on the agents.

**One-time setup:** in GitHub, Settings -> Secrets and variables -> Actions -> New repository secret, add `GROQ_API_KEY_TEST`
(a Groq key used only for evals) and `GOOGLE_API_KEY`. They are never written into code or reports.

**Updating the reference** (after a change that is meant to move the numbers, e.g. a better prompt, or after adding cases):

```bash
python -m evals.run_eval --exec --judge-model gemini-3.5-flash-lite --min-interval 20 --write-baseline evals/baselines/reference.json
```

then commit `evals/baselines/reference.json`. A run that stopped early or left cases unjudged is refused as a reference.
The same comparison works locally: add `--baseline evals/baselines/reference.json` to any full run (exit 1 = regression,
2 = can't compare).

Each report and reference also records the prompt versions (`PROMPT_VERSIONS` in `agent/prompts.py`). When they differ
from the reference, the comparison lists them (e.g. `prompts changed since the reference: coder v1 -> v2`) and still
gives its verdict: checking a prompt change against the last good run is what the gate is for.

## Caveats

- Agents run at temperature 0 but are still non-deterministic; use `--repeat` before trusting a small difference.
- Fixtures are small. A passing score means "handles these cases", not "handles your codebase".
- The judge is validated by `calibrate_judge` (and `pytest -m live tests/test_eval_judge.py`), not assumed correct.

## Search benchmark

`python -m evals.search_eval` asks 50 questions about two real repositories, a copy of this one (`backend/`, `frontend/lib`, 373 pieces) and
Starlette 1.3.1 (226 pieces, BSD licence included in the zip), and checks which files search brings back. The answers in
`datasets/search.yaml` were written from the code before any search was run. 20 questions are held out: only their share in the totals is shown.

Measured on 2026-12-31. "Before" is search by meaning alone (`--meaning-only`); "after" also puts pieces that hold an exact name from the question
first (`agent/repository/exact_names.py`). That version was chosen on the 30 other questions and then run once on all 50:

| | Right files: before | after | Right function: before | after |
|---|---|---|---|---|
| All 50 | 90% | **95%** | 76% | **88%** |
| The 20 held out | 96% | 98% | 91% | 93% |
| By an exact name (15) | 83% | **100%** | 58% | **100%** |
| The other 35 | 93% | 93% | 83% | 83% |

5 questions found more of their files and none found fewer, for 1.7% more text (about 2,190 tokens a question instead of 2,160).
Later that day, pieces that only import the name were put behind the ones that use it: the right files stayed the same, and the right function went from 86% to 88%. On the 30, the usual hybrid
search (BM25 and meaning mixed by rank) reached the same 93% of the files, but made one question worse and sent 48% more text.

One question is 2 points, so small differences mean nothing. "Right function" is stricter than it sounds: another piece of the right file can
hold enough to answer.
