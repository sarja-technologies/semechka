# Work model matrix (measured 2026-11-30)

This page lists what each candidate Work model can do on the DGX Spark's llama.cpp router (build `b1-8d60873`, `--models-max 3`). Most figures were measured with `scripts/spark/work2_probe.py` (battery 1) on 2026-11-30. Each model ran as its own Spark Control job (`spark-run --detach`). Nothing was loaded on the router before the run, so every model the probe loaded was unloaded again afterwards. The raw results are in [`model-probes-2026-11-30.json`](model-probes-2026-11-30.json), and an administrator can import them with `semechka.work.modelcaps.import_probe_results(st, s, path)`.

A **verdict** of *native* means all of these passed: a native tool round trip (call, then the result is used), multi-turn retention and a basic streamed answer. *Not probed* means nothing was loaded; the reason is given.

| Model | Family | Context / request | Parallel | Tools | Structured | Reasoning | Vision | Measured latency | Memory | Verdict | Evidence date |
|---|---|---|---|---|---|---|---|---|---|---|---|
| qwen3.6-35b-a3b | Qwen | 65 536 (router n_ctx; models.ini 131 072 / 2) | 2 (2 requests served side by side: 3.65 s / 3.66 s) | **native**; 2 parallel calls in one reply | yes (json_schema, 17.4 s) | yes (`reasoning_content`; thinking-off works) | configured (mmproj), not exercised | basic 2.96 s, TTFT 0.73 s; tool call 2.26 s + answer 1.81 s | about 26.4 GiB drop on load (profiles.json 29.6 GiB); load 38 s | native | 2026-11-30 probe |
| qwen3-4b-instruct-2507 | Qwen | 32 768 (65 536 / 2) | 2 (side by side: 0.15 s each) | **native**; 2 parallel calls | yes (1.3 s) | no (no reasoning channel) | no | basic 0.13 s, TTFT 0.08 s; tool call 0.89 s + answer 0.64 s | about 8.4 GiB (verified file 7.9 GiB); load 6 s | native | 2026-11-30 probe |
| gemma-4-26b-a4b | Gemma | 65 536 (131 072 / 2) | 2 (side by side: 4.19 s / 4.18 s) | **native**; 2 parallel calls | yes (10.7 s) | yes (`reasoning_content`; thinking-off works) | configured (mmproj), not exercised | basic 3.49 s, TTFT 1.00 s; tool call 3.53 s + answer 1.01 s | about 26.2 GiB drop on load, 33.7 GiB released (profiles.json 32.7 GiB, peak 37.4 GiB); load 51 s | native | 2026-11-30 probe |
| qwen3-coder-next | Qwen | 65 536 (131 072 / 2, configured) | 2 (configured) | native per models.verified.json (one-tool round trip; coding agent compatible) | not measured | not measured (models.json: no) | no | — | 48.9 GiB (verified file), peak 55.6 GiB | **not probed**: memory. 61.3 GiB was available and it needs 48.9 + 16 GiB, so `spark-run` refused (exit 75) | 2026-11-10 verified file |
| gpt-oss-120b | gpt-oss | 65 536 (131 072 / 2, configured) | 2 (configured) | native per models.verified.json | not measured | not measured (models.json: yes) | no | — | 63.0 GiB (verified file) | **not probed**: memory. 61.3 GiB was available and it needs 63.0 + 16 GiB, so `spark-run` refused (exit 75) | 2026-11-10 verified file |
| qwen3.8-27b-agent | Qwen | 131 072 (131 072 / 1) | 1 (2 requests ran one after the other: 2.15 s, then 3.83 s) | **native**; 2 parallel calls in one reply | yes (9.0 s) | yes (`reasoning_content`; thinking-off works) | configured (mmproj), not exercised | basic 3.63 s, TTFT 1.81 s; tool call 3.72 s + answer 3.07 s | about 32.3 GiB drop on load, 38.3 GiB released (profiles.json 35.0 GiB, peak 44.1 GiB); load 50 s | native | 2026-11-30 probe |
| yaob-n10k-c4b (Yaob N10K-C4B) | Yaob | — | 1 | none claimed (the adapter does not forward tools; JSON fallback only after a passing probe) | — | — | — | — | — | **not probed**: see below | — |
| yaob-n119m-c4b (Yaob N119M-C4B) | Yaob | — | 1 | none claimed (as above) | — | — | — | — | — | **not probed**: see below | — |

## What the probes found

- All four probed models pass every check natively: tool calls, two parallel tool calls in one reply, JSON-schema output, multi-turn retention, the JSON-action fallback and two concurrent requests.
  - qwen3.8-27b-agent was not in `models.verified.json`. Before this run the registry therefore claimed no tool use for it; once the probe file is imported it is a native-tools model.
- `models.json` marks qwen3.6-35b-a3b as non-reasoning, but it streams `reasoning_content` and honours the thinking-off switch. The registry trusts the probe over the file.
- qwen3.8-27b-agent has one slot. Concurrent requests to it wait for each other, which is why Work gives it a per-model cap of 1 (scheduler `model_limit`). The other models have two slots.

## Memory figures

The memory column has three kinds of figure:
- **Drop on load:** how far MemAvailable fell between "before load" and "loaded".
- **Released:** how far it rose after the unload.
- **File figures:** the operator's measurements from profiles.json and models.verified.json.

MemAvailable is shared with everything else on the Spark, so the drop and release figures carry noise.

The lowest MemAvailable seen during any probe was 25.1 GiB, during qwen3.6-35b-a3b and qwen3.8-27b-agent. This is well above the watchdog floor of 12 GiB.

profiles.json gives a load peak of 84.35 GiB for qwen3.6-35b-a3b. That is 2.8 times its resident size, and the measured peak drop was about 28 GiB, so the figure is a measurement artifact of the catalogue builder. The probe script ignores a peak above twice the resident size and reports that it did so. It still keeps its 0.25 s MemAvailable watchdog running during the load.

## Why the Yaob models were not probed

- Their runtime units (`yaob-next.service`, `yaob-mpn14b.service`) are stopped. They are not blocked in Spark Control, but starting them would be a production service start, which this workstream may not do. Semechka's Yaob adapter starts the unit on first use, so probing through the adapter would have started it.
- Their API key exists only vault-encrypted in the Salted instance's database.
- The Yaob adapter does not forward `tools` or `response_format`. The most a probe could ever establish is the validated JSON fallback, and the registry already reports exactly that limitation.

## Re-running

On the Spark, one model at a time:

```
~/.local/bin/spark-run --status                     # must say "Spark Control: running" and show nothing Fully Stopped
python3 work2_probe.py --states                     # read-only: what is loaded right now
spark-run --name work2-probe-<model> --mem-gib <GiB> --max-mem-gib 1 --stop-timeout 20 --detach -- \
  bash -c 'python3 work2_probe.py --model <model> --allow-load --json --out r-<model>.json > r-<model>.log 2>&1; echo $? > r-<model>.rc'
```

Copy `work2_probe.py` and `backend/semechka/work/proto.py` into one directory first. The router key is read from `~/spark-llm/work.key` inside the script and is never printed.

A model that is already loaded is probed as it is and never unloaded. An unloaded model is loaded only when all of these hold:
- `--allow-load` is given;
- MemAvailable >= model memory + 16 GiB, and >= its plausible load peak + 12 GiB;
- the router holds fewer models than its limit.
