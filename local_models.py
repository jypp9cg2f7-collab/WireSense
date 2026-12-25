"""Run a local GGUF model through the WireSense llama.cpp runtime."""

from itertools import islice
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time

from linux_models import _aggregate

BACKENDS = ("Auto", "CPU", "Vulkan")
OUTPUT_LIMIT = 1024 * 1024
TIMEOUT_SECONDS = 240


class InferenceCancelled(Exception):
    """The app closed while local inference was running."""

REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "needs_review": {"type": "boolean"},
        "explanation": {"type": "string"},
    },
    "required": ["needs_review", "explanation"],
    "additionalProperties": False,
}


def _runtime_root():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "runtime"
    return Path(__file__).resolve().parent / "runtime"


def _runner(backend):
    directory = _runtime_root() / backend.lower()
    name = "llama-cli.exe" if sys.platform == "win32" else "llama-cli"
    runner = directory / name
    if runner.is_file() and os.access(runner, os.X_OK):
        return runner
    return None


def available_backends():
    """Report installed engines. GPU support is checked by inference itself."""
    return tuple(backend for backend in BACKENDS[1:] if _runner(backend))


def validate_model(path):
    if not path:
        raise ValueError("Choose a local GGUF model in Models before analyzing.")
    candidate = Path(path).expanduser()
    if candidate.suffix.lower() != ".gguf":
        raise ValueError("Choose a model file with a .gguf extension.")
    try:
        candidate = candidate.resolve(strict=True)
        if not candidate.is_file():
            raise ValueError("Choose a regular GGUF model file.")
        with candidate.open("rb") as handle:
            if handle.read(4) != b"GGUF":
                raise ValueError("The selected file is not a GGUF model.")
    except OSError as exc:
        raise ValueError("The selected GGUF model could not be read.") from exc
    return candidate


def _read_output(command, runner, timeout=TIMEOUT_SECONDS, cancel=None):
    if cancel is not None and cancel.is_set():
        raise InferenceCancelled("Local analysis canceled.")
    env = {
        key: value for key, value in os.environ.items()
        if not key.startswith(("LLAMA_ARG_", "GGML_", "HF_"))
    }
    if sys.platform.startswith("linux"):
        # Use the engine's libraries before any loader path inherited from the app.
        key = "LD_LIBRARY_PATH_ORIG" if getattr(sys, "frozen", False) else "LD_LIBRARY_PATH"
        original = env.get(key)
        env["LD_LIBRARY_PATH"] = os.pathsep.join(filter(None, (str(runner.parent), original)))
    window_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        with subprocess.Popen(command, cwd=runner.parent, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              creationflags=window_flags) as process:
            output = []
            def read():
                data = process.stdout.read(OUTPUT_LIMIT + 1)
                output.append(data)
                if len(data) > OUTPUT_LIMIT:
                    process.kill()

            reader = threading.Thread(target=read, daemon=True)
            reader.start()
            deadline = time.monotonic() + timeout
            try:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise InferenceCancelled("Local analysis canceled.")
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise RuntimeError(f"The local engine did not finish within {timeout} seconds.")
                    try:
                        code = process.wait(timeout=min(0.2, remaining))
                        break
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                reader.join()
            if output and len(output[0]) > OUTPUT_LIMIT:
                raise RuntimeError("The local model exceeded its output limit.")
            if code or not output:
                raise RuntimeError(f"The local engine exited with code {code}.")
            return output[0].decode("utf-8", errors="replace")
    except OSError as exc:
        raise RuntimeError("The local engine could not start.") from exc


def _complete(runner, backend, model, prompt, cancel=None):
    if backend == "Vulkan":
        devices = _read_output([str(runner), "--list-devices"], runner, timeout=12, cancel=cancel)
        match = re.search(r"^[ \t]*(Vulkan\w*):", devices, re.MULTILINE | re.IGNORECASE)
        if not match:
            raise RuntimeError("No compatible Vulkan device was reported. Choose Auto or CPU in Models.")
        backend_args = ["--device", match.group(1)]
    else:
        # A fresh runner per analysis makes weight repacking expensive on some CPUs.
        backend_args = ["--no-repack"]
    with tempfile.TemporaryDirectory(prefix="wiresense-model-") as cache:
        prompt_path = Path(cache) / "request.txt"
        prompt_path.write_text(prompt, encoding="utf-8")
        command = [
            str(runner), "-m", str(model), "-f", str(prompt_path), "--single-turn",
            "--no-display-prompt", "--no-warmup", "-c", "4096", "-n", "256",
            "-t", str(min(4, os.cpu_count() or 1)),
            "--temp", "0", "-ngl", "99" if backend == "Vulkan" else "0",
            *backend_args,
            "--json-schema", json.dumps(REVIEW_SCHEMA, separators=(",", ":")),
        ]
        if sys.platform == "win32":
            command.append("--simple-io")
        output = _read_output(command, runner, cancel=cancel)

    decoder = json.JSONDecoder()
    for index, char in enumerate(output):
        if char == "{":
            try:
                parsed, _ = decoder.raw_decode(output, index)
            except (ValueError, RecursionError):
                continue
            if (isinstance(parsed, dict) and type(parsed.get("needs_review")) is bool
                    and isinstance(parsed.get("explanation"), str) and parsed["explanation"].strip()):
                return parsed
    raise RuntimeError("The local model returned no valid review. Try another instruct model.")


def infer(summary, model_path, backend="Auto", *, cancel=None):
    """Analyze only aggregate statistics using the selected local model."""
    if backend not in BACKENDS:
        raise ValueError("Choose Auto, CPU, or Vulkan in Models.")
    if not isinstance(summary, dict):
        raise ValueError("Capture summary must be a dictionary.")
    data = _aggregate(summary)
    if "packet_count" not in data:
        raise ValueError("Capture summary must include a valid packet count.")
    model = validate_model(model_path)
    metrics = dict(data)
    if "protocol_counts" in metrics:
        metrics["protocol_counts"] = dict(islice(metrics["protocol_counts"].items(), 24))
    prompt = (
        "Review the supplied aggregate network measurements. Use only these measurements. "
        "Do not invent hosts, events, or attacks. Set needs_review to true if evidence is unusual "
        "or insufficient. Explain the result in one short sentence citing the measurements. "
        "Respond in JSON with needs_review (boolean) and explanation (string).\n"
        + json.dumps(metrics, allow_nan=False)
    )
    engines = ("Vulkan", "CPU") if backend == "Auto" else (backend,)
    last_error = None
    for engine in engines:
        runner = _runner(engine)
        if not runner:
            continue
        try:
            parsed = _complete(runner, engine, model, prompt, cancel=cancel)
        except RuntimeError as exc:
            last_error = exc
            continue
        review = parsed["needs_review"]
        return {
            "is_threat": False,
            "attack_type": "Needs Review" if review else "Normal",
            "severity": "Unknown" if review else "Informational",
            "confidence": 0.0,
            "explanation": parsed["explanation"].strip()[:600],
            "needs_review": review,
            "traffic_anomaly": review,
            "suspicious_indicators": [],
            "traffic_metrics": data,
            "inference_backend": engine,
        }
    if last_error:
        raise last_error
    raise RuntimeError(f"The {backend} local inference engine was not found in the WireSense runtime folder.")
