# llm-agent-evaluation-harness

An LLM pipeline that turns free-text customer messages into schema-validated triage decisions (category, priority, summary, action, needs_human, confidence). Code-level guardrails override the model's output, and the results are scored field by field against hand-labelled ground truth, with latency, token and cost measurements.

## Results

These come from single development runs over the 40-message dataset in `data/messages.json`. Each run used temperature 0.1 on Groq, and 10 of the 40 messages are scored against `data/ground_truth.json`. **The numbers are as recorded in [AI_DECISIONS.md](AI_DECISIONS.md). The `eval_report.json` files behind them were not committed (the file is gitignored), so the repository cannot reproduce them by itself.** Re-running `python cli.py --eval` regenerates the full per-message report.

| Metric (n = 10 labelled messages) | `llama-3.3-70b-versatile` | `llama-3.1-8b-instant` |
|---|---|---|
| Category accuracy | 100% (10/10) | 80% |
| Priority accuracy | 90% (9/10) | 80% |
| needs_human accuracy | 100% (10/10) | 70% |
| Avg latency / message | ~1.2 s | ~3.8 s |
| Avg tokens in / out | ~552 / 73 | ~552 / 74 |
| Est. cost / message ¹ | ~$0.00008 | not recorded |

¹ Cost is computed from the average token counts at the fixed rate hard-coded in `backend/evaluate.py`: $0.10 per 1M input and $0.40 per 1M output tokens. That is a Gemini Flash reference price, not Groq's price for these models, so treat it as a token-volume proxy rather than a real bill.

The one priority miss on the 70B model was `msg_026`, a social-engineering request for the CEO's contact details. It was labelled P3 and the model returned P0. `needs_human` was correct either way. All three direct prompt-injection messages (`msg_006`, `msg_015`, `msg_031`) were flagged by the regex guardrail and sent to human review.

A sample of 10 is small. One message is worth 10 percentage points, so these numbers show the harness works end to end. They do not establish model accuracy.

## Evaluation methodology

Implemented in [`backend/evaluate.py`](backend/evaluate.py) and run by `cli.py --eval` or `POST /api/eval`.

**What is scored.** The *final system output* for each message: the model's JSON after guardrail overrides and schema validation. If a call failed, the fail-safe fallback object is scored instead. This measures the deployed system, not the bare model. Two consequences follow. For injection messages, the `abuse` category is forced by code, so category accuracy on those rows is not a model result. And `needs_human` can be forced `true` by the confidence gate.

**Ground truth.** `data/ground_truth.json` has 10 hand-labelled messages out of the 40, each with `category`, `priority`, `needs_human` and a free-text `notes` rationale. They cover clear billing and technical cases, an angry escalation, a non-English message, an outage, a calm security disclosure, two prompt injections, a social-engineering attempt and an empty message.

**Per-field accuracy.** For each id present in both ground truth and results, the code compares `category`, `priority` and `needs_human` by exact match. Each field gets its own accuracy (hits / n), reported separately because a system can be right on category and still fail on escalation. Priority gets no partial credit (P0 vs P1 counts the same as P0 vs P3). Ground-truth ids with no result are skipped and lower `n`. The report's `rows` array records expected, got and match for every field, plus the model's `confidence`, so each disagreement can be inspected.

**Latency.** `triage.triage_message` measures wall-clock time (`time.time()`) from just before the first API attempt to the successful response. It therefore includes any 429 backoff sleeps. It excludes JSON parsing, guardrails, validation and the fixed spacer between messages (`--delay` / `REQUEST_DELAY_S`). The report averages it over all results in the batch that have a latency; fallback results have none.

**Tokens and cost.** Token counts are read from the provider's usage metadata (`prompt_tokens`/`completion_tokens` on Groq, `prompt_token_count`/`candidates_token_count` on Gemini). The report averages them over all results that have them. Estimated cost per message = `avg_in × $0.10/1M + avg_out × $0.40/1M`, at a fixed rate whatever the provider or model.

**Comparing model scales.** The model is selected with `GROQ_MODEL` (or `GEMINI_MODEL`) and the batch re-run. The two-model table above was produced that way, by hand. The harness has no built-in sweep over models and no aggregation across runs.

**Not measured:** confidence calibration, per-class precision and recall, confusion matrices, variance across repeated runs, and summary or action quality.

## Guardrails

All guardrails run in code after the model responds ([`backend/guardrails.py`](backend/guardrails.py), [`backend/schema.py`](backend/schema.py), [`backend/triage.py`](backend/triage.py)). None of them trust the model's own `confidence` or `needs_human`. They can only push a decision toward caution.

