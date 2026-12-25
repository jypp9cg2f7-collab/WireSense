"""Local Ollama inference for aggregate, defensive capture review on Linux.

Only an already installed local model is used. No model is downloaded here.
"""
import json
import math
from itertools import islice
import urllib.error
import urllib.request

DEFAULT_MODEL = "qwen2.5:3b"
MODELS = (DEFAULT_MODEL, "qwen2.5:7b", "llama3.2:3b", "qwen2.5:1.5b")
_BASE = "http://127.0.0.1:11434"
_MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _request(path, data=None, timeout=5):
    body = json.dumps(data).encode("utf-8") if data is not None else None
    request = urllib.request.Request(_BASE + path, data=body,
                                     headers={"Content-Type": "application/json"})
    try:
        with _HTTP.open(request, timeout=timeout) as response:
            content = response.read(_MAX_RESPONSE_BYTES + 1)
        if len(content) > _MAX_RESPONSE_BYTES:
            raise RuntimeError("Local Ollama response exceeds the size limit.")
        return json.loads(content)
    except (OSError, ValueError, urllib.error.URLError) as exc:
        raise RuntimeError("Could not communicate with local Ollama. Start Ollama and check its local server and model installation.") from exc


def installed_models():
    """Return locally installed model names, or raise a readable connection error."""
    result = _request("/api/tags")
    if not isinstance(result, dict) or not isinstance(result.get("models"), list):
        raise RuntimeError("Local Ollama returned an invalid model list.")
    names = []
    for model in result["models"]:
        if not isinstance(model, dict):
            continue
        name = model.get("name") or model.get("model")
        if (isinstance(name, str) and name and "cloud" not in name.lower()
                and not model.get("remote_model") and not model.get("remote_host")):
            names.append(name)
    return sorted(set(names))


def _aggregate(summary):
    """Allow only numerical capture totals and protocol counts into the prompt."""
    keys = ("packet_count", "total_bytes", "duration_seconds", "connection_count",
            "tcp_syn_count", "tcp_ack_count", "tcp_rst_count", "packets_per_second",
            "bytes_per_second", "average_packet_size")
    def number(value):
        if type(value) is int:
            return value >= 0
        return type(value) is float and math.isfinite(value) and value >= 0
    result = {key: summary[key] for key in keys if number(summary.get(key))}
    protocols = summary.get("protocol_counts")
    if isinstance(protocols, dict):
        result["protocol_counts"] = {
            key: value for key, value in islice(protocols.items(), 100)
            if isinstance(key, str) and 0 < len(key) <= 32
            and all(c.isascii() and (c.isalnum() or c in "._-+") for c in key)
            and number(value)
        }
    return result


def infer(summary, model_id):
    """Review aggregate traffic metadata and return a WireSense prediction dict."""
    if not isinstance(summary, dict):
        raise ValueError("Capture summary must be a dictionary.")
    data = _aggregate(summary)
    if "packet_count" not in data:
        raise ValueError("Capture summary must include a valid packet count.")
    if model_id not in installed_models():
        raise RuntimeError("Selected model is not installed locally in Ollama. Install it separately or choose an installed model.")
    prompt = (
        "Review aggregate network traffic for defensive triage. Use only the supplied measurements. "
        "An anomaly alone does not establish an attack. Do not invent hosts, payloads, or events. "
        "Return a JSON object with is_threat (boolean), attack_type (Normal or Needs Review), "
        "severity (Unknown or Informational), confidence (0 to 100), explanation "
        "(one short sentence citing measurements), and needs_review (boolean). "
        "Use Needs Review when evidence is insufficient or unusual.\n"
        + json.dumps(data, allow_nan=False)
    )
    response = _request("/api/generate", {"model": model_id, "prompt": prompt,
                         "format": "json", "stream": False,
                         "options": {"temperature": 0}}, timeout=180)
    try:
        parsed = json.loads(response["response"])
        explanation = parsed["explanation"].strip()[:600]
        if not explanation or not isinstance(parsed.get("needs_review"), bool):
            raise ValueError("Invalid review")
        confidence = parsed["confidence"]
        if type(confidence) not in (float, int):
            raise ValueError("Invalid confidence")
        if isinstance(confidence, float) and not math.isfinite(confidence):
            raise ValueError("Invalid confidence")
        review = parsed["needs_review"] or parsed.get("attack_type") != "Normal" or parsed.get("is_threat") is not False
        return {"is_threat": False, "attack_type": "Needs Review" if review else "Normal",
                "severity": "Unknown" if review else "Informational",
                "confidence": 0.0 if review else max(0.0, min(100.0, confidence)),
                "explanation": explanation, "needs_review": review,
                "traffic_anomaly": review, "suspicious_indicators": [], "traffic_metrics": data}
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise RuntimeError("Local model returned an invalid review. Try another installed model.") from exc
