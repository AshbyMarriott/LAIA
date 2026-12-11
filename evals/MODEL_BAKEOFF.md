# Model & pipeline bakeoff

Phase 3 requires comparing 2–3 local models and optionally a single-call pipeline against the default two-call pipeline.

## Prerequisites (Linux GPU target)

```bash
docker compose up -d
docker compose exec ollama ollama pull qwen2.5:7b
docker compose exec ollama ollama pull llama3.1:8b
# optional quality jump if VRAM allows:
# docker compose exec ollama ollama pull qwen2.5:14b
```

## Run create/search eval (≥50 utterances)

Use the `evals` Compose service, which reaches Ollama on the Docker network. The harness drops every table in its database, so the service has its own, `laia_evals`.

```bash
# Once
docker compose exec postgres createdb -U laia laia_evals

docker compose run --rm --build evals \
  --utterances evals/utterances/phase3_create_search.json \
  --pipeline two_call \
  --model qwen2.5:7b
```

Repeat with `--model llama3.1:8b` (and optionally `qwen2.5:14b`).

## Single-call benchmark

The single-call pipeline classifies the message and fills its slots in one model call, instead of two. To compare it, run the same suite with `--pipeline single_call`:

```bash
docker compose run --rm --build evals \
  --utterances evals/utterances/phase3_create_search.json \
  --pipeline single_call \
  --model qwen2.5:7b
```

The schema, `SingleCallResult` in `src/laia/schemas/single_call.py`, is a `command` plus a free-form `args` object. `Orchestrator._handle_single_call` validates `args` against that command's slot model before acting.

Only the eval harness can select this pipeline. The API always uses **two_call**, until evidence shows single-call matches its accuracy with better latency.

## Decision record

After runs, update this table and set `OLLAMA_MODEL` in `.env`:

| Model | Pipeline | Create/search success | p95 latency | Notes |
|-------|----------|----------------------|-------------|-------|
| qwen2.5:7b | two_call | _TBD on GPU host_ | _TBD_ | Default candidate |
| llama3.1:8b | two_call | _TBD_ | _TBD_ | |
| qwen2.5:14b | two_call | _TBD_ | _TBD_ | Optional |

**Chosen default:** `qwen2.5:7b` + `two_call` until bakeoff results replace this.

Exit criteria from the project plan:

- ≥85% success on create/search eval
- Relative-date cases acceptable
- Results persisted under `evals/results/*.jsonl`