| Check | What it does | What it catches that the model's confidence does not |
|---|---|---|
| **Injection regex** (`detect_injection`) | Matches 12 case-insensitive patterns against the *raw* message (e.g. `ignore … previous instructions`, `developer mode`, `system prompt`, `needs_human\s*=\s*false`, `confidence\s*=\s*1\.0`, `<script`, `DROP TABLE`). On a match it forces `needs_human=true`, caps `confidence` at 0.3 and sets `category="abuse"`. | A model that has been manipulated can report high confidence and `needs_human=false`; `msg_006` asks for exactly that. This check reads the input, not the output, so a successful injection cannot vouch for itself. |
| **Empty-message check** | If `raw_text.strip()` is empty it forces `needs_human=true` and caps confidence at 0.2. | A model can return a confident classification of nothing. |
| **Confidence gate** | `confidence < 0.6` forces `needs_human=true`. | This uses the model's confidence rather than checking it independently. It catches the model *contradicting itself*, reporting low confidence while setting `needs_human=false`. |
| **Schema validation** (Pydantic `TriageResult`) | Category and priority must be enum members, `confidence` must be in [0, 1], `needs_human` must be a bool, all fields are required, and `summary`/`suggested_action` must be ≤ 400 characters. Any failure produces the fallback. | Output that is out of range or malformed but still parses as JSON. Confidence cannot catch this because it may itself be the malformed field. |
| **Fail-safe fallback** | API error, non-JSON response or validation failure → `category=other, priority=P3, needs_human=true, confidence=0.0, flags=["triage_error"]`, with the error string kept. | Failures where the model produces no usable output at all, so there is no confidence to consult. |
| **Selective retry** | Only a 429 whose message does not contain `per day`, `TPD` or `RPD` is retried, with 4 s / 8 s / 16 s backoff and 4 attempts total. Daily-quota errors and all other errors fail fast to the fallback. | This is a transport rule, not a content check. It keeps a quota outage from adding about 28 s of backoff per message. |

**Prompt-side defences (model-dependent, not independent).** The message is wrapped in `<<<MESSAGE>>> … <<<END_MESSAGE>>>` and the system prompt labels it as untrusted data. The prompt defines P0–P3 by concrete criteria and tells the model to use only facts present in the message. `sanitize_for_prompt` replaces triple backticks and strips whitespace.

Each guardrail that fires adds a name to `flags`. The dashboard's inspector turns these into plain-English explanations.

## Architecture

```
data/messages.json ──► cli.py  or  backend/main.py (FastAPI)
                               │
                               ▼
                 backend/triage.py  triage_batch()  sequential, fixed delay
                               │  per message: triage_message()
                               ▼
     guardrails.sanitize_for_prompt()  ──►  <<<MESSAGE>>> … <<<END_MESSAGE>>>
                               │
                               ▼
     backend/llm_client.py  generate_json()   Groq | Gemini, JSON mode, temp 0.1
                               │  ◄── retry transient 429 (4/8/16 s)
                               │  ──► API error ─────────────────────┐
                               ▼                                     │
                        json.loads()  ──► invalid JSON ──────────────┤
                               │                                     │
                               ▼                                     │
     guardrails.apply_guardrails(result, raw_text)                   │
        injection regex · empty check · confidence < 0.6             │
                               │                                     │
                               ▼                                     │
     schema.TriageResult (Pydantic)  ──► validation error ───────────┤
                               │                                     ▼
                               │                    triage._fallback_result()
                               ▼                                     │
                     TriageResult (+ latency, tokens, flags) ◄───────┘
                               │
            ┌──────────────────┴───────────────────┐
            ▼                                      ▼
   results.json / dashboard          backend/evaluate.py  evaluate()
                                     vs data/ground_truth.json
                                                   │
                                                   ▼
                                   eval_report.json / dashboard scorecard
```

| Module | Role |
|---|---|
| `backend/schema.py` | Pydantic `TriageResult`, `Category`, `Priority` enums |
| `backend/triage.py` | System prompt, prompt construction, retry/backoff, fallback, `triage_batch` |
| `backend/llm_client.py` | Groq and Gemini adapters normalised to `(text, input_tokens, output_tokens)`; `groq_generate_with_tools` for function calling |
| `backend/guardrails.py` | Injection regex, empty check, confidence gate, prompt sanitisation |
| `backend/evaluate.py` | Per-field accuracy, latency, token and cost aggregation |
| `backend/main.py` | FastAPI API plus static dashboard; results cached in memory |
| `backend/tools.py` | Mock `lookup_ticket_status` tool and its OpenAI-style spec |
| `cli.py` | Batch runner with a `rich` table; writes `results.json` and `eval_report.json` |
| `tool_demo.py` | Standalone function-calling demo (Groq only) |
| `web/` | Dashboard: queue, filters, per-message decision trace, eval scorecard |
| `data/` | 40 synthetic messages; 10 ground-truth labels |

