# Job Radar

A tech-job tracker for Singapore whose data processing runs on **locally served LLMs**. A cloud VM crawls about 200 company career sites on a schedule and queues the work; a home GPU (RTX 4070 SUPER, 12 GB) runs the models that process it. The project covers the whole model lifecycle: distillation data, QLoRA fine-tuning, quantisation, serving, acceptance testing, monitoring and inference speed-ups.

## Models

| Task | Model | How it was built | Serving |
|---|---|---|---|
| **Posting extraction and classification**: title, location, level, years, degree, job family, track, standard level | **Qwen3-4B-Instruct + LoRA** (fine-tuned) | Distilled from **Claude Opus**: Opus labelled the training postings, a 205-posting gold set was adjudicated by hand, then QLoRA SFT (Unsloth), merge, Q8_0 GGUF | Ollama, 4 parallel slots, JSON-schema constrained output |
| **Résumé ↔ posting matching** | **Qwen3-14B** (open-source, Q4_K_M) | Chosen on a labelled benchmark against qwen3:8b, thinking mode and a 3-bit quant, scored against Opus labels | Second Ollama instance, flash attention, q8_0 KV cache |
| **Voice input** for the phone web apps | **Qwen3-ASR-1.7B** (Q8_0) | Off the shelf | llama.cpp server; weights kept in RAM, loaded into VRAM on demand |

## Architecture

```mermaid
flowchart LR
    S[Career sites] --> CR

    subgraph VM[Cloud VM]
        CR[Scheduled crawler<br/>+ rule parser] --> DB[(SQLite<br/>postings + task queue)]
        DB --> UI[Dashboard / API]
        MS[Metrics store]
    end

    subgraph GPU[Home GPU]
        WK[Workers<br/>review · matching] --> OL[Ollama<br/>Qwen3-4B SFT · Qwen3-14B]
        AS[llama.cpp<br/>Qwen3-ASR]
        MO[Monitor agent]
    end

    DB -- pending tasks --> WK
    WK -- results --> DB
    UI -- voice --> AS
    OL & AS -.-> MO -- every 15 s --> MS
```

The VM is the control plane: systemd timers crawl each source once a day, new or changed postings enter a review queue, and the dashboard reads the results. The GPU machine pulls pending work, runs it through the local models and writes the results back. It also keeps a standby copy of the database (synced every 15 min, with a failover script).

## Distillation pipeline

```mermaid
flowchart LR
    A[Crawled postings] --> B[Stratified sample<br/>held-out companies] --> C[Claude Opus labels<br/>+ hand-adjudicated gold set] --> D[QLoRA SFT<br/>Qwen3-4B] --> E[Merge into dequantised<br/>4-bit base → Q8_0 GGUF] --> F{Acceptance gate} --> G[Ollama]
```

- **Teacher:** Claude Opus. **Student:** Qwen3-4B-Instruct-2507. Training data: about 1.6k labelled postings, with validation sets from held-out companies and US postings.
- **Training:** QLoRA (r = 16), 2 epochs, about 70 minutes on the 12 GB card.
- **Exact merge:** the LoRA is merged into the *dequantised* 4-bit base it was trained on, not the fp16 base. This raised agreement on the level field with the unquantised model from 91 % to 100 %.
- **Acceptance gate:** before going live, a model must match the teacher and its own unquantised version on the gold set, with zero schema violations.

## Benchmarks

Two benchmark suites. Each has a fixed reference set and one scoring script, so every model version is compared on the same items.

| | Distilled extraction model | Résumé matching model |
|---|---|---|
| Question | Which student version and which build go to production? | Which open model (no fine-tuning) is good enough to rank postings? |
| Reference | 205-posting gold set: Claude Opus labels, with 84 disagreements against a second LLM adjudicated blind by hand. Also held-out companies (test2) and US postings | 90 résumé–posting pairs (3 synthetic profiles × 30 postings, stratified into direct / borderline / mismatch), Opus verdicts as reference. Then a real résumé × 60 postings with blind hand labels |
| Candidates | base Qwen3-4B, v1 (Gemini teacher), v2 (Opus teacher), v3 (+3 fields); each serving build | keyword baseline, qwen3:8b / 14b, thinking on / off, Q4_K_M vs UD-Q3_K_XL |
| Metrics | per-field exact agreement, schema violations, s / posting | 4-level exact and ±1, apply-vs-skip accuracy / precision / recall / F1, Spearman ρ, top-10 hits, s / pair |
| Code | `sft/predict.py` → `training/eval_preds.py`, `eval_v3.py`; served build: `sft/accept_*.py` | `training/match_bench/`: `select_set` → `label_opus` → `run_local` → `evaluate`; `self_bench` for the real résumé |

<picture><source media="(prefers-color-scheme: dark)" srcset="docs/img/bench-distill-dark.svg"><img src="docs/img/bench-distill-light.svg" alt="Distilled model versions: field agreement matrix"></picture>

