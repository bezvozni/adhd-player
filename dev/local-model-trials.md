# Local model trials

The listener requested sequential trials of local alternatives to parts of Jev's work. These are bounded engineering probes on the RTX 4050 Laptop GPU, separate from live selection. They do not measure whether the listener prefers the resulting music.

## CLAP: sound features

Run `python -B dev/clap_trial.py --limit 12`; use `--offline` after the first download. The script reads prepared files and existing version-3 opening signatures through a read-only database connection. It decodes the same first eight seconds for the comparison. Pinned public model: [laion/clap-htsat-unfused](https://huggingface.co/laion/clap-htsat-unfused), revision `8fa0f1c6d0433df6e97c127f64b2a1d6c0dcda8a`.

The offline run on November 30, 2026 processed 12 files. Warm median preprocessing plus GPU extraction: 36.0 ms per fragment; first extraction 393 ms; cached model load 1.04 seconds. PyTorch peak allocated/reserved CUDA memory: 628.7/682 MiB. Repeated input cosine: 1.0. The 12-by-12 CLAP and old-feature comparisons took 1.44 ms together. The nearest neighbor changed from sample 2 to sample 1; the first three changed from [2, 7, 1] to [1, 7, 9]. These anonymous sample indices demonstrate a different ranking, not a better ranking.

Private identities, vectors and observations remain under ignored `cache/clap-trial/`. The first preliminary trial used ten-second CLAP windows; the final offline trial uses eight seconds to match the old signatures. Neither probe changes the database or selector. Before live use, compare listening outcomes, cover more candidates and bind every reaction to its actually heard window. A whole eight-second embedding cannot explain interest in a 200 ms sound by itself. Short padded fragments need separate quality checks.

## GLiClass: text categories

Install the optional package into the project cache, preserving existing runtime dependencies:

```powershell
python -m pip install --no-deps --target cache/gliclass-trial/packages gliclass==0.1.10
python -B dev/gliclass_trial.py
```

Pinned public model: [knowledgator/gliclass-small-v1.0](https://huggingface.co/knowledgator/gliclass-small-v1.0), revision `21edefaf7951f68c68c505f9139ba536d3b448f7`. Existing PyTorch 2.5.1+cu121 and Transformers 4.46.3 were used. The trial classified four explicit synthetic descriptions correctly, repeated with identical outputs. Warm repeated median: 8.19 ms; first call: 629 ms. Peak allocated/reserved CUDA memory: 566.0/580 MiB. Results remain under ignored `cache/gliclass-trial/`.

This is a simple execution/sanity check, not a music benchmark, a calibrated probability, or a drop-in implementation of Jev's mood/energy schema. It does not listen to audio. Ambiguous titles, unsupported categories and unknown evidence require a separate held-out evaluation before adoption.

## Qwen: structured decisions

`python -B dev/qwen_trial.py` downloads a pinned [Qwen3-4B Q4_K_M GGUF](https://huggingface.co/Qwen/Qwen3-4B-GGUF) and verifies its SHA256. It launches only an owned headless loopback server using the existing shared llama-server binary. CUDA backend discovery must succeed; context is limited to 1024 tokens and CPU threads to two. The server is stopped in a `finally` block. Three synthetic requests check constrained JSON decisions, including unknown evidence. Detailed observations remain under ignored `cache/qwen-trial/`.

The final cached/offline run on November 30 forced CUDA0 and one server slot. All 37 layers were offloaded to the GPU. Model/KV/compute CUDA buffers were 2375.91/144.00/76.01 MiB according to the native log. Whole-GPU memory samples rose from 681 to 3370 MiB; these samples include desktop allocations and are not a model-only transient peak. Server load took 2.09 seconds; the three answers took 434, 277 and 281 ms and matched the three expected JSON objects. The last two requests reused 52/51 prompt tokens. This small, partly cached synthetic workload does not establish production decision latency.

An earlier uncached run took 24.16 seconds to load and 30.29 seconds for the first response, followed by 304/271 ms. Startup and warm inference must be budgeted separately. A stalled Xet weight transfer was resumed through the HTTP downloader; partial weights were retained. Backend discovery initially found no device until the bundled CUDA DLL was selected explicitly. The script now sets that backend and refuses to silently treat a CPU-only run as a GPU trial. A CLI inventory probe auto-started empty Ollama services; only those verified owned processes were stopped. The final trial leaves no model server running.

Each trial exits before the next model runs, releasing its GPU allocations. Public weights are downloaded; personal audio and history are never uploaded by these scripts. No runtime dependency, persistent model server, browser action or live selector change is introduced by adding the probes. The shared legacy catalog was checked and contains no matching music implementation.

## Jeff: actual open typed-decision model

On November 30, 2026, firelex/jeff was run locally on Windows and the RTX 4050, rather than treating the earlier Qwen JSON probe as a Jeff trial. Source revision: `59898ae9e12621bd8e0199b86c951d366f5026b7`. SDK/runtime 1.4.1 were built from that source in an isolated Python 3.13.13 environment, with PyTorch 2.14.0+cu130, torchvision 0.29.0+cu130 and Transformers 5.17.0. The player retains its previous Python 3.11/Torch 2.5.1/Transformers 4.46.3 environment.

Pinned weights:

- `mstrasser/jeff-base`: `da320e510c6eaa15a36a2eeaa2aad9d2370321fe` (v1.4); actual base model SHA256 verified as `22fd9a1ee317894fe8a987e362a313f36e4246129602a19ce54f617fa90e2f9b`.
- `mstrasser/jeff-adapter-satisfies`: `185204d6ecccb737945b4c9d8216ed9450678108` (v1.4).

`dev/jeff_trial.py` invokes the actual Jeff SDK/function on the standard PyTorch CUDA backend (`backend="torch"`, model parameters verified on `cuda:0`). Inference runs with Hugging Face offline. No private listening database or provider API is used. The five explicit synthetic cases cover quiet music matching/mismatching the current requirement, unknown musical evidence, and a separate longer-term techno criterion. All five matched their expected labels and repeated identically. In particular, the same techno description passed the taste criterion but failed the quiet-session criterion. This verifies the plumbing for separate questions, not inference of a person's real taste or mood.

Observed warm median: 393 ms per decision. First decision: 2.13 seconds. Peak PyTorch allocated/reserved VRAM: 1744.8/1810 MiB. Initial client construction took 125.24 seconds after imports in the trial function; do not represent that number as total process startup time. A read-only py-spy stack sample found the delayed first run importing SymPy through Torch/Transformers, not waiting on a remote model. No temporary source logging or changes to the third-party engine were used. The optimized `causal_conv1d` and `flash-linear-attention` kernels were absent; Transformers reported its reference PyTorch implementations. The Triton fast backend has not been installed or benchmarked on Windows.

The satisfies adapter is trained/calibrated for requirement checking. Its confidence on this synthetic music example is not a validated probability of user enjoyment, nor the Contact scale. A next listening experiment must use genuine musical evidence and independently test fit versus current mood without rewriting stable taste. No live-selector change was made. The standalone trial exited, releasing its model; whole-GPU used/free afterwards was 918/5003 MiB and includes unrelated desktop allocations.

### Repeating this checkout's trial

Run `cache/jeff-trial/venv/Scripts/python.exe -X utf8 -B dev/jeff_trial.py`. The ignored `source.json`, `weights.json`, `freeze.txt` and `result.json` under `cache/jeff-trial/` identify the exact local setup and results. A fresh checkout must first prepare these inputs:

1. Obtain the pinned firelex/jeff source above and put its absolute directory and revision in `source.json` (`path`, `revision`).
2. Use uv to install Python 3.13 into the project cache with `--no-bin --no-registry`; create a venv there. Install the source's `packages/python` and `runtime/python` into that venv, using the official PyTorch cu130 index. This probe used uv pip directly on those two packages, not the repository's uv workspace/dev installation.
3. Download the two pinned model snapshots into the project cache. Only runtime JSON, safetensors, tokenizer template, manifest and licence files are needed, not calibration/test datasets. Put each snapshot's absolute path, repository and revision under the `base` and `satisfies` keys in `weights.json`. Use `local_dir` for ordinary files if Windows symlink privileges are unavailable; do not change system privileges.
4. Keep `HF_HOME`, uv caches and model/compiler caches under the music checkout. Use the isolated interpreter above. The probe refuses CPU-only execution and writes results only in its ignored cache.

Public sources: [firelex/jeff](https://github.com/firelex/jeff), [runtime requirements](https://github.com/firelex/jeff/blob/59898ae9e12621bd8e0199b86c951d366f5026b7/runtime/python/pyproject.toml), [base weights](https://huggingface.co/mstrasser/jeff-base), [satisfies adapter](https://huggingface.co/mstrasser/jeff-adapter-satisfies). These are independent of TypeSafe's hosted Jev.

## Real-catalogue shadow comparison

On November 30, 2026 the probe was extended to a frozen selection snapshot, before changing live bets. `dev/prepare_jeff_candidates.py` opens the live database read-only and backs it up into memory; normal qualification, saved-file fallback, trust and deterministic retention scoring run only on that private copy. This is a bet comparison over eligible prepared/saved files, not a replay of live queue admission, the current-track skip counterfactual or the exploration-order policy.

The snapshot yielded 123 ready candidates. The bounded sample contains the first three bets and additional platform/tag strata, 12 candidates in total. Four tagged explicit-like examples act as a provisional reference, not a complete personal profile. Titles, artists and cached Jev class predictions are excluded from model inputs. The existing public genre/tag and measured-segment extractor is reused. Three independent requirements test quiet focus, energetic work and overlap with the liked examples. The two mood requirements are counterfactual scenarios, not claims about the user's actual mood. Five synthetic controls are retained, giving 41 questions repeated twice. Inputs, personal reference selection, identities and raw answers remain in ignored cache only.

Only 6 of 12 sampled candidates had genre/tags. First-pass results:

| Requirement | Labels | SDK abstentions | Accepted positive | Warm median |
|---|---|---:|---:|---:|
| Quiet focus | 6 unclear, 6 fail | 2/12 | 0 | 149 ms |
| Energetic work | 6 unclear, 5 fail, 1 pass | 6/12 | 0 | 144 ms |
| Taste overlap | 6 unclear, 6 pass | 12/12 | 0 | 337 ms |

“Accepted” here means only that the SDK's existing abstention policy allowed a positive answer; it does not establish music-domain calibration. A confident `unclear` is uncertainty about the candidate, not a preference or dislike. The 36 real-case distributions repeated identically. All five controls matched their expected labels in both rounds. Client construction took 18.71 seconds after initial imports. Peak allocated/reserved PyTorch VRAM was 1886.2/2056 MiB.

`dev/summarize_jeff_candidates.py` checks the input digest against both the private manifest and result. It audits a promotion-only boundary: abstained or unclear outputs cannot promote a track. With zero accepted positives all three audited orders preserve the captured baseline. This audit does not implement the live scoring policy and does not interpret negative outputs as universal permission to reject a track. There are no actual current-mood or musical-enjoyment reference labels for these real tracks, so neither accuracy nor improved user retention can be claimed.

Repeat with the ordinary player interpreter, then the isolated interpreter, then the ordinary interpreter:

```powershell
python -X utf8 -B dev/prepare_jeff_candidates.py
cache/jeff-trial/venv/Scripts/python.exe -X utf8 -B dev/jeff_trial.py --input cache/jeff-trial/candidate-input.json --output cache/jeff-trial/candidate-result.json
python -X utf8 -B dev/summarize_jeff_candidates.py
```

The input, manifest and result must be from the same run. Preparing again intentionally replaces the private snapshot; the summary rejects an old result with a different digest. `candidate-summary.json` contains aggregate observations and anonymous sample indices. The prior synthetic `result.json` is preserved. This probe does not modify playback, personal feedback or the live queue. The observed lack of supported positives is a reason to improve evidence (including actual sound representations), not to lower thresholds until the model approves something or to count more model calls as better music.

## Local-first opening cache

On November 30, 2026 the listener chose local storage until an actual capacity limit is reached. The observed free space was 218.45 GiB (about 235 GB). The listener's approximate 250 GB estimate is not a reserved quota or a request to fill the disk. No network disk was configured.

Run `python -B dev/clap_prefix_trial.py --limit 128 --prepare-only` to prepare the existing version-3 inexpensive acoustic signatures independently of Torch. The actual run processed all 125 ready distinct local files in 116.68 seconds, with no missing or invalid files in that snapshot. Seven windows (120, 250, 500 ms; 1, 2, 4 and 8 seconds) produced 875 prefix descriptions: shape (125, 7, 3, 4), 42,000 raw bytes and 35,392 compressed bytes. Private identity manifests bind each row to full-file and decoded-opening SHA256 values. The result binds the signature source and output hashes. These are existing timbre/dynamics/pulse measurements, not new CLAP embeddings or a validated music preference model.

The NPZ was independently decoded with Node zlib and checked for the expected shape, unique file hashes, finite float32 values and matching artifact/source hashes. A synthetic waveform check changed all samples after each of the first six window boundaries; the corresponding earlier signature stayed byte-identical. The decoder itself is offline, not proven causal streaming: resampling may use neighboring input samples.

The optional GPU path in the same script compares CLAP's repeatpad and zero padding over the same seven windows. Inspection of installed Transformers 4.46.3 confirms that short waveforms are padded to the ten-second model window. This inference path is a draft: the attempted run did not reach model loading. Two stack samples of the owned process placed the delay inside PyTorch's Windows LoadLibraryExW call (torch/__init__.py:238), before model inference. The owned probe was stopped. No padding-sensitivity results, neighbor improvements or listener acceptance are claimed.

Artifacts remain in ignored `cache/clap-prefix-trial/`. Live database access was read-only; no selector, queue, playback process or hotkey change was made. The live Kanban could not be read: child-process network access, including loopback, returned WinError 10013; the independent GitHub connector returned 404 for the private M30 issue. This does not establish a GitHub outage. Local source/results are not a remote task update. The shared refusal-report implementation path and PROJECTS.json were absent; no alternate journal or task mirror was created.