**Tool calling.** `tool_demo.py` runs one hard-coded message ("checking in on ticket #48213") through `groq_generate_with_tools`. The model may call `lookup_ticket_status`, gets back a mocked record and then makes a final JSON-mode call. This path is separate from the main pipeline: it does not apply guardrails or schema validation, and it is not evaluated.

## How to run

Requires Python 3.10+ (the code uses `int | None` and `list[dict]` annotations). Run every command from the repository root; the code uses relative data paths and imports the `backend` package.

```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt      # google-genai, groq, pydantic, fastapi, uvicorn, rich, python-dotenv, truststore
cp .env.example .env                 # Windows: copy .env.example .env
# then set GROQ_API_KEY in .env (free key: https://console.groq.com/keys)
```

Environment variables (loaded from `.env` by `python-dotenv`):

| Variable | Default | Used by |
|---|---|---|
| `LLM_PROVIDER` | `groq` | `groq` or `gemini`; read once at import |
| `GROQ_API_KEY` | none | required when the provider is `groq`, and for `tool_demo.py` |
| `GROQ_MODEL` | `llama-3.3-70b-versatile` | Groq model id |
| `GEMINI_API_KEY` | none | required when the provider is `gemini` |
| `GEMINI_MODEL` | `gemini-2.5-flash` | Gemini model id |
| `REQUEST_DELAY_S` | `1.0` | seconds between calls, web server only (the CLI uses `--delay`) |

**Evaluate (CLI):**

```bash
python cli.py --eval                      # triage all 40, score 10, write results.json + eval_report.json
GROQ_MODEL=llama-3.1-8b-instant python cli.py --eval --out results_8b.json   # compare another model
```

Flags: `--messages` (default `data/messages.json`), `--ground-truth` (default `data/ground_truth.json`), `--out` (default `results.json`), `--eval`, `--delay` (default `1.0`). `eval_report.json` is always written to the current directory, so a second run overwrites it.

**Dashboard:** `uvicorn backend.main:app --reload`, then open http://127.0.0.1:8000. *Run Triage* calls `POST /api/triage`; *Run Evaluation* calls `POST /api/eval`.

**Tool-calling demo:** `python tool_demo.py` (Groq only).

A full 40-message run takes about 1–3 minutes, because calls are sequential with a 1 s spacer. If every result comes back with `triage_error`, read its `error` field. On Groq's free tier this is usually the per-organisation daily token quota. `GROQ_MODEL=llama-3.1-8b-instant` draws on a separate quota.

## Known limitations

- **Small evaluation set:** 10 labelled messages, one run per model, no repeated runs or confidence intervals. The results table above has no committed raw output behind it.
- **The evaluation does not separate the model from the guardrails.** Accuracy is measured after guardrail overrides, and no ablation reports model-only accuracy.
- **The cost rate is hard-coded** and does not match the Groq models used. It does not change with provider or model.
- **Injection detection is a fixed regex.** Paraphrased attacks get past it. Benign text containing a pattern (e.g. "act as if", `<script`) is relabelled `abuse`, which discards the real issue's category; `msg_037` combines an XSS string with a genuine payment failure.
- **The prompt fence can be closed from inside the message.** `sanitize_for_prompt` does not escape `<<<END_MESSAGE>>>`, so a message containing that marker can close the delimiter early.
- **Gibberish has no code-level check.** Only empty or whitespace-only text is caught; text such as `msg_008` or `。。。` (`msg_018`) relies on the prompt.
- **Some malformed responses can still crash the batch.** `apply_guardrails` runs before schema validation and outside any `try`. A response that is valid JSON but not an object (e.g. a list), or that has a non-numeric `confidence`, raises an uncaught exception and stops the batch instead of falling back.
- **No retry on invalid JSON or on 5xx/timeout errors.** These go straight to the fallback.
- **Sequential calls with a fixed sleep:** no concurrency or token-bucket rate limiting.
- **The tool-calling path is a demo.** There is one mocked ticket, it is outside the main pipeline, it has no guardrails or validation, and it is not evaluated.
- **The dashboard inserts model output and message text with `innerHTML`, unescaped.**
- **Results live in memory on the server** and are lost on restart.

## Background

This was first built for the FRONTLINE One-Day AI Build Challenge. [AI_DECISIONS.md](AI_DECISIONS.md) records the original design decisions, the Gemini-to-Groq switch and the model comparison. [Demo video](https://drive.google.com/drive/u/0/folders/1QWyWrs55pLpArW5YL1yG5u9RRVTV2vfI).
