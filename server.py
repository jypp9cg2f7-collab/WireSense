#!/usr/bin/env python3
"""WireSense Apple Silicon server: MLX inference, feedback collection, and staged LoRA training.

Run from the WireSense project directory:
    source .venv/bin/activate
    python server.py

The server intentionally uses one Uvicorn worker because the MLX model is kept
in process memory. Training runs in a separate background thread/subprocess and
writes a candidate adapter; it never overwrites the adapter currently serving
requests. A candidate is activated after a server restart (or after setting
CYBERAI_ADAPTER_PATH to its directory).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import queue
import random
import secrets
import shutil
import subprocess
import sys
import threading
import time
import tempfile
from contextlib import suppress
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Header, HTTPException, UploadFile
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

try:
    from platformdirs import user_config_dir
except ImportError:  # Keep startup understandable if platformdirs is not installed.
    user_config_dir = None

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent
MODEL_ID = os.getenv(
    "CYBERAI_MODEL", "mlx-community/Llama-3.2-3B-Instruct-4bit"
)
ADAPTER_DIR = Path(os.getenv("CYBERAI_ADAPTER_PATH", str(BASE_DIR / "adapters"))).expanduser()
DATA_DIR = Path(os.getenv("CYBERAI_DATA_DIR", str(BASE_DIR / "data"))).expanduser()
PACKET_DATA_DIR = DATA_DIR / "packet_feedback"
CANDIDATES_DIR = DATA_DIR / "adapters" / "candidates"
FEEDBACK_FILE = PACKET_DATA_DIR / "feedback.jsonl"
TRAIN_STATE_FILE = PACKET_DATA_DIR / "training_state.json"
LATEST_CANDIDATE_FILE = PACKET_DATA_DIR / "latest_candidate.json"

HOST = os.getenv("CYBERAI_HOST", "127.0.0.1")
PORT = int(os.getenv("CYBERAI_PORT", "8000"))
MAX_BATCH_SIZE = int(os.getenv("CYBERAI_MAX_BATCH", "12"))
MAX_GENERATION_TOKENS = int(os.getenv("CYBERAI_MAX_TOKENS", "160"))
MAX_PACKET_CHARS = int(os.getenv("CYBERAI_MAX_PACKET_CHARS", "5000"))
PCAP_MAX_BYTES = int(os.getenv("CYBERAI_PCAP_MAX_BYTES", str(25 * 1024 * 1024)))
PCAP_MAX_PACKETS = int(os.getenv("CYBERAI_PCAP_MAX_PACKETS", "250000"))
JSON_MAX_BYTES = int(os.getenv("CYBERAI_JSON_MAX_BYTES", str(4 * 1024 * 1024)))
AUTO_TRAIN = os.getenv("CYBERAI_AUTO_TRAIN", "1").strip().lower() in {"1", "true", "yes", "on"}
AUTO_SELECT_CANDIDATE = os.getenv("CYBERAI_AUTO_SELECT_CANDIDATE", "0").strip().lower() in {"1", "true", "yes", "on"}
MIN_FEEDBACK_FOR_TRAINING = int(os.getenv("CYBERAI_MIN_FEEDBACK", "40"))
TRAINING_ITERS = int(os.getenv("CYBERAI_TRAINING_ITERS", "80"))
TRAINING_BATCH_SIZE = int(os.getenv("CYBERAI_TRAINING_BATCH", "1"))
ENABLE_SCRAPER = os.getenv("CYBERAI_ENABLE_SCRAPER", "1").strip().lower() in {"1", "true", "yes", "on"}
SCRAPER_INTERVAL_SECONDS = int(os.getenv("CYBERAI_SCRAPER_INTERVAL_MINUTES", "30")) * 60

DATA_DIR.mkdir(parents=True, exist_ok=True)
PACKET_DATA_DIR.mkdir(parents=True, exist_ok=True)
CANDIDATES_DIR.mkdir(parents=True, exist_ok=True)
for _private_dir in (DATA_DIR, PACKET_DATA_DIR, CANDIDATES_DIR):
    with suppress(OSError):
        _private_dir.chmod(0o700)

logging.basicConfig(
    level=os.getenv("CYBERAI_LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s | %(levelname)s | %(threadName)s | %(message)s",
)
logger = logging.getLogger("cyberai")

# ---------------------------------------------------------------------------
# API authentication
# ---------------------------------------------------------------------------
def _write_token(path: Path, token: str) -> None:
    """Create credential files with private permissions from the first write."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        with suppress(OSError):
            os.fchmod(handle.fileno(), 0o600)
        handle.write(token + "\n")


def _token_file() -> Path:
    if user_config_dir is not None:
        target = Path(user_config_dir("WireSense", appauthor=False)) / "server_token.txt"
        legacy = Path(user_config_dir("CyberAI", appauthor=False)) / "server_token.txt"
        if not target.exists() and legacy.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            _write_token(target, legacy.read_text(encoding="utf-8").strip())
        return target
    return DATA_DIR / "server_token.txt"


