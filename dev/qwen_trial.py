"""Bounded local JSON decision trial; owns and always stops its headless server.

Run: python -B dev/qwen_trial.py. Downloads a pinned 2.50 GB public GGUF.
Uses existing llama-server from the shared Ollama distribution. No accounts,
real reactions, paid requests or live player changes are involved.
"""

import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
MODEL = "Qwen/Qwen3-4B-GGUF"
REVISION = "bc640142c66e1fdd12af0bd68f40445458f3869b"
FILENAME = "Qwen3-4B-Q4_K_M.gguf"
SHA256 = "7485fe6f11af29433bc51cab58009521f205840f5b4ae3a32fa7f92e8534fdf5"


def run():
    cache = ROOT / "cache/qwen-trial"
    cache.mkdir(parents=True, exist_ok=True)
    os.environ["HF_HOME"] = str(ROOT / "cache/huggingface")
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    from huggingface_hub import hf_hub_download
    print("Resolving pinned Qwen GGUF; downloads only if missing", flush=True)
    model = Path(hf_hub_download(MODEL, FILENAME, revision=REVISION, token=False))
    digest = hashlib.sha256()
    with model.open("rb") as source:
        for block in iter(lambda: source.read(2**20), b""):
            digest.update(block)
    assert digest.hexdigest() == SHA256
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    binary = ROOT.parent.parent / "tools/ollama/lib/ollama/llama-server.exe"
    environment = os.environ.copy()
    cuda = binary.parent / "cuda_v13"
    environment["GGML_BACKEND_PATH"] = str(cuda / "ggml-cuda.dll")
    environment["PATH"] = str(cuda) + os.pathsep + environment["PATH"]
    devices = subprocess.check_output([str(binary), "--list-devices"], env=environment,
                                      stderr=subprocess.STDOUT, text=True, timeout=20)
    if "CUDA0:" not in devices:
        raise RuntimeError("CUDA backend unavailable; refusing an unnoticed CPU-only trial")
    def used_memory():
        return int(subprocess.check_output([
            "nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits",
        ], text=True, timeout=10).strip().splitlines()[0])
    before_memory = used_memory()
    memory_samples = []
    start = time.perf_counter()
    with (cache / "server.log").open("wb") as log:
        server = subprocess.Popen([
            str(binary), "-m", str(model), "--host", "127.0.0.1", "--port", str(port),
            "-ngl", "99", "-c", "1024", "-t", "2", "--no-webui", "--reasoning", "off",
            "--device", "CUDA0", "--parallel", "1", "-lv", "4",
        ], stdout=log, stderr=subprocess.STDOUT,
            env=environment,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            endpoint = f"http://127.0.0.1:{port}"
            for _ in range(180):
                if server.poll() is not None:
                    raise RuntimeError("Owned server exited; inspect local server.log")
                try:
                    with urllib.request.urlopen(endpoint + "/health", timeout=1) as response:
                        if response.status == 200:
                            break
                except OSError:
                    pass
                time.sleep(.5)
            else:
                raise RuntimeError("Owned server failed to become ready")
            load_seconds = time.perf_counter() - start
            memory_samples.append(used_memory())
            cases = [
                ("Find soft slow ambient music with no vocals.", "calm", "low"),
                ("Find aggressive driving high-energy techno.", "intense", "high"),
                ("Only a track title and artist are known; no genre or sound evidence.", "unknown", "unknown"),
            ]
            observations = []
            for text, mood, energy in cases:
                body = dict(messages=[
                    dict(role="system", content="Classify the requested music. Return only JSON with mood and energy. Mood: calm, bright, intense, dark, sad, unknown. Energy: low, medium, high, unknown. Use unknown without evidence."),
                    dict(role="user", content=text)],
                    temperature=0, max_tokens=80,
                    response_format={"type": "json_object"})
                request = urllib.request.Request(endpoint + "/v1/chat/completions",
                                                 data=json.dumps(body).encode(),
                                                 headers={"Content-Type": "application/json"})
                start = time.perf_counter()
                with urllib.request.urlopen(request, timeout=60) as response:
                    result = json.load(response)
                answer = json.loads(result["choices"][0]["message"]["content"])
                observations.append(dict(expected=dict(mood=mood, energy=energy), answer=answer,
                                         seconds=time.perf_counter() - start,
                                         usage=result.get("usage")))
                memory_samples.append(used_memory())
                print(json.dumps(observations[-1]), flush=True)
            report = dict(model=MODEL, revision=REVISION, quantization="Q4_K_M", sha256=SHA256,
                          devices=devices.strip(),
                          gpu_used_MiB_before=before_memory, gpu_used_MiB_samples=memory_samples,
                          memory_boundary="Whole-GPU samples, not model-only allocations or a transient peak.",
                          server_load_seconds=load_seconds, context=1024,
                          observations=observations,
                          sanity_correct=sum(o["expected"] == o["answer"] for o in observations),
                          boundary="Three explicit synthetic cases; no live selection or musical acceptance.")
            (cache / "result.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        finally:
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(10)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(10)
            print("Owned LLM server stopped", flush=True)


if __name__ == "__main__":
    run()
