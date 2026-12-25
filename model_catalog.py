"""Download official, verified GGUF models for the local runtime."""

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re
import ssl
import tempfile
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, build_opener

import certifi

CHUNK_BYTES = 1024 * 1024


@dataclass(frozen=True)
class Model:
    filename: str
    size: int
    sha256: str
    url: str


DEFAULT_MODEL = "Qwen2.5 0.5B Instruct (Q4_K_M)"
MODELS = {
    DEFAULT_MODEL: Model(
        "qwen2.5-0.5b-instruct-q4_k_m.gguf",
        491400032,
        "74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db",
        "https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/"
        "12145bd1d629190a4d44254073650877954d02c9/qwen2.5-0.5b-instruct-q4_k_m.gguf",
    ),
    "Qwen2.5 1.5B Instruct (Q4_K_M)": Model(
        "qwen2.5-1.5b-instruct-q4_k_m.gguf",
        1117320736,
        "6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e",
        "https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/"
        "91cad51170dc346986eccefdc2dd33a9da36ead9/qwen2.5-1.5b-instruct-q4_k_m.gguf",
    ),
}


class DownloadCancelled(Exception):
    """The user cancelled a model download."""


def _check_url(url):
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    approved = (
        host in {"huggingface.co", "cas-bridge.xethub.hf.co", "cdn.hf.co"}
        or host.endswith(".cdn.hf.co")
        or re.fullmatch(r"cdn-lfs(?:-[a-z0-9-]+)?\.huggingface\.co", host)
    )
    if parsed.scheme != "https" or not approved or parsed.username is not None or parsed.port not in (None, 443):
        raise ValueError("The model download destination is not an official HTTPS download host.")


class _VerifiedRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        _check_url(newurl)
        return super().redirect_request(request, fp, code, message, headers, newurl)


def model_path(model_dir, name):
    return Path(model_dir) / MODELS[name].filename


def _check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise DownloadCancelled("Model download cancelled.")


def _already_verified(path, entry, cancel):
    if not path.is_file() or path.stat().st_size != entry.size:
        return False
    digest = sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK_BYTES), b""):
            _check_cancel(cancel)
            digest.update(chunk)
    return digest.hexdigest() == entry.sha256


def verify(model_dir, name, cancel=None):
    """Check a previously downloaded catalog model before it is loaded."""
    destination = model_path(model_dir, name)
    _check_cancel(cancel)
    if not _already_verified(destination, MODELS[name], cancel):
        raise ValueError("The selected catalog model is missing or damaged. Download it again in Models.")
    return destination


def download(model_dir, name, progress=None, cancel=None):
    """Verify the exact release asset before making it available to the app."""
    entry = MODELS[name]
    destination = model_path(model_dir, name)
    _check_cancel(cancel)
    if _already_verified(destination, entry, cancel):
        if progress is not None:
            progress(entry.size, entry.size)
        return destination

    destination.parent.mkdir(parents=True, exist_ok=True)
    _check_url(entry.url)
    context = ssl.create_default_context()
    context.load_verify_locations(cafile=certifi.where())
    opener = build_opener(_VerifiedRedirect(), HTTPSHandler(context=context))
    digest = sha256()
    received = 0
    with tempfile.TemporaryDirectory(prefix=".download-", dir=destination.parent) as temp:
        staged = Path(temp) / entry.filename
        with opener.open(entry.url, timeout=20) as response, staged.open("wb") as handle:
            for chunk in iter(lambda: response.read(CHUNK_BYTES), b""):
                _check_cancel(cancel)
                received += len(chunk)
                if received > entry.size:
                    raise ValueError("The downloaded model exceeded its published size.")
                digest.update(chunk)
                handle.write(chunk)
                if progress is not None:
                    progress(received, entry.size)
        _check_cancel(cancel)
        if received != entry.size or digest.hexdigest() != entry.sha256:
            raise ValueError("The downloaded model did not match its published size and checksum.")
        staged.replace(destination)
    return destination