def get_or_create_api_token() -> tuple[str, bool, Path]:
    path = _token_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with suppress(OSError):
        path.parent.chmod(0o700)
    if path.exists():
        with suppress(OSError):
            path.chmod(0o600)
        token = path.read_text(encoding="utf-8").strip()
        if token:
            return token, False, path
    token = secrets.token_urlsafe(32)
    _write_token(path, token)
    return token, True, path


API_TOKEN, TOKEN_CREATED, TOKEN_PATH = get_or_create_api_token()


def require_api_token(
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None),
) -> None:
    supplied = x_api_key
    if authorization and authorization.lower().startswith("bearer "):
        supplied = authorization[7:].strip()
    if not supplied or not secrets.compare_digest(supplied.encode("utf-8"), API_TOKEN.encode("utf-8")):
        raise HTTPException(status_code=401, detail="Missing or invalid API token")


class ProtectedRequestMiddleware:
    """Authenticate and bound request bodies before the framework parses them."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in {"POST", "PUT", "PATCH", "DELETE"}:
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        try:
            require_api_token(headers.get("authorization"), headers.get("x-api-key"))
        except HTTPException as exc:
            await JSONResponse({"detail": exc.detail}, status_code=exc.status_code)(scope, receive, send)
            return

        # Multipart framing and the filename require space beyond the capture itself.
        limit = PCAP_MAX_BYTES + 1024 * 1024 if scope["path"].rstrip("/").endswith("/analyze/pcap") else JSON_MAX_BYTES
        content_length = headers.get("content-length")
        if content_length is not None:
            try:
                declared_size = int(content_length)
                if declared_size < 0:
                    raise ValueError
            except ValueError:
                await JSONResponse({"detail": "Invalid Content-Length."}, status_code=400)(scope, receive, send)
                return
            if declared_size > limit:
                await JSONResponse({"detail": "Request exceeds the size limit."}, status_code=413)(scope, receive, send)
                return

        # Spooling keeps large authenticated uploads out of memory. The context
        # closes the private temporary file on success, disconnect, or error.
        with tempfile.SpooledTemporaryFile(max_size=1024 * 1024, mode="w+b") as body:
            size = 0
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                if message["type"] != "http.request":
                    continue
                chunk = message.get("body", b"")
                size += len(chunk)
                if size > limit:
                    await JSONResponse({"detail": "Request exceeds the size limit."}, status_code=413)(scope, receive, send)
                    return
                await run_in_threadpool(body.write, chunk)
                if not message.get("more_body", False):
                    break

            await run_in_threadpool(body.seek, 0)
            remaining = size
            finished = False

            async def replay() -> dict:
                nonlocal remaining, finished
                if finished:
                    return await receive()
                chunk = await run_in_threadpool(body.read, min(64 * 1024, remaining))
                remaining -= len(chunk)
                finished = remaining == 0
                return {"type": "http.request", "body": chunk, "more_body": not finished}

            await self.app(scope, replay, send)

# ---------------------------------------------------------------------------
# Request/response models
# ---------------------------------------------------------------------------
class AnalyzeRequest(BaseModel):
    packets: list[dict[str, Any]] = Field(min_length=1, max_length=MAX_BATCH_SIZE)


class Prediction(BaseModel):
    is_threat: bool
    attack_type: str
    severity: str = "Unknown"
    confidence: float = Field(ge=0, le=100)
    explanation: str
    # An anomaly is a reason to investigate, not proof of malicious activity.
    needs_review: bool = False
    traffic_anomaly: bool = False
    suspicious_indicators: list[str] = Field(default_factory=list)
    traffic_metrics: dict[str, Any] = Field(default_factory=dict)


class FeedbackRequest(BaseModel):
    packet: dict[str, Any]
    is_threat: bool
    attack_type: str = Field(min_length=2, max_length=100)
    severity: str = Field(default="Unknown", max_length=24)
    explanation: str = Field(default="Human-confirmed training label.", max_length=600)
    validated: bool = Field(default=False)

# ---------------------------------------------------------------------------
# Runtime state
# ---------------------------------------------------------------------------
MODEL: Any = None
TOKENIZER: Any = None
MODEL_ERROR: str | None = None
LOADED_ADAPTER_PATH: str = "none"
MODEL_LOCK = threading.Lock()
FEEDBACK_QUEUE: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=2000)
TRAINING_EVENT = threading.Event()
WORKERS_STARTED = False
TRAINING_RUNNING = False
TRAINING_LOCK = threading.Lock()
LAST_TRAINING_MESSAGE = "Not started"

SYSTEM_PROMPT = (
    "You are WireSense, a defensive network-traffic metadata classifier. "
    "Evaluate numerical traffic measurements, including packet rate, byte rate, "
    "connection rate, packet sizes, and TCP flag counts. Do not assume traffic "
    "is normal merely because it uses a common port. Do not invent payload "
    "contents, hosts, or events. A traffic anomaly is not proof of an attack. "
    "Treat the supplied deterministic traffic-analysis findings as evidence "
    "that deserves review, and explain which measurements support your result. "
    "Return ONLY one valid JSON object with these exact keys: "
    '"is_threat" (boolean), "attack_type" (short string), '
    '"confidence" (number from 0 to 100), "severity" (one of Unknown, Informational, Low, Medium, High, Critical), and "explanation" '
    "(one plain-English sentence). Severity is a cautious analyst triage label; use Unknown when evidence is insufficient. Use attack_type \"Normal\" for ordinary "
    "traffic and \"Needs Review\" when evidence is insufficient."
)

# ---------------------------------------------------------------------------
# Packet metadata helpers
# ---------------------------------------------------------------------------
SENSITIVE_FIELDS = {
    "payload", "raw_payload", "packet_bytes", "raw_packet", "http_body",
    "application_data", "authorization", "cookie", "password", "secret",
}


def _redact_packet(value: Any, depth: int = 0) -> Any:
    """Bound and redact raw content before putting it into prompts or logs."""
    if depth > 6:
        return "[depth-limited]"
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in islice(value.items(), 80):
            key_text = str(key)
            if key_text.lower() in SENSITIVE_FIELDS:
                cleaned[key_text] = "[redacted]"
            else:
                cleaned[key_text] = _redact_packet(item, depth + 1)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [_redact_packet(item, depth + 1) for item in islice(value, 80)]
    if isinstance(value, (str, int, float, bool)) or value is None:
        if isinstance(value, str):
            return value[:1000]
        return value
    return str(value)[:300]


def _packet_text(packet: dict[str, Any]) -> str:
    text = json.dumps(_redact_packet(packet), ensure_ascii=False, sort_keys=True)
    return text[:MAX_PACKET_CHARS]


def _parse_prediction(raw_text: str) -> Prediction:
    candidate = raw_text.strip()
    if "```" in candidate:
        candidate = candidate.replace("```json", "```").replace("```", " ").strip()
    parsed: dict[str, Any] | None = None
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError:
        left = candidate.find("{")
        right = candidate.rfind("}")
        if left >= 0 and right > left:
            with suppress(json.JSONDecodeError):
                parsed = json.loads(candidate[left:right + 1])
    if not isinstance(parsed, dict):
        # Fail visibly as an alert needing review; do not silently label it normal.
        return Prediction(
            is_threat=True,
            attack_type="Needs Review",
            confidence=0.0,
            explanation="The model response could not be parsed; this item needs manual review.",
        )

    threat_value = parsed.get("is_threat", False)
    if isinstance(threat_value, str):
        threat_value = threat_value.strip().lower() in {"true", "yes", "1", "threat"}
    confidence_value = parsed.get("confidence", 0)
    try:
        confidence = max(0.0, min(100.0, float(confidence_value)))
    except (TypeError, ValueError):
        confidence = 0.0
    attack_type = str(parsed.get("attack_type") or "Needs Review").strip()[:100]
    severity = str(parsed.get("severity") or "Unknown").strip()
    if severity not in {"Unknown", "Informational", "Low", "Medium", "High", "Critical"}:
        severity = "Unknown"
    explanation = str(parsed.get("explanation") or "No explanation was returned.").strip()[:600]
    return Prediction(
        is_threat=bool(threat_value),
        attack_type=attack_type or "Needs Review",
        severity=severity,
        confidence=confidence,
        explanation=explanation,
    )

# ---------------------------------------------------------------------------
# Basic traffic-rate and anomaly analysis
# ---------------------------------------------------------------------------
def _number(packet: dict[str, Any], key: str) -> float | None:
    """Read a finite non-negative numeric feature; ignore booleans and bad values."""
    value = packet.get(key)
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number < 0 or number != number or number == float("inf"):
        return None
    return number


def _analyze_traffic_features(packet: dict[str, Any]) -> dict[str, Any]:
    """Calculate available rates and flag coarse anomalies for human review.

    These are conservative starter heuristics, not a trained detector or proof
    of an attack. Rates are meaningful only when the capture window and counts
    are measured consistently by the packet/flow collector.
    """
    packet_count = _number(packet, "packet_count")
    total_bytes = _number(packet, "total_bytes")
    duration = _number(packet, "duration_seconds")

    pps = packet_count / duration if packet_count is not None and duration and duration > 0 else _number(packet, "packets_per_second")
    bps = total_bytes / duration if total_bytes is not None and duration and duration > 0 else _number(packet, "bytes_per_second")
    avg_size = (
        total_bytes / packet_count
        if total_bytes is not None and packet_count is not None and packet_count > 0
        else _number(packet, "average_packet_size")
    )

    connections = _number(packet, "connection_count")
    connections_per_second = (
        connections / duration
        if connections is not None and duration is not None and duration > 0
        else None
    )

    syn = _number(packet, "tcp_syn_count")
    ack = _number(packet, "tcp_ack_count")
    rst = _number(packet, "tcp_rst_count")
    syn_ratio = syn / packet_count if syn is not None and packet_count and packet_count > 0 else None
    rst_ratio = rst / packet_count if rst is not None and packet_count and packet_count > 0 else None

    metrics = {
        "packets_per_second": round(pps, 3) if pps is not None else None,
        "bytes_per_second": round(bps, 3) if bps is not None else None,
        "average_packet_size": round(avg_size, 3) if avg_size is not None else None,
        "connections_per_second": round(connections_per_second, 3) if connections_per_second is not None else None,
        "tcp_syn_count": int(syn) if syn is not None else None,
        "tcp_ack_count": int(ack) if ack is not None else None,
        "tcp_rst_count": int(rst) if rst is not None else None,
        "tcp_syn_to_packet_ratio": round(syn_ratio, 4) if syn_ratio is not None else None,
        "tcp_rst_to_packet_ratio": round(rst_ratio, 4) if rst_ratio is not None else None,
    }

    findings: list[str] = []
    # Starter thresholds; tune against representative benign and labeled traffic.
    if pps is not None and pps >= 1000:
        findings.append(f"High packet rate: {pps:.1f} packets/second")
    if connections_per_second is not None and connections_per_second >= 20:
        findings.append(f"High new-connection rate: {connections_per_second:.1f} connections/second")
    if syn_ratio is not None and syn_ratio >= 0.25:
        findings.append(f"TCP SYN packets are {syn_ratio:.0%} of the reported packet count")
    if rst_ratio is not None and rst_ratio >= 0.20:
        findings.append(f"TCP RST packets are {rst_ratio:.0%} of the reported packet count")

    return {"metrics": metrics, "findings": findings}


# ---------------------------------------------------------------------------
# MLX model and inference
# ---------------------------------------------------------------------------
def _read_selected_adapter() -> Path | None:
    """Resolve the selected adapter, keeping all adapter paths inside this project."""
    pointer_file = DATA_DIR / "active_adapter.json"
    if pointer_file.exists():
        try:
            info = json.loads(pointer_file.read_text(encoding="utf-8"))
            candidate = Path(info["adapter_path"]).expanduser().resolve()
            allowed_root = ADAPTER_DIR.resolve()
            if candidate == allowed_root or allowed_root in candidate.parents:
                if (candidate / "adapters.safetensors").exists() and (candidate / "adapter_config.json").exists():
                    return candidate
                logger.warning("Selected adapter path exists but is missing required files: %s", candidate)
        except (KeyError, OSError, ValueError, json.JSONDecodeError) as exc:
            logger.warning("Could not read active adapter selection: %s", exc)
    configured = ADAPTER_DIR.resolve()
    if (configured / "adapters.safetensors").exists() and (configured / "adapter_config.json").exists():
        return configured
    return None


def load_mlx_model() -> None:
    global MODEL, TOKENIZER, MODEL_ERROR, LOADED_ADAPTER_PATH
    try:
        from mlx_lm import load
        adapter_path = _read_selected_adapter()
        logger.info("Loading base model: %s", MODEL_ID)
        if adapter_path:
            logger.info("Loading LoRA adapter: %s", adapter_path)
            model, tokenizer = load(MODEL_ID, adapter_path=str(adapter_path))
        else:
            logger.warning("No valid adapter found; loading the base model only.")
            model, tokenizer = load(MODEL_ID)
        with MODEL_LOCK:
            MODEL = model
            TOKENIZER = tokenizer
            MODEL_ERROR = None
            LOADED_ADAPTER_PATH = str(adapter_path or "none")
        logger.info("MLX model is ready.")
    except Exception as exc:  # Keep health endpoint available to diagnose setup errors.
        MODEL_ERROR = f"{type(exc).__name__}: {exc}"
        logger.exception("Model loading failed")


def _infer_one(packet: dict[str, Any]) -> Prediction:
    if MODEL is None or TOKENIZER is None:
        raise HTTPException(status_code=503, detail=f"Model is not ready: {MODEL_ERROR or 'not loaded'}")

    traffic_analysis = _analyze_traffic_features(packet)
    model_input = dict(packet)
    model_input["cyberai_traffic_analysis"] = traffic_analysis
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "Classify this packet/flow metadata and consider the calculated traffic measurements and review findings:\\n" + _packet_text(model_input)},
    ]
    try:
        prompt = TOKENIZER.apply_chat_template(
            messages, tokenize=False, add_generation_prompt=True
        )
        from mlx_lm import generate
        # The default MLX sampler is greedy (temperature 0), useful for stable labels.
        with MODEL_LOCK:
            raw = generate(
                MODEL,
                TOKENIZER,
                prompt=prompt,
                max_tokens=MAX_GENERATION_TOKENS,
                verbose=False,
            )
        if not isinstance(raw, str):
            raw = str(raw or "")
        prediction = _parse_prediction(raw)
        findings = traffic_analysis["findings"]
        prediction.traffic_metrics = traffic_analysis["metrics"]
        prediction.suspicious_indicators = findings
        prediction.traffic_anomaly = bool(findings)
        prediction.needs_review = bool(findings)
        # Heuristic anomalies warrant review but do not, by themselves, prove an attack.
        # Keep the response internally consistent even if the LLM returns conflicting fields.
        if findings:
            prediction.is_threat = False
            prediction.attack_type = "Needs Review"
            prediction.severity = "Unknown"
            prediction.confidence = 0.0
            prediction.explanation = (
                "Traffic measurements warrant review: "
                + "; ".join(findings)
                + ". This is an anomaly flag, not confirmation of an attack."
            )[:600]
        return prediction
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Inference failed")
        raise HTTPException(status_code=500, detail=f"Inference failed: {type(exc).__name__}") from exc

# ---------------------------------------------------------------------------
# Feedback persistence and staged training
# ---------------------------------------------------------------------------
def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    if not path.exists():
        return records
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            try:
                item = json.loads(line)
                if isinstance(item, dict):
                    records.append(item)
            except json.JSONDecodeError:
                logger.warning("Skipping malformed JSONL line in %s", path)
    return records


def _write_state(**updates: Any) -> dict[str, Any]:
    state: dict[str, Any] = {}
    if TRAIN_STATE_FILE.exists():
        with suppress(Exception):
            state = json.loads(TRAIN_STATE_FILE.read_text(encoding="utf-8"))
    state.update(updates)
    tmp = TRAIN_STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    tmp.replace(TRAIN_STATE_FILE)
    return state


def _persist_feedback(record: dict[str, Any]) -> None:
    fingerprint = record["fingerprint"]
    # Deduplicate exact packet + label submissions.
    with FEEDBACK_FILE.open("a+", encoding="utf-8") as handle:
        handle.seek(0)
        for line in handle:
            with suppress(json.JSONDecodeError):
                if json.loads(line).get("fingerprint") == fingerprint:
                    return
        handle.seek(0, os.SEEK_END)
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        handle.flush()


def _make_training_example(record: dict[str, Any]) -> dict[str, Any]:
    target = {
        "is_threat": bool(record["is_threat"]),
        "attack_type": str(record["attack_type"]),
        "severity": str(record.get("severity") or "Unknown"),
        "explanation": str(record.get("explanation") or "Human-confirmed classification."),
    }
    return {
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": "Classify this packet metadata:\n" + _packet_text(record["packet"])},
            {"role": "assistant", "content": json.dumps(target, ensure_ascii=False)},
        ]
    }


def _prepare_feedback_dataset(records: list[dict[str, Any]], output_dir: Path) -> tuple[int, int]:
    # Only explicitly validated human feedback reaches this dataset.
    deduped: dict[str, dict[str, Any]] = {}
    for record in records:
        if record.get("validated") is True and record.get("packet") and record.get("attack_type"):
            deduped[record["fingerprint"]] = record
    selected = [item for item in deduped.values() if item.get("severity") in {"Informational", "Low", "Medium", "High", "Critical"}]
    labels = {str(item.get("attack_type", "")).strip().lower() for item in selected}
    if len(selected) < MIN_FEEDBACK_FOR_TRAINING:
        raise ValueError(f"Need at least {MIN_FEEDBACK_FOR_TRAINING} validated examples; have {len(selected)}.")
    if len(labels) < 2:
        raise ValueError("Need at least two different attack_type labels before training.")
    if len({str(item.get("severity")) for item in selected}) < 2:
        raise ValueError("Need at least two different human-reviewed severity labels before training.")

    rng = random.Random(20261130)
    rng.shuffle(selected)
    split_at = max(1, min(len(selected) - 1, int(len(selected) * 0.8)))
    train_rows = [_make_training_example(item) for item in selected[:split_at]]
    valid_rows = [_make_training_example(item) for item in selected[split_at:]]
    output_dir.mkdir(parents=True, exist_ok=True)
    for name, rows in (("train.jsonl", train_rows), ("valid.jsonl", valid_rows)):
        with (output_dir / name).open("w", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return len(train_rows), len(valid_rows)


def _mlx_lora_command() -> list[str]:
    executable = shutil.which("mlx_lm.lora")
    if executable:
        return [executable]
    # Supported fallback for environments where the console script isn't on PATH.
    return [sys.executable, "-m", "mlx_lm.lora"]


def _run_staged_training() -> None:
    global TRAINING_RUNNING, LAST_TRAINING_MESSAGE
    with TRAINING_LOCK:
        if TRAINING_RUNNING:
            return
        TRAINING_RUNNING = True
    try:
        records = _read_jsonl(FEEDBACK_FILE)
        state = _write_state(attempted_feedback_count=len(records), last_attempt_utc=datetime.now(timezone.utc).isoformat())
        previous_count = int(state.get("trained_feedback_count", 0))
        if len(records) - previous_count < MIN_FEEDBACK_FOR_TRAINING:
            LAST_TRAINING_MESSAGE = f"Waiting for more validated feedback ({len(records)} total)."
            return

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        run_data_dir = PACKET_DATA_DIR / "runs" / stamp / "dataset"
        train_count, valid_count = _prepare_feedback_dataset(records, run_data_dir)

        current_adapter = _read_selected_adapter()
        if current_adapter is None:
            raise FileNotFoundError(
                "Cannot fine-tune without adapters/adapters.safetensors and adapter_config.json."
            )
        candidate_dir = CANDIDATES_DIR / stamp
        candidate_dir.mkdir(parents=True, exist_ok=False)

        cmd = _mlx_lora_command() + [
            "--model", MODEL_ID,
            "--train",
            "--data", str(run_data_dir),
            "--iters", str(TRAINING_ITERS),
            "--batch-size", str(TRAINING_BATCH_SIZE),
            "--learning-rate", "1e-5",
            "--num-layers", "16",
            "--adapter-path", str(candidate_dir),
            "--resume-adapter-file", str(current_adapter / "adapters.safetensors"),
        ]
        LAST_TRAINING_MESSAGE = f"Training candidate adapter {stamp} ({train_count} train / {valid_count} validation examples)."
        logger.info(LAST_TRAINING_MESSAGE)
        result = subprocess.run(
            cmd,
            cwd=str(BASE_DIR),
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        log_tail = (result.stdout or "")[-5000:]
        (candidate_dir / "training.log").write_text(log_tail, encoding="utf-8")
        weights_file = candidate_dir / "adapters.safetensors"
        config_file = candidate_dir / "adapter_config.json"
        if result.returncode != 0 or not weights_file.exists() or not config_file.exists():
            raise RuntimeError(f"MLX training failed (exit={result.returncode}). See {candidate_dir / 'training.log'}")

        candidate_info = {
            "adapter_path": str(candidate_dir.resolve()),
            "created_utc": datetime.now(timezone.utc).isoformat(),
            "feedback_count": len(records),
            "train_examples": train_count,
            "validation_examples": valid_count,
            "requires_server_restart": True,
            "activated": False,
        }
        LATEST_CANDIDATE_FILE.write_text(json.dumps(candidate_info, indent=2), encoding="utf-8")
        updates = {"trained_feedback_count": len(records), "latest_candidate": candidate_info["adapter_path"]}
        _write_state(**updates)

        if AUTO_SELECT_CANDIDATE:
            pointer = DATA_DIR / "active_adapter.json"
            pointer.write_text(json.dumps({"adapter_path": str(candidate_dir.resolve())}, indent=2), encoding="utf-8")
            candidate_info["activated"] = True
            LATEST_CANDIDATE_FILE.write_text(json.dumps(candidate_info, indent=2), encoding="utf-8")
            LAST_TRAINING_MESSAGE = "Training succeeded; candidate selected for the next server restart."
        else:
            LAST_TRAINING_MESSAGE = "Training succeeded; candidate saved but not activated. Review it before selecting/restarting."
        logger.info(LAST_TRAINING_MESSAGE)
    except Exception as exc:
        LAST_TRAINING_MESSAGE = f"Training not completed: {type(exc).__name__}: {exc}"
        logger.exception(LAST_TRAINING_MESSAGE)
    finally:
        with TRAINING_LOCK:
            TRAINING_RUNNING = False


def _feedback_worker() -> None:
    while True:
        item = FEEDBACK_QUEUE.get()
        try:
            if item is None:
                return
            _persist_feedback(item)
            if AUTO_TRAIN:
                TRAINING_EVENT.set()
        except Exception:
            logger.exception("Could not persist feedback")
        finally:
            FEEDBACK_QUEUE.task_done()


def _training_worker() -> None:
    while True:
        TRAINING_EVENT.wait(timeout=10)
        TRAINING_EVENT.clear()
        if not AUTO_TRAIN:
            continue
        # Avoid repeated attempts until the minimum amount of *new* feedback arrives.
        records = _read_jsonl(FEEDBACK_FILE)
        state = _write_state()
        trained_count = int(state.get("trained_feedback_count", 0))
        attempted_count = int(state.get("attempted_feedback_count", 0))
        baseline_count = max(trained_count, attempted_count)
        if len(records) - baseline_count >= MIN_FEEDBACK_FOR_TRAINING:
            _run_staged_training()


def _start_workers() -> None:
    global WORKERS_STARTED
    if WORKERS_STARTED:
        return
    threading.Thread(target=_feedback_worker, name="feedback-writer", daemon=True).start()
    threading.Thread(target=_training_worker, name="lora-trainer", daemon=True).start()
    WORKERS_STARTED = True

# ---------------------------------------------------------------------------
# Optional threat-intelligence scraper loop (does not feed packet training)
# ---------------------------------------------------------------------------
def _scraper_worker() -> None:
    try:
        from html_scraper_train import scrape_cycle
    except Exception:
        logger.exception("Could not import html_scraper_train.py; scraper disabled.")
        return
    while True:
        try:
            count = scrape_cycle()
            logger.info("Threat-intelligence scraper saved %s new article(s).", count)
        except Exception:
            logger.exception("Threat-intelligence scrape cycle failed")
        time.sleep(max(60, SCRAPER_INTERVAL_SECONDS))

# ---------------------------------------------------------------------------
# FastAPI application
# ---------------------------------------------------------------------------
app = FastAPI(title="WireSense Server", version="1.1.0")
app.add_middleware(ProtectedRequestMiddleware)


@app.on_event("startup")
async def on_startup() -> None:
    if TOKEN_CREATED:
        print("\n[WireSense] Created a new API token. The token is saved with owner-only file permissions.")
        print(f"[WireSense] Token file: {TOKEN_PATH}")
        print("[WireSense] Retrieve it locally when needed; it is deliberately not printed to logs.\n")
    else:
        logger.info("API token loaded from %s", TOKEN_PATH)
    load_mlx_model()
    _start_workers()
    if ENABLE_SCRAPER:
        threading.Thread(target=_scraper_worker, name="threat-intel-scraper", daemon=True).start()


@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "ok": True,
        "model_loaded": MODEL is not None,
        "model": MODEL_ID,
    }


@app.get("/status", dependencies=[Depends(require_api_token)])
def status() -> dict[str, Any]:
    records = _read_jsonl(FEEDBACK_FILE)
    candidate = None
    if LATEST_CANDIDATE_FILE.exists():
        with suppress(Exception):
            candidate = json.loads(LATEST_CANDIDATE_FILE.read_text(encoding="utf-8"))
    return {
        "model_loaded": MODEL is not None,
        "model_error": MODEL_ERROR,
        "auto_training_enabled": AUTO_TRAIN,
        "training_running": TRAINING_RUNNING,
        "training_message": LAST_TRAINING_MESSAGE,
        "feedback_count": len(records),
        "feedback_queue_size": FEEDBACK_QUEUE.qsize(),
        "minimum_feedback_for_training": MIN_FEEDBACK_FOR_TRAINING,
        "latest_candidate": candidate,
        "loaded_adapter": LOADED_ADAPTER_PATH,
        "selected_adapter_for_next_start": str(_read_selected_adapter() or "none"),
    }


@app.post("/analyze", dependencies=[Depends(require_api_token)])
def analyze(request: AnalyzeRequest) -> dict[str, Any]:
    results = []
    for index, packet in enumerate(request.packets):
        prediction = _infer_one(packet)
        results.append({"packet_index": index, **prediction.model_dump()})
    return {"results": results, "model": MODEL_ID}


def _summarize_pcap(path: Path) -> dict[str, Any]:
    """Extract aggregate packet metadata from a PCAP/PCAPNG file; never inspect payloads."""
    try:
        from scapy.all import IP, IPv6, TCP, UDP, PcapReader
    except ImportError as exc:
        raise HTTPException(
            status_code=503,
            detail="PCAP support is not installed. Install scapy in the server virtual environment.",
        ) from exc

    packet_count = total_bytes = syn_count = ack_count = rst_count = 0
    first_ts = last_ts = None
    flow_keys: set[tuple[Any, ...]] = set()
    protocol_counts: dict[str, int] = {}
    source_ports: dict[str, int] = {}
    destination_ports: dict[str, int] = {}
    try:
        with PcapReader(str(path)) as reader:
            for packet in reader:
                packet_count += 1
                if packet_count > PCAP_MAX_PACKETS:
                    raise HTTPException(
                        status_code=413,
                        detail=f"Capture exceeds the {PCAP_MAX_PACKETS:,}-packet processing limit.",
                    )
                try:
                    ts = float(packet.time)
                    if first_ts is None or ts < first_ts:
                        first_ts = ts
                    if last_ts is None or ts > last_ts:
                        last_ts = ts
                except (TypeError, ValueError, OverflowError):
                    pass
                try:
                    total_bytes += len(packet)
                except Exception:
                    pass

                src = dst = None
                ip = packet.getlayer(IP)
                if ip is not None:
                    src, dst = str(ip.src), str(ip.dst)
                    proto = {6: "TCP", 17: "UDP", 1: "ICMP"}.get(int(ip.proto), f"IP-{int(ip.proto)}")
                elif (ip := packet.getlayer(IPv6)) is not None:
                    src, dst = str(ip.src), str(ip.dst)
                    proto = {6: "TCP", 17: "UDP", 58: "ICMPv6"}.get(int(ip.nh), f"IPv6-{int(ip.nh)}")
                else:
                    proto = "Other"
                protocol_counts[proto] = protocol_counts.get(proto, 0) + 1

                tcp = packet.getlayer(TCP)
                if tcp is not None:
                    flags = int(tcp.flags)
                    syn_count += int(bool(flags & 0x02))
                    ack_count += int(bool(flags & 0x10))
                    rst_count += int(bool(flags & 0x04))
                    transport, transport_name = tcp, "TCP"
                else:
                    transport, transport_name = packet.getlayer(UDP), "UDP"
                if transport is not None:
                    sport, dport = int(transport.sport), int(transport.dport)
                    source_port, destination_port = str(sport), str(dport)
                    source_ports[source_port] = source_ports.get(source_port, 0) + 1
                    destination_ports[destination_port] = destination_ports.get(destination_port, 0) + 1
                    if src is not None and dst is not None:
                        endpoints = ((src, sport), (dst, dport))
                        if endpoints[0] > endpoints[1]:
                            endpoints = endpoints[::-1]
                        flow_keys.add((transport_name, endpoints))
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Could not parse uploaded capture")
        raise HTTPException(status_code=400, detail=f"Invalid or unsupported PCAP/PCAPNG file: {type(exc).__name__}") from exc

    if packet_count == 0:
        raise HTTPException(status_code=400, detail="The capture contains no readable packets.")
    duration = max(0.0, (last_ts - first_ts)) if first_ts is not None and last_ts is not None else 0.0
    # A zero-duration capture still reports counts; rates are omitted rather than divided by zero.
    summary = {
        "capture_source": "offline_pcap",
        "packet_count": packet_count,
        "total_bytes": total_bytes,
        "duration_seconds": round(duration, 6),
        "connection_count": len(flow_keys),
        "tcp_syn_count": syn_count,
        "tcp_ack_count": ack_count,
        "tcp_rst_count": rst_count,
        "protocol_counts": protocol_counts,
        "top_source_ports": sorted(source_ports.items(), key=lambda x: x[1], reverse=True)[:10],
        "top_destination_ports": sorted(destination_ports.items(), key=lambda x: x[1], reverse=True)[:10],
    }
    if duration <= 0:
        summary["average_packet_size"] = round(total_bytes / packet_count, 3)
    return summary


@app.post("/analyze/pcap", dependencies=[Depends(require_api_token)])
async def analyze_pcap(file: UploadFile = File(...)) -> dict[str, Any]:
    """Analyze a bounded offline PCAP/PCAPNG upload using aggregate metadata only."""
    filename = (file.filename or "capture.pcap").lower()
    temp_path: Path | None = None
    total = 0
    try:
        if not (filename.endswith(".pcap") or filename.endswith(".pcapng")):
            raise HTTPException(status_code=415, detail="Upload a .pcap or .pcapng file.")
        with tempfile.NamedTemporaryFile(prefix="cyberai_capture_", suffix=Path(filename).suffix, delete=False) as tmp:
            temp_path = Path(tmp.name)
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > PCAP_MAX_BYTES:
                    raise HTTPException(status_code=413, detail=f"Capture exceeds the {PCAP_MAX_BYTES // (1024 * 1024)} MB upload limit.")
                tmp.write(chunk)
        if total == 0:
            raise HTTPException(status_code=400, detail="The uploaded capture is empty.")
        summary = await run_in_threadpool(_summarize_pcap, temp_path)
        prediction = await run_in_threadpool(_infer_one, summary)
        return {
            "filename": Path(filename).name,
            "file_size_bytes": total,
            "capture_summary": summary,
            "result": prediction.model_dump(),
            "model": MODEL_ID,
        }
    finally:
        if temp_path is not None:
            with suppress(OSError):
                temp_path.unlink()
        await file.close()


@app.post("/feedback", dependencies=[Depends(require_api_token)])
def feedback(request: FeedbackRequest) -> dict[str, Any]:
    if not request.validated:
        raise HTTPException(
            status_code=400,
            detail="Feedback is stored for training only when validated=true after human review.",
        )
    cleaned_packet = _redact_packet(request.packet)
    if request.severity not in {"Unknown", "Informational", "Low", "Medium", "High", "Critical"}:
        raise HTTPException(status_code=422, detail="Severity must be Unknown, Informational, Low, Medium, High, or Critical.")
    fingerprint_input = json.dumps(
        {"packet": cleaned_packet, "is_threat": request.is_threat, "attack_type": request.attack_type.strip(), "severity": request.severity},
        ensure_ascii=False,
        sort_keys=True,
    )
    record = {
        "fingerprint": hashlib.sha256(fingerprint_input.encode("utf-8")).hexdigest(),
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "packet": cleaned_packet,
        "is_threat": request.is_threat,
        "attack_type": request.attack_type.strip(),
        "severity": request.severity,
        "explanation": request.explanation.strip(),
        "validated": True,
    }
    try:
        FEEDBACK_QUEUE.put_nowait(record)
    except queue.Full as exc:
        raise HTTPException(status_code=503, detail="Feedback queue is full; retry later.") from exc
    return {"accepted": True, "queued": True, "message": "Human-validated feedback queued."}


@app.post("/training/select-latest", dependencies=[Depends(require_api_token)])
def select_latest_candidate() -> dict[str, Any]:
    """Select the latest successful candidate for the next server restart."""
    if not LATEST_CANDIDATE_FILE.exists():
        raise HTTPException(status_code=404, detail="No trained candidate is available.")
    try:
        candidate = json.loads(LATEST_CANDIDATE_FILE.read_text(encoding="utf-8"))
        candidate_path = Path(candidate["adapter_path"]).resolve()
        allowed_root = CANDIDATES_DIR.resolve()
        if allowed_root not in candidate_path.parents:
            raise ValueError("Candidate path is outside the candidates directory")
        if not (candidate_path / "adapters.safetensors").exists():
            raise FileNotFoundError("Candidate adapter weights are missing")
        pointer = DATA_DIR / "active_adapter.json"
        pointer.write_text(json.dumps({"adapter_path": str(candidate_path)}, indent=2), encoding="utf-8")
        candidate["activated"] = True
        LATEST_CANDIDATE_FILE.write_text(json.dumps(candidate, indent=2), encoding="utf-8")
        return {"selected": True, "adapter_path": str(candidate_path), "restart_required": True}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not select candidate: {exc}") from exc


if __name__ == "__main__":
    import uvicorn

    print("\nWireSense server starting. Press Ctrl+C to stop.")
    print(f"Local health check: http://127.0.0.1:{PORT}/health")
    print(f"Network bind: {HOST}:{PORT}")
    print("The default bind is localhost-only. Remote access requires an explicitly configured secure HTTPS reverse proxy.")
    print(f"Bind override (if intentionally required): CYBERAI_HOST={HOST}")
    uvicorn.run(app, host=HOST, port=PORT, workers=1, reload=False)