Fine-tuning lifts the base model from 61.5 % to 97–98 %. Switching the teacher from Gemini to Opus mainly fixed level and degree. Serving builds of the same model:

| Build (gold set) | 8 fields vs teacher | 8 fields vs unquantised | std level vs unquantised |
|---|---|---|---|
| v2 · 4-bit LoRA (Transformers) | 98.1 % | – | – |
| v2 · Q8_0 GGUF | 97.7 % | 98.7 % identical outputs | – |
| v3 · Q8_0, LoRA merged into fp16 base | 97.4 % | 98.6 % | 91.2 % |
| **v3 · Q8_0, exact merge (production)** | **98.0 %** | **99.9 %** | **100 %** |

<picture><source media="(prefers-color-scheme: dark)" srcset="docs/img/bench-match-dark.svg"><img src="docs/img/bench-match-light.svg" alt="Matching models: metric matrix"></picture>

qwen3:14b (Q4_K_M, thinking off) won: best accuracy and F1 at an acceptable speed. Thinking mode was slower and worse, and the 3-bit quant lost recall. On the real résumé (60 postings, blind hand labels), apply-vs-skip accuracy was Opus 82 % and qwen3:14b 76 %. Moving the level and dealbreaker rules from the model into code raised qwen3:14b to 84 %. It then scored all 5,086 open postings with 0 errors.

## Inference speed-ups

| Technique | Applies to |
|---|---|
| 4 parallel decoding slots + 4 client requests in flight | review model |
| Async prefetch and write-back, batches of 32 | review worker |
| JSON-schema constrained decoding, temperature 0, output cap | review model |
| Flash attention + q8_0 KV cache, thinking mode off, trimmed prompt | 14B matcher |
| Weights memory-mapped and locked in RAM; VRAM released after 30 s idle | ASR |
| Warm-up request sent when the microphone is pressed | ASR |
| Unload after each job, GPU job queue, matcher pauses during review sweeps | all models |

## Monitoring and reliability

- **Engine metrics:** every model call records prompt/decode token counts and timings from Ollama, and the monitor turns them into tok/s, requests/min and per-request overhead.
- **GPU metrics:** a systemd agent samples nvidia-smi every 15 s (utilisation, memory bandwidth, power, SM clock, VRAM). These stand in for DCGM, which consumer GPUs don't support.
- **Failure handling:** a bad output costs that posting a retry. If the model itself is down, the engine goes on cooldown and the work is requeued without counting against the posting; a fallback engine is available.

## Results

<table>
<tr>
<td width="50%"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/img/sweep-dark.svg"><img src="docs/img/sweep-light.svg" alt="Production sweep"></picture></td>
<td width="50%"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/img/acceptance-dark.svg"><img src="docs/img/acceptance-light.svg" alt="Acceptance gate"></picture></td>
</tr>
<tr>
<td>3-hour production sweep: ~200 tok/s, 92 % GPU, flat VRAM</td>
<td>Acceptance gate: 98 % agreement with Opus, ~100 % after quantisation</td>
</tr>
<tr>
<td><picture><source media="(prefers-color-scheme: dark)" srcset="docs/img/io-fix-dark.svg"><img src="docs/img/io-fix-light.svg" alt="I/O fix"></picture></td>
<td><picture><source media="(prefers-color-scheme: dark)" srcset="docs/img/quant-dark.svg"><img src="docs/img/quant-light.svg" alt="Quantisation comparison"></picture></td>
</tr>
<tr>
<td>Profiling: the bottleneck was client I/O, not the GPU (6.9 s → 1.25 s per posting)</td>
<td>Quantisation: 3-bit saved VRAM but broke recall, so Q4_K_M stays</td>
</tr>
</table>

## Repository layout

```
jobtracker/        application (runs on the cloud VM)
  sources/           adapters for 199 career sites (Workday, Greenhouse, Lever, Ashby, Feishu …)
  crawl.py           scheduled crawler and rule-based parser
  review/            LLM review: prompt, engines, worker, Ollama client with metrics
  match/             résumé ↔ posting matching worker
  salary/            salary estimate built on the model's classification fields
  server.py          dashboard API
training/          distillation data: sampling, Opus labelling, adjudication, dataset builds, gold-set scoring
  match_bench/       matching benchmark: pair selection, Opus reference, local runs, metrics, real-résumé set
sft/               QLoRA training, exact merge, GGUF conversion, acceptance gate
  serving/           Ollama Modelfiles and parallel-slot config
  bench/             throughput and profiling scripts
monitoring/        GPU + inference metrics agent (systemd)
asr/               Qwen3-ASR speech service (llama.cpp gateway, RAM pinning, warm-up)
deploy/            systemd units for VM / standby / GPU machine, deploy and failover scripts
web/               dashboard front end
docs/              runbook, source notes, charts
```

**Stack:** Python · SQLite · Unsloth / PEFT / bitsandbytes · llama.cpp · Ollama · Qwen3 · Claude Opus (teacher) · systemd · Tailscale

<sub>Code only: datasets, model weights and credentials are not included.</sub>
