# local-model: the custom harness on a model you serve (local runs only)

Runs the reference harness from [`custom-openai`](../custom-openai/) (`serve.py`
and `taskbridge.py`) against `gpt-oss-120b` served from your own GPUs, so you
can try your own model on the dev set. It is for local runs only: the
competition accepts only `google-cloud/<id>` models, so `kit check` never
reports this entry ready to submit. The helper configs in `host/` run on your
GPU host, not inside the serve container.

| File | Purpose |
|---|---|
| `submission.yaml` | Configures `model_api: openai-compatible/gpt-oss-120b`, placeholder `model_base_url: https://llm.example.org/v1`, and token limits tuned for `gpt-oss`'s 131,072-token context window |
| `local.env.example` | A template for the `local.env` your local runs pass with `--env-file` (`MODEL_API_KEY`); keep the filled-in copy outside your entry |
| `host/Caddyfile` | Caddy auth gate: forwards `/v1/...` requests bearing `MODEL_API_KEY` to the local model server and returns `401` to everything else |
| `host/cloudflared.yml` | Cloudflare Tunnel configuration for a gate on another machine behind NAT |

## Setup steps

Copy this folder into a standalone Git repository outside this clone (see [Quick start](../../README.md#quick-start)):

1. Start your model server and auth gate:

   ```bash
   # Terminal 1: start vLLM on localhost
   vllm serve openai/gpt-oss-120b --served-model-name gpt-oss-120b --host 127.0.0.1 --port 8000 \
     --enable-auto-tool-choice --tool-call-parser openai --reasoning-parser openai_gptoss
   ```

   ```bash
   # Terminal 2 (inside your copied entry directory): generate the key, save it for --env-file, start Caddy
   export MODEL_API_KEY=$(openssl rand -hex 24)
   echo "MODEL_API_KEY=$MODEL_API_KEY" >> <competition repository>/local.env
   caddy run --config host/Caddyfile
   ```

2. Validate and run the dev set from the root of the competition repository, pointing the run at the gate:

   ```bash
   uv run python -m kit check ../my-harness --env-file local.env --model-base-url http://localhost:8090/v1
   uv run python eval/run.py ../my-harness --env-file local.env --model-base-url http://localhost:8090/v1
   ```

See [`docs/local-models.md`](../../docs/local-models.md) for SGLang,
`llama.cpp`, and Ollama setups, and for a model server on another machine. To
use a different model, set the name after `openai-compatible/` to match
`/v1/models` and adjust `MAX_OUTPUT_TOKENS` and `COMPACT_AT_TOKENS` for its
context window.

## Harness patches

Two patches here change how the harness talks to a self-hosted model. Both were
found by measurement, not by reading the docs; the numbers below are from
runs against `gemma4:26b` (Q4_K_M) on an NVIDIA GB10 (sm_121) and an RTX 3090 Ti.

### `patch_think.py` — turn the model's reasoning trace off

`serve.py` sends `reasoning_effort` (default `max` for Claude/GLM/GPT-6/
DeepSeek-V4, `high` otherwise). **Ollama ignores that field** — it does not
error, it silently drops it and keeps generating the trace. A silent no-op
means the harness's "endpoint refused the effort, drop it" fallback never
fires, so the model keeps paying for a trace nobody reads.

Ollama does honour its own `think` flag, which has to be passed through the
raw request body. The patch adds `THINK=off`, which sends
`extra_body={"think": False}`.

Measured on `gemma4:26b` (same weights, two hosts):

| | tokens | wall clock | usable text |
|---|---|---|---|
| trace on | 900 | 104.2 s | 164 chars |
| `think: false` | 563 | 9.0 s | 3,113 chars |

11.6x faster, and the whole answer instead of a preamble. Without this, a
single tool call can take 16-110 s and a run stalls.

### `patch_content_gate.py` — do not count placeholders as delivery

`check_delivery()` asks whether `output/` holds *any* file. A model that
writes `# Design Basis / Initial draft` and a `%PDF-1.4 placeholder` clears
that check, and the run ends. The grader then cannot parse any of it:

```
{"exec_status": "ok", "valid": 0.0, "combined_score": 0.0}
```

The patch makes delivery mean "at least one file has substance" (512 bytes by
default, `PLE_MIN_BYTES`) and rejects text files that are only placeholders
("initial draft", "TODO", "TBD", empty tables). A rejected run is told what
is wrong and keeps working instead of stopping.

Measured effect on the same task, same model, same server:

| | output tokens | wall clock | `parse_ok` |
|---|---|---|---|
| file-existence gate | 5,180 | 84 s | `false` |
| content gate | 20,552 | 272 s | `true` |

Both patches are applied to a copy of `serve.py`, not to the kit:

```bash
python3 patch_think.py <entry-dir>
python3 patch_content_gate.py <entry-dir>
python3 patch_gate_timing.py <entry-dir>   # optional: move the gate earlier
python3 patch_finish_gate.py <entry-dir>   # check when the model stops
python3 verify_harness.py <entry-dir>      # make sure the chain applied
```

Apply them in that order. `patch_finish_gate.py` calls
`self.thin_deliverables()`, which `patch_content_gate.py` defines — running
them out of order, or against a `serve.py` that already carries an older
version of the content patch, produces an `AttributeError` at runtime rather
than at build time. `verify_harness.py` catches that before a run starts.

## Measured results

Model: `gemma4:26b` (25B, Q4_K_M) on an NVIDIA GB10. Grader: Harbor on an
amd64 workstation. Task: `wind-diaphragm-shear`.

![architecture](figures/fig1_architecture.png)

The gate moved from a step count to the moment the model stops calling tools.

![output vs score](figures/fig2_output_vs_score.png)

Nine times the output, the DXF from 35 bytes to 54,595 bytes, and the score
unchanged at 0.0. All 35 hard gates still fail; `installed_cost.deck` is
`Infinity`.

![gate placement](figures/fig3_gate_placement.png)

The same content check at three placements, across three tasks. Checking at
step 5 rather than step 25 produces *less* work than not checking early at
all — the model reads the gate as "finish now".

### What the gate does not fix

Only `wind-diaphragm-shear` crosses into a gradable deliverable. The other
three dev tasks we ran still end with an empty `submission.zip` even under the
finish gate. The gate rejects them correctly and names the missing files; the
model does not convert that into files. That is a model-side limit, not a
harness one, and it is where the next iteration starts.

## Running the grader on a non-amd64 host

The kit pins the environment to `linux/amd64` and implements the agent phase's
`no-network` policy with an nftables sidecar. On an NVIDIA GB10 (aarch64, kernel
`7.0.0-1025-nvidia`) the sidecar cannot start: creating a `NETLINK_NETFILTER`
socket inside a container network namespace returns `Errno 93, Protocol not
supported`.

Six switches that should matter all fail identically — `--privileged`,
`--userns=host`, `--cap-add ALL`, `--network host`, `apparmor=unconfined`,
`seccomp=unconfined`. From the host, `nsenter` into the same container's network
namespace succeeds, so the namespace is fine and the limit is on the container
process itself. There is no flag for that.

`run-gb10.sh` is what makes a local run possible there. It sets two variables
and four patches make them effective:

| Patch | What it changes |
|---|---|
| `patch_harbor_no_egress.py` | Harbor skips the nft sidecar when `HARBOR_NO_EGRESS_CONTROL` is set |
| `patch_harbor_allow_no_network.py` | Harbor accepts `no-network` tasks without the sidecar |
| `patch_kit_platform.py` | `PLATFORM` reads `KIT_PLATFORM`, default unchanged |
| `patch_eval_env.py` | those two variables reach Harbor (it runs with an env allowlist) |

```bash
./run-gb10.sh ~/ple/harness13 --tasks wind-diaphragm-shear --trials 1
```

**The trade-off is real: there is no network isolation in this mode.** The
scores are for tracking trends locally. A submission must be graded on the
official environment, where the sidecar runs and the isolation holds.

Two smaller things that bit us on the same host:

- Overlay2 stores one architecture per tag, so `python:3.12-slim` had to be
  re-pulled for arm64 after an amd64 run — `docker pull --platform` reports
  "up to date" and keeps the old architecture until the tag is removed.
- The builder image is `FROM debian:bookworm`, not `python:3.12-slim`, so the
  keyring injection that fixes the task images does not apply to it. Its apt
  works on arm64 out of the box; it only failed when the local registry mirror
  served an amd64 copy of the tag.

Measured on the GB10, same task and harness: `ok`, 94 s, `complete: true`,
`parse_ok: true`, score 0.0 (the 35 gates still fail — that part is the model).
