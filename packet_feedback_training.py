#!/usr/bin/env python3
"""Train a review-gated WireSense packet-metadata LoRA candidate.

Only explicit human reviews with a known verdict and non-Unknown severity are
eligible. This is defensive classification of aggregate metadata, not packet
payload inspection or offensive action automation.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import logging
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

APP_SUPPORT = Path.home() / "Library" / "Application Support" / "WireSense"
FEEDBACK_FILE = APP_SUPPORT / "local_feedback.jsonl"
RUNS_DIR = APP_SUPPORT / "training" / "packet_feedback" / "runs"
CANDIDATES_DIR = APP_SUPPORT / "training" / "packet_feedback" / "candidates"
SEVERITIES = {"Informational", "Low", "Medium", "High", "Critical"}
SYSTEM_PROMPT = (
    "You are WireSense, a defensive network-traffic metadata classifier. "
    "Use only the supplied aggregate packet and flow metadata. Do not infer payloads, "
    "hosts, or events that are not present. A statistical anomaly is a reason to review, "
    "not proof of an attack. Return one JSON object with is_threat (boolean), attack_type, "
    "severity (Informational, Low, Medium, High, or Critical), confidence (0-100, uncalibrated), "
    "and a concise evidence-based explanation. Use conservative labels when evidence is weak."
)
LOG = logging.getLogger("wiresense.packet_feedback_training")


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    if not path.exists():
        return rows
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            try:
                row = json.loads(line)
                if isinstance(row, dict):
                    rows.append(row)
            except json.JSONDecodeError:
                continue
    return rows


def normalize_review(row: dict[str, Any]) -> dict[str, Any] | None:
    if row.get("validated") is not True:
        return None
    result = row.get("model_result") or {}
    summary = row.get("summary") or {}
    if not isinstance(result, dict) or not isinstance(summary, dict) or not summary:
        return None
    severity = str(row.get("corrected_severity") or result.get("severity") or "Unknown")
    if severity not in SEVERITIES:
        return None
    verdict = str(row.get("corrected_verdict") or "Not specified")
    if verdict not in {"Benign", "Threat"}:
        return None
    is_correct = bool(row.get("reviewer_says_correct"))
    is_threat = bool(result.get("is_threat")) if is_correct else verdict == "Threat"
    if is_correct and verdict == "Benign":
        is_threat = False
    if is_correct and verdict == "Threat":
        is_threat = True
    if is_threat:
        attack_type = str(row.get("corrected_attack_type") or (result.get("attack_type") if is_correct else "Threat (type unspecified)") or "Threat (type unspecified)")[:100]
        if attack_type.lower() in {"normal", "benign", "verified benign"}:
            attack_type = "Threat (type unspecified)"
    else:
        attack_type = "Verified Benign"
    label = {
        "is_threat": is_threat,
        "attack_type": attack_type,
        "severity": severity,
        "confidence": 50.0,
        "explanation": "Human-reviewed label. Confidence is a neutral training placeholder and is not calibrated.",
    }
    fingerprint = hashlib.sha256(json.dumps(summary, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return {
        "fingerprint": fingerprint,
        "timestamp": str(row.get("timestamp") or ""),
        "summary": summary,
        "label": label,
    }


def prepare_dataset(feedback_file: Path, min_examples: int = 50) -> tuple[Path, int, int]:
    dedup = {}
    for row in read_jsonl(feedback_file):
        normalized = normalize_review(row)
        if normalized:
            key = normalized["fingerprint"]
            previous = dedup.get(key)
            if previous is None or normalized["timestamp"] >= previous["timestamp"]:
                dedup[key] = normalized
    rows = sorted(dedup.values(), key=lambda x: x["timestamp"])
    if len(rows) < min_examples:
        raise ValueError(f"Need {min_examples} distinct human-reviewed packet records with explicit verdict and severity; found {len(rows)}.")
    by_verdict = {label: [row for row in rows if row["label"]["is_threat"] is label] for label in (False, True)}
    if any(len(group) < 5 for group in by_verdict.values()):
        raise ValueError("Need at least five reviewed examples in each verdict class so training and validation can include both Benign and Threat.")
    if len({x["label"]["severity"] for x in rows}) < 2:
        raise ValueError("Need at least two different severity levels.")
    # Hold out the newest fifth within each verdict class. This preserves time
    # ordering while ensuring validation includes both benign and threat samples.
    train, valid = [], []
    for group in by_verdict.values():
        group.sort(key=lambda x: x["timestamp"])
        n_valid = max(1, int(round(len(group) * 0.2)))
        n_valid = min(n_valid, len(group) - 2)
        train.extend(group[:-n_valid])
        valid.extend(group[-n_valid:])
    train.sort(key=lambda x: x["timestamp"])
    valid.sort(key=lambda x: x["timestamp"])
    if {x["label"]["is_threat"] for x in valid} != {False, True}:
        raise ValueError("The held-out validation set must contain both verdict classes.")
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    run_dir = RUNS_DIR / stamp
    dataset = run_dir / "dataset"
    dataset.mkdir(parents=True, exist_ok=False)
    for folder in (APP_SUPPORT, APP_SUPPORT / "training", APP_SUPPORT / "training" / "packet_feedback", run_dir, dataset):
        try:
            folder.chmod(0o700)
        except OSError:
            pass
    for filename, selected in (("train.jsonl", train), ("valid.jsonl", valid)):
        tmp = dataset / (filename + ".tmp")
        target = dataset / filename
        with tmp.open("w", encoding="utf-8") as handle:
            for row in selected:
                example = {"messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": "Classify this offline packet/flow metadata and assign an analyst-reviewed severity. Do not assume packet payload contents.\n" + json.dumps(row["summary"], ensure_ascii=False, sort_keys=True)},
                    {"role": "assistant", "content": json.dumps(row["label"], ensure_ascii=False)},
                ]}
                handle.write(json.dumps(example, ensure_ascii=False) + "\n")
        try:
            tmp.chmod(0o600)
        except OSError:
            pass
        tmp.replace(target)
    manifest = {
        "task": "packet_metadata_verdict_and_severity",
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "records": len(rows),
        "train_examples": len(train),
        "validation_examples": len(valid),
        "train_verdict_counts": {"benign": sum(not x["label"]["is_threat"] for x in train), "threat": sum(x["label"]["is_threat"] for x in train)},
        "validation_verdict_counts": {"benign": sum(not x["label"]["is_threat"] for x in valid), "threat": sum(x["label"]["is_threat"] for x in valid)},
        "split_policy": "within each verdict class, newest 20 percent held out; both classes required in validation",
        "deduplication": "SHA-256 of normalized summary; latest review wins",
        "human_review_only": True,
    }
    (run_dir / "dataset_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    try:
        (run_dir / "dataset_manifest.json").chmod(0o600)
    except OSError:
        pass
    return run_dir, len(train), len(valid)


def parse_object(text: str) -> dict[str, Any] | None:
    left, right = text.find("{"), text.rfind("}")
    if left < 0 or right <= left:
        return None
    try:
        value = json.loads(text[left:right+1])
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError:
        return None


def evaluate_candidate(model_id: str, adapter_dir: Path, validation_path: Path, limit: int = 30) -> dict[str, Any]:
    from mlx_lm import generate, load
    rows = read_jsonl(validation_path)[:limit]
    model, tokenizer = load(model_id, adapter_path=str(adapter_dir))
    parsed_count = verdict_correct = severity_correct = 0
    details = []
    for index, row in enumerate(rows):
        messages = row.get("messages", [])
        prompt = tokenizer.apply_chat_template(messages[:2], tokenize=False, add_generation_prompt=True)
        generated = generate(model, tokenizer, prompt=prompt, max_tokens=220, verbose=False)
        prediction = parse_object(str(generated or "")) or {}
        expected = parse_object(messages[2].get("content", "")) or {}
        valid = isinstance(prediction.get("is_threat"), bool)
        verdict_ok = valid and prediction["is_threat"] is expected.get("is_threat")
        severity_ok = valid and str(prediction.get("severity", "Unknown")) == str(expected.get("severity"))
        parsed_count += int(valid)
        verdict_correct += int(verdict_ok)
        severity_correct += int(severity_ok)
        details.append({"index": index, "json_valid": valid, "verdict_correct": verdict_ok, "severity_correct": severity_ok, "expected": expected, "generated": str(generated or "")[:1000]})
    n = max(1, len(rows))
    metrics = {
        "validation_examples_checked": len(rows),
        "json_parse_rate": round(parsed_count/n, 4),
        "verdict_accuracy": round(verdict_correct/n, 4),
        "severity_accuracy": round(severity_correct/n, 4),
        "basic_gate_passed": parsed_count/n >= 0.8 and verdict_correct/n >= 0.8 and severity_correct/n >= 0.7,
        "note": "Small held-out check only. This is not a representative real-world detection benchmark. Confidence is not calibrated.",
        "per_example": details,
    }
    return metrics


def run_training(model_id: str, feedback_file: Path = FEEDBACK_FILE, min_examples: int = 50) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", model_id.strip()):
        raise ValueError("Model ID must look like publisher/model-repository.")
    model_id = model_id.strip()
    run_dir, train_count, valid_count = prepare_dataset(feedback_file, min_examples)
    candidate = CANDIDATES_DIR / run_dir.name
    candidate.mkdir(parents=True, exist_ok=False)
    try:
        candidate.chmod(0o700)
    except OSError:
        pass
    lowered = model_id.lower()
    num_layers = 4 if any(tag in lowered for tag in ("360m", "0.5b", "0.6b")) else 6 if any(tag in lowered for tag in ("1.1b", "1b", "1.5b")) else 8
    command = [sys.executable, "-m", "mlx_lm.lora", "--model", model_id, "--train", "--data", str(run_dir/"dataset"), "--iters", "100", "--batch-size", "1", "--learning-rate", "1e-5", "--num-layers", str(num_layers), "--adapter-path", str(candidate)]
    log_path = run_dir / "training.log"
    with log_path.open("w", encoding="utf-8") as log:
        completed = subprocess.run(command, cwd=str(Path(__file__).resolve().parent), stdout=log, stderr=subprocess.STDOUT, check=False, text=True)
    weights = candidate / "adapters.safetensors"
    config = candidate / "adapter_config.json"
    if completed.returncode or not weights.exists() or not config.exists():
        raise RuntimeError(f"MLX-LM training failed (exit {completed.returncode}). Inspect {log_path}.")
    try:
        metrics = evaluate_candidate(model_id, candidate, run_dir/"dataset"/"valid.jsonl")
    except Exception as exc:
        metrics = {"basic_gate_passed": False, "evaluation_error": f"{type(exc).__name__}: {exc}"}
    (run_dir/"evaluation.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    manifest = {"task": "packet_metadata_verdict_and_severity", "base_model": model_id, "candidate_adapter": str(candidate), "train_examples": train_count, "validation_examples": valid_count, "activated": False, "activation_requires_human_approval": True, "candidate_ready_for_review": bool(metrics.get("basic_gate_passed", False)), "evaluation": {k:v for k,v in metrics.items() if k != "per_example"}, "training_log": str(log_path)}
    (run_dir/"candidate_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    try:
        (run_dir/"candidate_manifest.json").chmod(0o600)
        (run_dir/"evaluation.json").chmod(0o600)
    except OSError:
        pass
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="Train WireSense packet-feedback adapter")
    parser.add_argument("--model", required=True)
    parser.add_argument("--feedback", type=Path, default=FEEDBACK_FILE)
    parser.add_argument("--min-examples", type=int, default=50)
    args = parser.parse_args()
    print(json.dumps(run_training(args.model, args.feedback, args.min_examples), indent=2))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
