#!/usr/bin/env python3
"""WireSense desktop app with local capture and platform-specific inference."""
from __future__ import annotations

import live_capture
import base64
import csv
import importlib
from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
import queue
import re
import secrets
import shutil
import signal
import struct
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
import urllib.request
import urllib.error
import zlib
from collections import Counter
from datetime import datetime
from functools import lru_cache
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

APP_DIR = Path(__file__).resolve().parent
LINUX = sys.platform.startswith("linux")
WINDOWS = sys.platform == "win32"
PORTABLE = LINUX or WINDOWS
if PORTABLE:
    import local_models
    import model_catalog
if LINUX:
    DATA_DIR = Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local/share") / "WireSense"
elif WINDOWS:
    DATA_DIR = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "WireSense"
else:
    DATA_DIR = Path.home() / "Library" / "Application Support" / "WireSense"
LOCAL_MODE = "Built-in GGUF" if PORTABLE else "Built-in MLX"


def resource_path(name: str) -> Path:
    """Find bundled resources in source runs and PyInstaller macOS app bundles."""
    candidates = [APP_DIR / name]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / name)
    # PyInstaller .app resources live in Contents/Resources.
    try:
        contents_dir = Path(sys.executable).resolve().parent.parent
        candidates.append(contents_dir / "Resources" / name)
    except Exception:
        pass
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[0]

HISTORY_FILE = DATA_DIR / "history.json"
LOCAL_FEEDBACK = DATA_DIR / "local_feedback.jsonl"
TOKEN_FILE = DATA_DIR / "server_token.txt"
SERVER_CREDENTIALS = DATA_DIR / "server_credentials.json"
SETTINGS_FILE = DATA_DIR / "desktop_settings.json"
MODEL_DIR = DATA_DIR / "models"
DATA_DIR.mkdir(parents=True, exist_ok=True)
try:
    DATA_DIR.chmod(0o700)
except OSError:
    pass
# Keep mutable server state out of the read-only .app bundle. Adapter paths are
# selected per base model later; never cross-load the legacy 3B adapter.
os.environ.setdefault("CYBERAI_DATA_DIR", str(DATA_DIR / "engine"))

BACKGROUND = "#f4f6fa"
PANEL = "#ffffff"
PANEL2 = "#edf2f8"
HERO = "#10274a"
SIDEBAR = "#eaf0f8"
TEXT = "#182637"
MUTED = "#4e5e74"
ACCENT = "#1467cf"
ACCENT_DARK = "#deebfc"
BORDER = "#d9e2ef"
CONTROL_BORDER = "#c4d0e1"
UI_FONT = "Segoe UI" if WINDOWS else "DejaVu Sans" if LINUX else "Helvetica Neue"
DATA_FONT = "Consolas" if WINDOWS else "DejaVu Sans Mono" if LINUX else "Menlo"
SIDEBAR_WIDTH = 202
DEFAULT_MODEL = "mlx-community/Llama-3.2-3B-Instruct-4bit"
DEFAULT_SERVER = "http://127.0.0.1:8000"
MAX_CAPTURE_BYTES = 25 * 1024 * 1024
MAX_CAPTURE_PACKETS = 250_000
MAX_SERVER_RESPONSE_BYTES = 4 * 1024 * 1024
DEFAULT_TRAINING_MODEL = "mlx-community/Qwen3-1.7B-4bit"
DEFAULT_TRAINING_PYTHON = str(DATA_DIR / "venvs" / "mlx-training" / "bin" / "python")

def rgb(color):
    return tuple(bytes.fromhex(color.lstrip("#")))


def blend(first, second, amount):
    return tuple(round(a + (b - a) * amount) for a, b in zip(first, second))


def png_photo(root, width, height, pixels):
    """Build a small RGBA image for a Tk theme element."""
    def chunk(name, payload):
        return struct.pack(">I", len(payload)) + name + payload + struct.pack(">I", zlib.crc32(name + payload))

    stride = width * 4
    rows = b"".join(b"\0" + pixels[i:i + stride] for i in range(0, len(pixels), stride))
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")
    return tk.PhotoImage(master=root, data=base64.b64encode(png), format="png")


@lru_cache(maxsize=8)
def surface_mask(radius):
    """Cache corner coverage for each size used by the Tk theme."""
    # Tk tiles the center of each image; a larger tile keeps painting inexpensive.
    width, height = 2 * radius + 96, 2 * radius + 48
    mask = []
    for y in range(height):
        dy = max(radius - y - .5, y - height + radius + .5, 0)
        for x in range(width):
            dx = max(radius - x - .5, x - width + radius + .5, 0)
            edge = min(radius - math.hypot(dx, dy), x + .5, y + .5, width - x - .5, height - y - .5)
            coverage = round(255 * max(0, min(1, edge + .5)))
            inside = max(0, min(1, edge - .5))
            mask.append((inside, coverage))
    return width, height, mask


def surface_pixels(radius, fill, border):
    width, height, mask = surface_mask(radius)
    inner_color, edge_color = rgb(fill), rgb(border)
    colors = {pair: bytes((*blend(edge_color, inner_color, pair[0]), pair[1])) for pair in set(mask)}
    return width, height, b"".join(colors[pair] for pair in mask)


def load_json(path: Path, fallback):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, type(fallback)) else fallback
    except Exception:
        return fallback

def save_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    try: path.parent.chmod(0o700)
    except OSError: pass
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        staged = Path(directory) / path.name
        with staged.open("x", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
        staged.chmod(0o600)
        staged.replace(path)

def token_for_server(server_url):
    if SERVER_CREDENTIALS.exists():
        credentials = load_json(SERVER_CREDENTIALS, {})
        token = credentials.get("token")
        if credentials.get("url") == server_url and isinstance(token, str):
            return token
        return ""
    fallback = (Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config") / "WireSense" if LINUX
                else Path.home() / "Library" / "Application Support" / "CyberAI")
    try:
        is_local = urllib.parse.urlsplit(server_url).hostname in {"localhost", "127.0.0.1", "::1"}
    except ValueError:
        is_local = False
    if not is_local:
        return ""
    for candidate in (TOKEN_FILE, fallback / "server_token.txt"):
        try:
            value = candidate.read_text(encoding="utf-8").strip()
            if value:
                return value
        except OSError:
            continue
    return ""

def norm_col(value):
    return re.sub(r"[^a-z0-9]+", "", str(value).lower())

def pick_col(columns, options):
    for option in options:
        index = columns.get(norm_col(option))
        if index is not None:
            return index
    return None

def as_num(value, default=0.0):
    try:
        return float(value)
    except (ValueError, TypeError):
        return default

def parse_flag(value):
    return str(value).strip().lower() in {"1", "true", "yes", "set", "on"}

def summarize_csv(path: Path) -> dict:
    """Stream a bounded Wireshark CSV without retaining every packet row in RAM."""
    max_csv_bytes = 100 * 1024 * 1024
    max_csv_rows = 250_000
    if path.stat().st_size > max_csv_bytes:
        raise ValueError("CSV exceeds the 100 MB desktop import safety limit.")

    with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
        reader = csv.reader(handle)
        headers = next(reader, None)
        if not headers:
            raise ValueError("CSV has no header row.")
        columns = {norm_col(header): index for index, header in enumerate(headers)}
        length_col = pick_col(columns, ["frame.len", "frame_length", "length", "packet_length", "len"])
        if length_col is None:
            raise ValueError("Missing packet length. Export Wireshark CSV with the frame.len field.")
        time_col = pick_col(columns, ["frame.time_epoch", "time_epoch", "timestamp", "epoch time"])
        proto_col = pick_col(columns, ["_ws.col.protocol", "protocol", "frame.protocols"])
        ip_src, ip_dst, ipv6_src, ipv6_dst, tcp_src, tcp_dst, udp_src, udp_dst = (
            columns.get(norm_col(name), -1) for name in
            ("ip.src", "ip.dst", "ipv6.src", "ipv6.dst", "tcp.srcport", "tcp.dstport", "udp.srcport", "udp.dstport")
        )
        src_col = pick_col(columns, ["source", "src"])
        dst_col = pick_col(columns, ["destination", "dst"])
        sport_col = pick_col(columns, ["source port", "srcport"])
        dport_col = pick_col(columns, ["destination port", "dstport"])
        src_col, dst_col, sport_col, dport_col = (
            index if index is not None else -1 for index in (src_col, dst_col, sport_col, dport_col)
        )
        syn_col = pick_col(columns, ["tcp.flags.syn", "syn"])
        ack_col = pick_col(columns, ["tcp.flags.ack", "ack"])
        rst_col = pick_col(columns, ["tcp.flags.reset", "tcp.flags.rst", "rst"])
        flags_col = pick_col(columns, ["tcp.flags", "flags"])
        use_bitmask = flags_col is not None and all(col is None for col in (syn_col, ack_col, rst_col))

        count = total = syn = ack = rst = 0
        first_timestamp = last_timestamp = None
        protocols = Counter()
        flows = set()
        for row in reader:
            if not row:
                continue
            count += 1
            if count > max_csv_rows:
                raise ValueError("CSV exceeds the 250,000-row desktop import safety limit.")
            if len(row) < len(headers):
                row.extend([None] * (len(headers) - len(row)))
            row.append("")  # Absent optional columns use index -1.
            length = as_num(row[length_col], math.nan)
            if not math.isfinite(length) or length < 0 or not length.is_integer():
                raise ValueError(f"CSV row {reader.line_num} has an invalid packet length. Expected a non-negative whole number.")
            packet_size = int(length)
            total += packet_size
            if time_col is not None:
                timestamp = as_num(row[time_col], math.nan)
                if math.isfinite(timestamp):
                    first_timestamp = timestamp if first_timestamp is None else min(first_timestamp, timestamp)
                    last_timestamp = timestamp if last_timestamp is None else max(last_timestamp, timestamp)
            protocol = (row[proto_col] or "Unknown").rsplit(":", 1)[-1].upper() if proto_col is not None else "Unknown"
            protocols[protocol] += 1
            if syn_col is not None:
                syn += parse_flag(row[syn_col])
            if ack_col is not None:
                ack += parse_flag(row[ack_col])
            if rst_col is not None:
                rst += parse_flag(row[rst_col])
            if use_bitmask:
                try:
                    flags = int(row[flags_col], 0)
                    syn += int(bool(flags & 0x02))
                    ack += int(bool(flags & 0x10))
                    rst += int(bool(flags & 0x04))
                except (TypeError, ValueError):
                    pass
            src = row[ip_src] or row[ipv6_src] or row[src_col]
            dst = row[ip_dst] or row[ipv6_dst] or row[dst_col]
            if src and dst:
                transport = protocol
                if protocol == "UDP" or (protocol != "TCP" and (row[udp_src] or row[udp_dst])):
                    transport, sport, dport = "UDP", row[udp_src], row[udp_dst]
                elif protocol == "TCP" or row[tcp_src] or row[tcp_dst]:
                    transport, sport, dport = "TCP", row[tcp_src], row[tcp_dst]
                else:
                    sport, dport = "", ""
                a = (src, sport or row[sport_col] or "")
                b = (dst, dport or row[dport_col] or "")
                flows.add((transport, a, b) if a <= b else (transport, b, a))

    if count == 0:
        raise ValueError("CSV has no packet rows.")
    duration = max(0.0, last_timestamp - first_timestamp) if first_timestamp is not None and last_timestamp is not None else 0.0
    summary = {
        "capture_source": "offline_wireshark_csv",
        "packet_count": count,
        "total_bytes": total,
        "duration_seconds": round(duration, 6),
        "connection_count": len(flows),
        "tcp_syn_count": syn,
        "tcp_ack_count": ack,
        "tcp_rst_count": rst,
        "protocol_counts": dict(protocols),
    }
    if duration > 0:
        summary["packets_per_second"] = round(count / duration, 3)
        summary["bytes_per_second"] = round(total / duration, 3)
    summary["average_packet_size"] = round(total / count, 3)
    return summary


def validate_server_url(url: str) -> str:
    url = url.strip()
    if "\\" in url or any(char.isspace() or ord(char) < 32 for char in url):
        raise ValueError("The server URL contains invalid characters.")
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or not host:
        raise ValueError("Server URL must be a valid http:// or https:// URL.")
    if parsed.username is not None or parsed.query or parsed.fragment:
        raise ValueError("Use a server URL without credentials, a query string, or a fragment.")
    if parsed.port == 0:
        raise ValueError("The server port must be greater than zero.")
    if parsed.scheme == "http" and host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Remote API connections must use HTTPS; plain HTTP is allowed only for localhost.")
    return url.rstrip("/")


class _NoServerRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _read_server_json(request, timeout):
    handlers = [_NoServerRedirect()]
    if request.type == "http":
        handlers.append(urllib.request.ProxyHandler({}))
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(request, timeout=timeout) as response:
            data = response.read(MAX_SERVER_RESPONSE_BYTES + 1)
        if len(data) > MAX_SERVER_RESPONSE_BYTES:
            raise ValueError("The server response exceeds the 4 MiB limit.")
        result = json.loads(data)
        if not isinstance(result, dict):
            raise ValueError("The server response must be a JSON object.")
        return result
    except urllib.error.HTTPError as exc:
        with exc:
            if 300 <= exc.code < 400:
                raise RuntimeError("The server redirected the request. Use its final URL in Settings.") from exc
            detail = exc.read(800).decode("utf-8", "replace")
        raise RuntimeError(f"Server returned HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Could not reach server: {exc.reason}") from exc


def http_json(url, token="", payload=None, timeout=180):
    url = validate_server_url(url)
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["x-api-key"] = token
    req = urllib.request.Request(url, data=data, headers=headers, method="GET" if data is None else "POST")
    return _read_server_json(req, timeout)

def server_analyze_pcap(url, token, path):
    url = validate_server_url(url)
    with path.open("rb") as capture:
        data = capture.read(MAX_CAPTURE_BYTES + 1)
    if len(data) > MAX_CAPTURE_BYTES:
        raise ValueError("PCAP/PCAPNG exceeds the 25 MB upload safety limit.")
    boundary = "WireSense" + secrets.token_hex(24)
    filename = "capture.pcapng" if path.suffix.lower() == ".pcapng" else "capture.pcap"
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode() + data + f"\r\n--{boundary}--\r\n".encode()
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}", "Accept": "application/json"}
    if token:
        headers["x-api-key"] = token
    req = urllib.request.Request(url.rstrip("/") + "/analyze/pcap", data=body, headers=headers, method="POST")
    return _read_server_json(req, 300)

class WireSenseApp:
    def __init__(self, root):
        self.root = root
        root.title("WireSense")
        root.geometry("1120x756")
        root.minsize(900, 620)
        root.configure(bg=BACKGROUND)
        self.settings = load_json(SETTINGS_FILE, {})
        if PORTABLE:
            self.settings["mode"] = LOCAL_MODE
        self.mode_var = tk.StringVar(root, self.settings.get("mode", LOCAL_MODE))
        server_url = self.settings.get("server_url", DEFAULT_SERVER)
        self.server_url_var = tk.StringVar(root, server_url)
        self.server_token = "" if PORTABLE else token_for_server(server_url)
        self.token_var = tk.StringVar(root, self.server_token)
        self.session_model_id = self.settings.get("model_id", DEFAULT_MODEL)
        if PORTABLE:
            self.session_model_id = self.settings.get("gguf_model", model_catalog.DEFAULT_MODEL)
            backend = self.settings.get("gguf_backend", "Auto")
            self.gguf_backend_var = tk.StringVar(root, backend if backend in local_models.BACKENDS else "Auto")
            self.model_download_stop = threading.Event()
            self.model_inference_stop = threading.Event()
        self.model_id_var = tk.StringVar(root, self.session_model_id)
        self.threat_model_var = tk.StringVar(root, self.settings.get("threat_model_id", self.settings.get("model_id", DEFAULT_TRAINING_MODEL)))
        self.training_python_var = tk.StringVar(root, self.settings.get("training_python", DEFAULT_TRAINING_PYTHON))
        self.auto_train_after_scrape_var = tk.BooleanVar(root, not PORTABLE and bool(self.settings.get("auto_train_approved_intel", False)))
        self.history = load_json(HISTORY_FILE, [])
        self.history_dirty = True
        self.welcome_open = not self.settings.get("welcome_seen", False)
        self.last_result = None
        self.current_file = None
        self.events = queue.Queue()
        self.event_poll = None
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="WireSense-MLX")
        self.local_engine = None
        self.analysis_running = False
        self.current_training_kind = ""
        self.background_io = ThreadPoolExecutor(max_workers=2, thread_name_prefix="WireSense-IO")
        self.feedback_pending = False
        root.protocol("WM_DELETE_WINDOW", self._close)
        if sys.platform == "darwin":
            root.createcommand("tk::mac::Quit", self._close)
        self._style()
        self._build()
        root.after(100, self._install_native_shell)

    def _style(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        self._surface_images = {}
        style.configure(".", font=(UI_FONT, -13), foreground=TEXT, background=BACKGROUND)
        for name, color in (("TFrame", BACKGROUND), ("PanelContent.TFrame", PANEL),
                            ("HeroContent.TFrame", HERO), ("Sidebar.TFrame", SIDEBAR)):
            style.configure(name, background=color)
        for name, radius, fill, border in (
            ("Panel.TFrame", 14, PANEL, BORDER),
            ("Hero.TFrame", 21, HERO, HERO),
        ):
            element = name + ".surface"
            style.configure(name, background=BACKGROUND)
            style.element_create(element, "image", self._surface_image(radius, fill, border),
                                 border=radius, width=1, height=1, sticky="nsew")
            style.layout(name, [(element, {"sticky": "nsew", "children": [
                ("Frame.padding", {"sticky": "nsew"}),
            ]})])
        for name, surface, color, size, weight in (
            ("TLabel", BACKGROUND, TEXT, 13, "normal"),
            ("Muted.TLabel", BACKGROUND, MUTED, 13, "normal"),
            ("Section.TLabel", BACKGROUND, TEXT, 17, "bold"),
            ("PageTitle.TLabel", BACKGROUND, TEXT, 29, "bold"),
            ("Brand.TLabel", SIDEBAR, TEXT, 17, "bold"),
            ("SidebarNote.TLabel", SIDEBAR, MUTED, 12, "bold"),
            ("FieldLabel.TLabel", PANEL, TEXT, 13, "normal"),
            ("Heading.TLabel", PANEL, TEXT, 15, "bold"),
            ("Metric.TLabel", PANEL, TEXT, 24, "bold"),
            ("PanelNote.TLabel", PANEL, MUTED, 13, "normal"),
            ("HeroTitle.TLabel", HERO, "#ffffff", 40, "bold"),
            ("HeroNote.TLabel", HERO, "#d2e1f6", 15, "normal"),
        ):
            style.configure(name, background=surface, foreground=color, font=(UI_FONT, -size, weight))
        for name, fills, foreground, background, border in (
            ("TButton", (PANEL, "#edf4fd", "#dceafa", "#eef1f5"), TEXT, BACKGROUND, CONTROL_BORDER),
            ("Accent.TButton", (ACCENT, "#115ebc", "#06418c", "#e4eaf4"), "#ffffff", BACKGROUND, ACCENT),
            ("Nav.TButton", (SIDEBAR, "#e3ecf8", "#d8e7fb", SIDEBAR), TEXT, SIDEBAR, SIDEBAR),
            ("NavActive.TButton", (ACCENT_DARK, "#d2e5fd", "#c3dcf9", SIDEBAR), "#084d9e", SIDEBAR, ACCENT_DARK),
            ("HeroAction.TButton", ("#d2eaff", "#ffffff", "#b6d9f9", "#dbe8f5"), "#0c2f56", HERO, "#d2eaff"),
            ("HeroQuiet.TButton", (HERO, "#1b3b65", "#254c79", HERO), "#e7f1ff", HERO, "#49658b"),
        ):
            self._precision_button(style, name, fills, foreground, background, border)
            if name in {"TButton", "Accent.TButton"}:
                variant = f"Panel.{name}"
                style.layout(variant, style.layout(name))
                style.configure(variant, background=PANEL)
        style.configure("TEntry", fieldbackground=PANEL, foreground=TEXT, insertcolor=TEXT,
                        padding=7, bordercolor=CONTROL_BORDER, lightcolor=CONTROL_BORDER, darkcolor=CONTROL_BORDER)
        style.map("TEntry", bordercolor=[("focus", ACCENT)])
        style.configure("TCombobox", fieldbackground=PANEL2, foreground=TEXT, padding=6,
                        bordercolor=CONTROL_BORDER, lightcolor=CONTROL_BORDER, darkcolor=CONTROL_BORDER,
                        arrowcolor=MUTED)
        style.map("TCombobox", bordercolor=[("focus", ACCENT)], fieldbackground=[("readonly", PANEL2)],
                  foreground=[("readonly", TEXT)])
        self.root.option_add("*TCombobox*Listbox.background", PANEL)
        self.root.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.root.option_add("*TCombobox*Listbox.selectBackground", ACCENT_DARK)
        self.root.option_add("*TCombobox*Listbox.selectForeground", TEXT)
        for name in ("TCheckbutton", "TRadiobutton"):
            style.configure(name, background=PANEL, foreground=TEXT)
            style.map(name, background=[("active", PANEL2)])
        style.configure("Treeview", background=PANEL, fieldbackground=PANEL, foreground=TEXT,
                        rowheight=33, font=(UI_FONT, -13), borderwidth=0)
        style.configure("Treeview.Heading", background=PANEL2, foreground=MUTED,
                        font=(UI_FONT, -12, "bold"), padding=8, relief="flat")
        style.map("Treeview", background=[("selected", ACCENT_DARK)], foreground=[("selected", TEXT)])
        style.element_create("WireSense.Vertical.Scrollbar.thumb", "image",
                             self._surface_image(3, "#bdc9d9", "#bdc9d9"),
                             border=3, width=7, height=14, sticky="ns")
        style.layout("Vertical.TScrollbar", [
            ("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
                ("WireSense.Vertical.Scrollbar.thumb", {"expand": 1, "sticky": "ns"}),
            ]}),
        ])
        style.configure("Vertical.TScrollbar", troughcolor=BACKGROUND, bordercolor=BACKGROUND)
        style.configure("TProgressbar", troughcolor=ACCENT_DARK, background=ACCENT,
                        bordercolor=ACCENT_DARK, lightcolor=ACCENT, darkcolor=ACCENT)
        style.configure("TSeparator", background=BORDER)

    def _surface_image(self, radius, fill, border):
        key = (radius, fill, border)
        if key not in self._surface_images:
            width, height, pixels = surface_pixels(*key)
            self._surface_images[key] = png_photo(self.root, width, height, pixels)
        return self._surface_images[key]

    def _precision_button(self, style, name, fills, foreground, background, border):
        base, hover, pressed, disabled = fills
        normal = self._surface_image(8, base, border)
        active = self._surface_image(8, hover, border)
        down = self._surface_image(8, pressed, border)
        focus_ring = "#bceaff" if background == HERO else ACCENT
        focused = self._surface_image(8, base, focus_ring)
        inactive = self._surface_image(8, disabled, BORDER)
        element = name + ".surface"
        style.element_create(element, "image", normal, ("disabled", inactive), ("pressed", down),
                             ("focus", focused), ("active", active), border=8, width=1, height=1, sticky="nsew")
        style.configure(name, foreground=foreground, background=background, padding=(13, 7),
                        anchor="w" if name.startswith("Nav") else "center",
                        font=(UI_FONT, -13, "bold" if name in {"Accent.TButton", "NavActive.TButton", "HeroAction.TButton"} else "normal"))
        style.map(name, foreground=[("disabled", "#6b778b")])
        style.layout(name, [(element, {"sticky": "nsew", "children": [
            ("Button.padding", {"sticky": "nsew", "children": [
                ("Button.label", {"sticky": "nsew"}),
            ]}),
        ]})])

    def _scroll_page(self, parent, show_scrollbar=True):
        viewport = ttk.Frame(parent)
        canvas = tk.Canvas(viewport, background=BACKGROUND, highlightthickness=0, yscrollincrement=16)
        if show_scrollbar:
            scrollbar = ttk.Scrollbar(viewport, orient="vertical", command=canvas.yview)
            scrollbar.pack(side="right", fill="y")
            canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        page = ttk.Frame(canvas, padding=(26, 20, 18 if show_scrollbar else 26, 16))
        item = canvas.create_window(0, 0, window=page, anchor="nw")
        self.page_viewports[page] = viewport
        viewport.canvas = canvas
        page.bind("<Configure>", lambda event: canvas.configure(scrollregion=canvas.bbox(item)))
        canvas.bind("<Configure>", lambda event: self._fit_page(page, canvas, item, event.width))
        return page

    def _fit_page(self, page, canvas, item, width):
        canvas.itemconfigure(item, width=width)
        pending = [page]
        while pending:
            widget = pending.pop()
            pending.extend(widget.winfo_children())
            if isinstance(widget, ttk.Label):
                current = int(widget.cget("wraplength") or 0)
                original = getattr(widget, "_original_wraplength", current)
                if original > 0:
                    widget._original_wraplength = original
                    fitted = min(original, max(140, width - 104))
                    if fitted != current:
                        widget.configure(wraplength=fitted)

    def _scroll_under_pointer(self, event):
        viewport = self.page_viewports.get(self.pages.get(self.current_page))
        widget = event.widget
        if viewport is None or isinstance(widget, (tk.Text, ttk.Treeview, ttk.Combobox)):
            return
        while widget is not None:
            if widget == viewport:
                delta = -event.delta if sys.platform == "darwin" else -int(event.delta / 120)
                if LINUX and event.num in (4, 5):
                    delta = -3 if event.num == 4 else 3
                viewport.canvas.yview_scroll(delta, "units")
                return "break"
            widget = getattr(widget, "master", None)

    def _build(self):
        sidebar_slot = ttk.Frame(self.root, width=SIDEBAR_WIDTH, style="Sidebar.TFrame")
        sidebar_slot.pack(side="left", fill="y")
        sidebar_slot.pack_propagate(False)
        sidebar = self.tk_sidebar = ttk.Frame(sidebar_slot, style="Sidebar.TFrame", padding=(12, 24, 8, 16))
        sidebar.pack(fill="both", expand=True)
        ttk.Label(sidebar, text="WireSense", style="Brand.TLabel").pack(anchor="w", padx=9, pady=(0, 22))
        self.mode_badge = ttk.Label(sidebar, text=self._mode_label(), style="SidebarNote.TLabel")
        self.mode_badge.pack(side="bottom", anchor="w", padx=10)
        ttk.Label(sidebar, text="Analysis mode", style="SidebarNote.TLabel").pack(side="bottom", anchor="w", padx=10, pady=(0, 4))

        workspace = ttk.Frame(self.root)
        workspace.pack(side="left", fill="both", expand=True)
        self.status = tk.StringVar(value="Ready")
        footer = ttk.Frame(workspace, padding=(28, 7))
        footer.pack(side="bottom", fill="x")
        tk.Frame(workspace, bg=BORDER, height=1).pack(side="bottom", fill="x", padx=26)
        indicator = tk.Canvas(footer, width=12, height=12, bg=BACKGROUND, highlightthickness=0)
        indicator.create_oval(2, 2, 9, 9, fill=ACCENT, outline="")
        indicator.pack(side="left", padx=(0, 7))
        ttk.Label(footer, textvariable=self.status, style="Muted.TLabel").pack(side="left")

        self.content = ttk.Frame(workspace)
        self.content.pack(fill="both", expand=True)
        self.page_viewports = {}
        self.pages = {}
        self.page_builders = {
            "Overview": ("dashboard", self._build_dashboard),
            "Analyze": ("analyze_tab", self._build_analyze),
            "History": ("history_tab", self._build_history),
            "Live Capture": ("live_tab", self._build_live),
            "Models": ("models_tab", self._build_models),
            "Training": ("training_tab", self._build_training),
            "Settings": ("settings_tab", self._build_settings),
        }
        self.nav_buttons = {}
        for index, name in enumerate(self.page_builders):
            if index in (0, 4):
                ttk.Label(sidebar, text="Workspace" if index == 0 else "Configuration", style="SidebarNote.TLabel").pack(
                    anchor="w", padx=10, pady=(0 if index == 0 else 20, 5))
            button = ttk.Button(sidebar, text=name, style="Nav.TButton", command=lambda page=name: self._show_page(page))
            button.pack(fill="x", pady=2)
            self.nav_buttons[name] = button
            modifier = "Command" if sys.platform == "darwin" else "Control"
            self.root.bind(f"<{modifier}-{index + 1}>", lambda event, page=name: self._show_page(page))
        self.root.bind(f"<{modifier}-o>", lambda event: self.choose_file())
        if LINUX:
            for button in (4, 5):
                self.root.bind(f"<Button-{button}>", self._scroll_under_pointer, add="+")
        self.root.bind("<MouseWheel>", self._scroll_under_pointer, add="+")
        self._show_page("Overview")

    def _mode_label(self):
        if PORTABLE:
            return "On this computer"
        return "FastAPI server" if self.settings.get("mode") == "FastAPI Server" else "On this Mac"

    def _install_native_shell(self):
        if sys.platform != "darwin":
            return
        import ctypes
        library_path = resource_path("libWireSenseShell.dylib")
        if not library_path.is_file():
            library_path = APP_DIR / ".build-shell" / library_path.name
        if not library_path.is_file():
            return
        try:
            library = ctypes.CDLL(str(library_path))
            callback_type = ctypes.CFUNCTYPE(None, ctypes.c_int32)
            page_names = tuple(self.page_builders)

            def navigate(index):
                if 0 <= index < len(page_names):
                    self.root.after_idle(self._show_page, page_names[index])

            callback = callback_type(navigate)
            library.wiresense_install_sidebar.argtypes = [callback_type, ctypes.c_int32]
            library.wiresense_install_sidebar.restype = ctypes.c_void_p
            library.wiresense_update_sidebar.argtypes = [ctypes.c_void_p, ctypes.c_int32, ctypes.c_char_p]
            library.wiresense_update_sidebar.restype = None
            handle = library.wiresense_install_sidebar(callback, SIDEBAR_WIDTH)
        except (OSError, AttributeError):
            return
        if handle:
            self.native_shell = library, callback, handle
            self.tk_sidebar.pack_forget()
            self._sync_native_shell()

    def _sync_native_shell(self):
        self.mode_badge.configure(text=self._mode_label())
        if hasattr(self, "native_shell"):
            library, _, handle = self.native_shell
            index = tuple(self.page_builders).index(self.current_page)
            library.wiresense_update_sidebar(handle, index, self._mode_label().encode())

    def _show_page(self, name):
        previous = getattr(self, "current_page", None)
        if previous == name:
            return
        if name != "Overview" and self.welcome_open:
            self._dismiss_welcome()
        if name not in self.pages:
            attribute, builder = self.page_builders[name]
            if name in {"Overview", "Models", "Training", "Settings"}:
                page = self._scroll_page(self.content, show_scrollbar=name != "Overview")
            else:
                page = ttk.Frame(self.content, padding=(26, 20, 26, 13))
            self.pages[name] = page
            setattr(self, attribute, page)
            builder()
        if previous is not None:
            old_page = self.pages[previous]
            self.page_viewports.get(old_page, old_page).pack_forget()
            self.nav_buttons[previous].configure(style="Nav.TButton")
        page = self.pages[name]
        self.page_viewports.get(page, page).pack(fill="both", expand=True)
        self.nav_buttons[name].configure(style="NavActive.TButton")
        self.current_page = name
        self._sync_native_shell()
        if name == "History" and self.history_dirty:
            self._load_history()
        if name == "Training" and not getattr(self, "_training_counts_loaded", False):
            self._training_counts_loaded = True
            self.root.after_idle(self.refresh_training_counts)

    def _page_heading(self, parent, title, description=None, action=None):
        heading = ttk.Frame(parent)
        heading.pack(fill="x", pady=(0, 18))
        if action:
            text, command = action
            ttk.Button(heading, text=text, command=command).pack(side="right", pady=(3, 0))
        ttk.Label(heading, text=title, style="PageTitle.TLabel").pack(anchor="w")
        if description:
            ttk.Label(heading, text=description, style="Muted.TLabel").pack(anchor="w", pady=(4, 0))

    def _metric(self, parent, title, value):
        frame = ttk.Frame(parent, style="Panel.TFrame", padding=16)
        ttk.Label(frame, text=title, style="PanelNote.TLabel").pack(anchor="w")
        label = ttk.Label(frame, text=value, style="Metric.TLabel")
        label.pack(anchor="w", pady=(7, 0))
        return frame, label

    def _build_dashboard(self):
        self.overview_intro = ttk.Frame(self.dashboard)
        self.overview_results = ttk.Frame(self.dashboard)
        self._page_heading(self.overview_results, "Overview", "Your latest capture analysis.",
                           ("Choose capture…", self.choose_file))

        panel = ttk.Frame(self.overview_results, style="Panel.TFrame", padding=22)
        panel.pack(fill="x")
        ttk.Label(panel, text="Latest analysis", style="PanelNote.TLabel").pack(anchor="w", pady=(0, 6))
        self.overview_file = ttk.Label(panel, style="Heading.TLabel", font=(UI_FONT, -22, "bold"))
        self.overview_file.pack(anchor="w")
        self.overview_metadata = ttk.Label(panel, style="PanelNote.TLabel")
        self.overview_metadata.pack(anchor="w", pady=(5, 0))

        metrics = ttk.Frame(self.overview_results)
        metrics.pack(fill="x", pady=12)
        self.overview_metrics = {}
        for index, label in enumerate(("Packets", "Bytes", "Estimated flows", "Saved analyses")):
            card, value = self._metric(metrics, label, "0")
            card.grid(row=0, column=index, sticky="nsew", padx=(0, 10 if index < 3 else 0))
            metrics.columnconfigure(index, weight=1, uniform="metric")
            self.overview_metrics[label] = value

        explanation = ttk.Frame(self.overview_results, style="Panel.TFrame", padding=20)
        explanation.pack(fill="both", expand=True)
        ttk.Label(explanation, text="Model explanation", style="Heading.TLabel").pack(anchor="w", pady=(0, 10))
        text_area = ttk.Frame(explanation, style="PanelContent.TFrame")
        text_area.pack(fill="both", expand=True)
        self.latest_text = tk.Text(text_area, height=7, font=(UI_FONT, -14), bg=PANEL, fg=TEXT,
                                   relief="flat", highlightthickness=0, borderwidth=0, wrap="word",
                                   spacing3=5, state="disabled")
        scrollbar = ttk.Scrollbar(text_area, orient="vertical", command=self.latest_text.yview)
        scrollbar.pack(side="right", fill="y")
        self.latest_text.pack(side="left", fill="both", expand=True)
        self.latest_text.configure(yscrollcommand=scrollbar.set)
        if self.history:
            self._update_overview(self.history[0])
        if self.welcome_open or not self.history:
            self._render_intro()

    def _render_intro(self):
        self.overview_results.pack_forget()
        for child in self.overview_intro.winfo_children():
            child.destroy()
        welcome = self.welcome_open
        self._page_heading(self.overview_intro, "Welcome" if welcome else "Overview")
        hero = ttk.Frame(self.overview_intro, style="Hero.TFrame", padding=(28, 20, 9, 20))
        hero.pack(fill="x")
        story = ttk.Frame(hero, style="HeroContent.TFrame")
        story.pack(side="left", anchor="w", pady=12)
        art = tk.Canvas(hero, height=224, width=1, bg=HERO, highlightthickness=0, borderwidth=0)
        art.pack(side="left", fill="both", expand=True, padx=(4, 0))
        art.bind("<Configure>", self._draw_signal)
        ttk.Label(story, text="Meet WireSense." if welcome else "See your traffic\nmore clearly.",
                  style="HeroTitle.TLabel").pack(anchor="w")
        message = ("Import a Wireshark capture, see how traffic is distributed, and review the model’s findings."
                   if welcome else "Open a Wireshark CSV, PCAP, or PCAPNG to get a traffic summary and a model explanation.")
        ttk.Label(story, text=message, wraplength=290, style="HeroNote.TLabel").pack(anchor="w", pady=(10, 22))
        actions = ttk.Frame(story, style="HeroContent.TFrame")
        actions.pack(anchor="w")
        ttk.Button(actions, text="Choose capture…", style="HeroAction.TButton", command=self.choose_file).pack(side="left")
        if welcome:
            ttk.Button(actions, text="Skip for now", style="HeroQuiet.TButton",
                       command=self._dismiss_welcome).pack(side="left", padx=(9, 0))

        ttk.Label(self.overview_intro, text="How it works" if welcome else "Capture workspace",
                  style="Section.TLabel").pack(anchor="w", pady=(22, 9))
        row = ttk.Frame(self.overview_intro)
        row.pack(fill="x")
        cards = (
            ("Import a capture", "Open a saved CSV, PCAP, or PCAPNG file.", None),
            ("Review the traffic", "Inspect totals, protocols, and the model’s findings.", None),
            ("Revisit an analysis", "Find previous captures and results in History.", None),
        ) if welcome else (
            ("Analysis history", "Previous capture summaries and results appear here.", ("Open History", "History")),
            ("Analysis mode", self._mode_label() + " · Change where your model runs in Settings.", ("Open Settings", "Settings")),
        )
        for index, (title, note, action) in enumerate(cards):
            card = ttk.Frame(row, style="Panel.TFrame", padding=(15, 13))
            card.grid(row=0, column=index, sticky="nsew", padx=(0, 10 if index < len(cards) - 1 else 0))
            row.columnconfigure(index, weight=1, uniform="intro")
            ttk.Label(card, text=title, style="Heading.TLabel").pack(anchor="w")
            ttk.Label(card, text=note, style="PanelNote.TLabel", wraplength=165 if welcome else 250).pack(anchor="w", pady=(5, 0))
            if action:
                title, page_name = action
                ttk.Button(card, text=title, style="Panel.TButton",
                           command=lambda name=page_name: self._show_page(name)).pack(anchor="w", pady=(10, 0))
        self.overview_intro.pack(fill="both", expand=True)

    def _draw_signal(self, event):
        canvas, width, height = event.widget, event.width, event.height
        if width < 60:
            canvas.delete("all")
            return
        canvas.delete("all")
        for fraction in (.22, .40, .58, .76):
            y = height * fraction
            canvas.create_line(width * .04, y, width * .96, y, fill="#213e65")
        for fraction in (.16, .32, .48, .64, .80, .96):
            x = width * fraction
            canvas.create_line(x, height * .15, x, height * .83, fill="#213e65")
        for layer in range(9):
            points = []
            for step in range(65):
                t = step / 64
                envelope = math.exp(-((t - .60) / .30) ** 2)
                y = .49 + (layer - 4) * .026 + math.sin(t * 17 - layer * .24) * envelope * (.15 + layer * .015)
                points.extend((width * (.04 + .92 * t), height * y))
            color = ("#32588d", "#3e6ca7", "#467fc0", "#4795d7", "#bceaff",
                     "#62bff1", "#478dd3", "#3a74b6", "#385f96")[layer]
            canvas.create_line(points, fill=color, width=2 if layer == 4 else 1, smooth=True)
            if layer == 4:
                for step in (19, 37, 52):
                    x, y = points[step * 2: step * 2 + 2]
                    canvas.create_oval(x - 7, y - 7, x + 7, y + 7, outline="#6599cf")
                    canvas.create_oval(x - 3, y - 3, x + 3, y + 3, fill="#e5f7ff", outline="")

    def _dismiss_welcome(self):
        self.welcome_open = False
        if not self.settings.get("welcome_seen"):
            self.settings["welcome_seen"] = True
            try:
                save_json(SETTINGS_FILE, self.settings)
            except OSError:
                self.status.set("Could not save the welcome preference")
        self._show_overview_content()

    def _open_welcome(self):
        self._show_page("Overview")
        self.welcome_open = True
        self._render_intro()

    def _show_overview_content(self):
        if self.welcome_open:
            return
        if self.history:
            self.overview_intro.pack_forget()
            self.overview_results.pack(fill="both", expand=True)
        else:
            self._render_intro()

    def _update_overview(self, record):
        summary = record.get("summary", {})
        result = record.get("result", {})
        self.overview_file.configure(text=record.get("file", "Capture"), wraplength=565)
        verdict = result.get("attack_type", "Needs review")
        severity = result.get("severity", "Unknown")
        review = " · Review recommended" if result.get("needs_review") or result.get("traffic_anomaly") else ""
        self.overview_metadata.configure(text=f"{verdict} · Severity {severity}{review}")
        metrics = {
            "Packets": summary.get("packet_count", 0),
            "Bytes": summary.get("total_bytes", 0),
            "Estimated flows": summary.get("connection_count", 0),
            "Saved analyses": len(self.history),
        }
        for label, value in metrics.items():
            self.overview_metrics[label].configure(text=f"{value:,}" if isinstance(value, int) else str(value))
        self.latest_text.configure(state="normal")
        self.latest_text.delete("1.0", "end")
        self.latest_text.insert("1.0", result.get("explanation") or "No model explanation was returned.")
        self.latest_text.configure(state="disabled")
        self._show_overview_content()

    def _build_live(self):
        self._page_heading(self.live_tab, "Live Capture", "Monitor a local interface. Captures stay on this device until you export or analyze them.")
        panel = ttk.Frame(self.live_tab, style="Panel.TFrame", padding=14)
        panel.pack(fill="x")
        self.live_start = ttk.Button(panel, text="Start capture", style="Panel.Accent.TButton", command=self._toggle_capture)
        self.live_start.pack(side="right")
        self.refresh_devices = ttk.Button(panel, text="Refresh", style="Panel.TButton", command=self._find_devices)
        self.refresh_devices.pack(side="right", padx=8)
        self.device = ttk.Combobox(panel, state="readonly", width=20)
        self.device.pack(side="left", expand=True, fill="x")
        self.live_note = ttk.Label(self.live_tab, style="Muted.TLabel", wraplength=610)
        self.live_note.pack(anchor="w", pady=(8, 14))
        row = ttk.Frame(self.live_tab)
        row.pack(fill="x")
        self.live_values = []
        for i, title in enumerate(("Packets", "Traffic", "Elapsed")):
            card, label = self._metric(row, title, "—")
            card.grid(row=0, column=i, sticky="ew", padx=(0 if not i else 10, 0))
            row.columnconfigure(i, weight=1, uniform="live")
            self.live_values.append(label)
        actions = self.live_actions = ttk.Frame(self.live_tab)
        for title, command in (("Analyze…", self._review_capture), ("Save as…", self._save_capture),
                               ("Open in Wireshark", self._open_capture)):
            ttk.Button(actions, text=title, command=command).pack(side="left", padx=(0, 9))
        graph = self.graph_panel = ttk.Frame(self.live_tab, style="Hero.TFrame", padding=20)
        graph.pack(fill="both", expand=True, pady=(12, 0))
        ttk.Label(graph, text="Packets per second", style="HeroNote.TLabel").pack(anchor="w")
        self.live_chart = tk.Canvas(graph, background=HERO, height=90, highlightthickness=0)
        self.live_chart.pack(fill="both", expand=True, pady=10)
        self.live_chart.bind("<Configure>", self._draw_rates)
        self.live_mix = ttk.Label(graph, text="Waiting for traffic", style="HeroNote.TLabel")
        self.live_mix.pack(anchor="w")
        self.rates = []
        self.capture = None
        self._find_devices()

    def _find_devices(self):
        self.live_start.configure(state="disabled")
        self.refresh_devices.configure(state="disabled")
        self.device.set("")
        self.device.configure(values=(), state="disabled")
        self.live_note.configure(text="Checking interfaces…")
        future = self.background_io.submit(live_capture.interfaces)

        def ready():
            if not future.done():
                self.root.after(100, ready)
                return
            self.refresh_devices.configure(state="normal")
            try:
                self.devices = future.result()
                self.device.configure(values=list(self.devices), state="readonly")
                self.device.current(0)
                self.live_start.configure(state="normal")
                self.live_note.configure(text="Stops at 15 minutes, 24 MB, or 250,000 packets.")
            except Exception as exc:
                self.live_note.configure(text=str(exc))
        ready()

    def _toggle_capture(self):
        if self.capture and not self.capture_finalized:
            self.capture.stop.set()
            self.live_start.configure(state="disabled", text="Stopping…")
            return
        if self.capture and self.capture.path:
            if self.analysis_running:
                self.live_note.configure(text="Wait for analysis to finish before replacing the capture.")
                return
            if not self.capture_saved and not messagebox.askokcancel("Start another capture?", "This replaces the unsaved session."):
                return
            if self.current_file == self.capture.path:
                self.current_file = None
                self.file_label.configure(text="CSV, PCAP, or PCAPNG")
                self.analyze_button.configure(state="disabled")
            self.capture.storage.cleanup()
        self.live_actions.pack_forget()
        self.capture_saved = False
        self.rates.clear()
        self._draw_rates()
        self.last_sample = (time.monotonic(), 0, 0)
        self.capture = live_capture.Capture()
        self.capture_finalized = False
        self.device.configure(state="disabled")
        self.refresh_devices.configure(state="disabled")
        self.live_start.configure(text="Stop capture", style="Panel.TButton")
        self.status.set("Starting capture…")
        self.capture.start(self.devices[self.device.get()])
        self._sample_capture()

    def _sample_capture(self):
        session = self.capture
        active = session.thread.is_alive()
        now = session.finished or time.monotonic()
        count, total, mix = session.stats
        last, packets, size = self.last_sample
        interval = max(.001, now - last)
        elapsed = int(max(0, now - (session.started or now)))
        if interval >= .45 or not active:
            self.rates = (self.rates + [(count - packets) / interval])[-120:]
            self.last_sample = (now, count, total)
            self._draw_rates()
        rate = (total - size) * 8 / interval
        speed = f"{rate / 1e6:.2f} Mbps" if rate >= 1e6 else f"{rate / 1000:.1f} kbps"
        values = (f"{count:,}", speed if active else f"{total / 1e6:.2f} MB total", f"{elapsed // 60:02}:{elapsed % 60:02}")
        for label, value in zip(self.live_values, values):
            label.configure(text=value)
        self.live_mix.configure(text="    ·    ".join(f"{key}  {value:,}" for key, value in sorted(mix.items())) or "No packets yet")
        if active:
            self.live_note.configure(text="Recording locally · 15 min / 24 MB / 250,000 packets" if session.started else "Opening interface…")
            if session.started:
                self.status.set(f"Recording on {self.device.get()} · {count:,} packets")
            self.root.after(500, self._sample_capture)
            return
        self.capture_finalized = True
        self.live_start.configure(text="Start capture", style="Panel.Accent.TButton", state="normal")
        self.device.configure(state="readonly")
        self.refresh_devices.configure(state="normal")
        if session.path:
            self.live_actions.pack(side="bottom", fill="x", pady=(12, 0), before=self.graph_panel)
        message = session.error or getattr(session, "warning", "") or ("Capture complete · Save a copy before closing WireSense." if session.path else "Stopped · No packets captured.")
        self.live_note.configure(text=message)
        self.status.set("Capture failed" if session.error else "Capture stopped")

    def _draw_rates(self, event=None):
        graph = self.live_chart
        graph.delete("all")
        width, height = graph.winfo_width(), graph.winfo_height()
        peak = max([1, *self.rates])
        for y in (.25, .5, .75, 1):
            graph.create_line(0, y * (height - 2), width, y * (height - 2), fill="#28466d")
        if self.rates:
            span = max(10, len(self.rates) - 1)
            points = [(width * i / span, height - 2 - rate / peak * (height - 26))
                      for i, rate in enumerate(self.rates)]
            if len(points) > 1:
                graph.create_line(points, fill="#91dbff", width=2)
            x, y = points[-1]
            graph.create_oval(x - 3, y - 3, x + 3, y + 3, fill="#bceaff", outline="")
            graph.create_text(0, 0, text=f"Peak  {max(self.rates):,.0f} pkt/s", anchor="nw", fill="#d2e1f6", font=(UI_FONT, -12))

    def _review_capture(self):
        if self.analysis_running:
            messagebox.showinfo("Analysis in progress", "Wait for the current analysis to finish.")
            return
        self._select_file(self.capture.path)
        self.analyze()

    def _save_capture(self):
        path = filedialog.asksaveasfilename(initialfile=self.capture.path.name, defaultextension=".pcap",
                                            filetypes=[("Packet capture", "*.pcap")])
        if path:
            try:
                with tempfile.TemporaryDirectory(dir=Path(path).parent) as staging:
                    output = Path(staging) / "capture.pcap"
                    shutil.copyfile(self.capture.path, output)
                    output.chmod(0o600)
                    output.replace(path)
                self.capture_saved = True
                self.live_note.configure(text="Saved " + Path(path).name)
            except OSError as exc:
                messagebox.showerror("Could not save capture", str(exc))

    def _open_capture(self):
        import subprocess
        if PORTABLE:
            executable = live_capture.tool("wireshark")
            if not executable:
                messagebox.showerror("Could not open Wireshark", "Install Wireshark to open the saved capture.")
                return
            command = [executable]
        else:
            command = ["/usr/bin/open", "-a", "Wireshark"]
        try:
            subprocess.Popen([*command, str(self.capture.path)])
        except OSError as exc:
            messagebox.showerror("Could not open Wireshark", str(exc))

    def _close(self):
        session = getattr(self, "capture", None)
        if session and session.thread.is_alive():
            session.stop.set()
            self.root.after(100, self._close)
            return
        if session and session.path and not self.capture_saved:
            if not messagebox.askokcancel("Discard unsaved capture?", "Quit and discard the current capture?"):
                self._show_page("Live Capture")
                return
        if PORTABLE:
            self.model_download_stop.set()
            self.model_inference_stop.set()
        self.root.destroy()

    def _build_analyze(self):
        self._page_heading(self.analyze_tab, "Analyze", "Inspect a saved Wireshark capture.")
        action = ttk.Frame(self.analyze_tab, style="Panel.TFrame", padding=(14, 12))
        action.pack(fill="x")
        ttk.Button(action, text="Choose capture…", style="Panel.TButton", command=self.choose_file).pack(side="left")
        self.file_label = ttk.Label(action, text="CSV, PCAP, or PCAPNG", style="PanelNote.TLabel", wraplength=360)
        self.analyze_button = ttk.Button(action, text="Analyze capture", style="Panel.Accent.TButton",
                                         command=self.analyze, state="disabled")
        self.analyze_button.pack(side="right")
        self.file_label.pack(side="left", padx=12, fill="x", expand=True)
        self.progress = ttk.Progressbar(self.analyze_tab, mode="indeterminate")

        result_panel = self.result_panel = ttk.Frame(self.analyze_tab, style="Panel.TFrame", padding=(18, 12))
        result_panel.pack(fill="both", expand=True, pady=(12, 0))
        ttk.Label(result_panel, text="Analysis result", style="Heading.TLabel").pack(anchor="w", pady=(0, 8))
        text_area = ttk.Frame(result_panel, style="PanelContent.TFrame")
        text_area.pack(fill="both", expand=True)
        self.result_text = tk.Text(text_area, height=4, font=(UI_FONT, -14), bg=PANEL, fg=TEXT,
                                   relief="flat", highlightthickness=0, borderwidth=0, padx=1, pady=3,
                                   spacing1=2, spacing3=3, wrap="word")
        self.result_text.tag_configure("section", font=(UI_FONT, -14, "bold"), foreground=TEXT)
        self.result_text.tag_configure("note", foreground=MUTED)
        scrollbar = ttk.Scrollbar(text_area, orient="vertical", command=self.result_text.yview)
        scrollbar.pack(side="right", fill="y")
        self.result_text.pack(side="left", fill="both", expand=True)
        self.result_text.configure(yscrollcommand=scrollbar.set)
        self.result_text.insert("1.0", "Choose a capture to see its packet totals, protocols, and model findings here.", "note")
        self.result_text.configure(state="disabled")

        self.feedback_panel = ttk.Frame(self.analyze_tab, style="Panel.TFrame", padding=(14, 10))
        ttk.Label(self.feedback_panel, text="Review this result", style="Heading.TLabel").pack(anchor="w", pady=(0, 6))
        fields = ttk.Frame(self.feedback_panel, style="PanelContent.TFrame")
        fields.pack(fill="x")
        self.corrected_verdict_var = tk.StringVar(value="Not specified")
        self.severity_var = tk.StringVar(value="Unknown")
        self.corrected_attack_type_var = tk.StringVar(value="")
        for index, (title, variable, options) in enumerate((
            ("Verdict", self.corrected_verdict_var, ("Not specified", "Benign", "Threat", "Needs Review")),
            ("Severity", self.severity_var, ("Unknown", "Informational", "Low", "Medium", "High", "Critical")),
            ("Threat category (if applicable)", self.corrected_attack_type_var, None),
        )):
            ttk.Label(fields, text=title, style="FieldLabel.TLabel").grid(row=0, column=index, sticky="w")
            if options:
                field = ttk.Combobox(fields, textvariable=variable, values=options, state="readonly", width=13)
            else:
                field = ttk.Entry(fields, textvariable=variable, width=18)
            field.grid(row=1, column=index, sticky="ew", padx=(0, 8 if options else 0), pady=(3, 0))
        fields.columnconfigure(2, weight=1)
        footer = ttk.Frame(self.feedback_panel, style="PanelContent.TFrame")
        footer.pack(fill="x", pady=(8, 0))
        ttk.Button(footer, text="Mark correct", style="Panel.TButton", command=lambda: self.submit_feedback(True)).pack(side="left")
        ttk.Button(footer, text="Mark incorrect", style="Panel.TButton", command=lambda: self.submit_feedback(False)).pack(side="left", padx=7)
        ttk.Label(footer, text="Reviews are saved locally.", style="PanelNote.TLabel").pack(side="right")

    def _build_history(self):
        self._page_heading(self.history_tab, "History", "Browse your saved capture analyses.")
        cols = ("when", "file", "mode", "verdict", "packets")
        history_panel = ttk.Frame(self.history_tab, style="Panel.TFrame", padding=14)
        history_panel.pack(fill="both", expand=True)
        self.history_empty = ttk.Frame(history_panel, style="PanelContent.TFrame")
        ttk.Label(self.history_empty, text="No saved analyses", style="Heading.TLabel").pack(pady=(30, 5))
        ttk.Label(self.history_empty, text="Analyze a capture and its summary will appear here.",
                  style="PanelNote.TLabel").pack(pady=(0, 12))
        ttk.Button(self.history_empty, text="Choose capture…", style="Panel.Accent.TButton",
                   command=self.choose_file).pack()
        self.history_table = ttk.Frame(history_panel, style="PanelContent.TFrame")
        self.history_tree = ttk.Treeview(self.history_table, columns=cols, show="headings")
        for column, label, width in (("when", "Date / time", 134), ("file", "Capture", 215), ("mode", "AI mode", 108),
                                     ("verdict", "Result", 135), ("packets", "Packets", 73)):
            anchor = "e" if column == "packets" else "w"
            self.history_tree.heading(column, text=label, anchor=anchor)
            self.history_tree.column(column, width=width, minwidth=65, anchor=anchor, stretch=column in {"file", "verdict"})
        scrollbar = ttk.Scrollbar(self.history_table, orient="vertical", command=self.history_tree.yview)
        scrollbar.pack(side="right", fill="y")
        self.history_tree.pack(fill="both", expand=True)
        self.history_tree.configure(yscrollcommand=scrollbar.set)
        self.history_tree.tag_configure("alternate", background=PANEL2)

    def _build_portable_models(self):
        self._page_heading(self.models_tab, "Models", "Choose a GGUF model to run on this computer.")
        panel = ttk.Frame(self.models_tab, style="Panel.TFrame", padding=18)
        panel.pack(fill="x")
        ttk.Label(panel, text="Local model", style="Heading.TLabel").pack(anchor="w")
        choices = list(model_catalog.MODELS)
        if self.model_id_var.get() not in choices:
            choices.append(self.model_id_var.get())
        combo = ttk.Combobox(panel, textvariable=self.model_id_var, values=choices, state="readonly")
        combo.pack(fill="x", pady=(7, 10))
        buttons = ttk.Frame(panel, style="PanelContent.TFrame")
        buttons.pack(fill="x")
        note = ttk.Label(panel, style="PanelNote.TLabel", wraplength=600)
        note.pack(anchor="w", pady=(10, 16))
        ttk.Label(panel, text="Compute backend", style="FieldLabel.TLabel").pack(anchor="w")
        ttk.Combobox(panel, textvariable=self.gguf_backend_var, values=local_models.BACKENDS,
                     state="readonly", width=14).pack(anchor="w", pady=(5, 4))
        installed = local_models.available_backends()
        engine_note = "Auto tries Vulkan and falls back to CPU. Vulkan requires a compatible driver."
        if not installed:
            engine_note = "The inference runtime is missing. Use the platform release with its runtime folder."
        ttk.Label(panel, text=engine_note, style="PanelNote.TLabel", wraplength=600).pack(anchor="w")
        save = ttk.Button(panel, text="Save model", style="Panel.Accent.TButton", command=self.save_settings)
        save.pack(anchor="w", pady=(16, 0))

        def update_choice(_event=None):
            name = self.model_id_var.get()
            model = model_catalog.MODELS.get(name)
            download.configure(state="normal" if model else "disabled")
            if model and not model_catalog.model_path(MODEL_DIR, name).is_file():
                note.configure(text=f"Download size {model.size / 1e6:,.0f} MB. Once installed, the model runs offline.")
            else:
                note.configure(text="Save your choice to use it for the next analysis.")

        def browse_model():
            chosen = filedialog.askopenfilename(title="Choose a local GGUF model", filetypes=[("GGUF model", "*.gguf")])
            if chosen:
                try:
                    model = str(local_models.validate_model(chosen))
                except (ValueError, OSError, RuntimeError) as exc:
                    messagebox.showerror("Could not open model", str(exc))
                    return
                combo.configure(values=[*model_catalog.MODELS, model])
                self.model_id_var.set(model)
                update_choice()

        def download_model():
            if download.cget("text") == "Cancel download":
                self.model_download_stop.set()
                return
            name = self.model_id_var.get()
            if name not in model_catalog.MODELS:
                return
            self.model_download_stop.clear()
            downloaded = 0
            total = model_catalog.MODELS[name].size
            note.configure(text="Starting model download…")
            download.configure(text="Cancel download")
            combo.configure(state="disabled")
            browse.configure(state="disabled")
            save.configure(state="disabled")

            def report(byte_count, _total):
                nonlocal downloaded
                downloaded = byte_count

            future = self.background_io.submit(model_catalog.download, MODEL_DIR, name, report, self.model_download_stop)

            def poll_download():
                if not future.done():
                    note.configure(text=f"Downloading model · {downloaded / 1e6:,.0f} / {total / 1e6:,.0f} MB")
                    self.root.after(200, poll_download)
                    return
                combo.configure(state="readonly")
                browse.configure(state="normal")
                save.configure(state="normal")
                download.configure(text="Download model")
                update_choice()
                try:
                    future.result()
                except model_catalog.DownloadCancelled:
                    note.configure(text="Download canceled.")
                except (ValueError, OSError, RuntimeError) as exc:
                    note.configure(text="Download failed. Try again or choose a local GGUF.")
                    messagebox.showerror("Could not download model", str(exc))

            poll_download()

        download = ttk.Button(buttons, text="Download model", style="Panel.TButton", command=download_model)
        download.pack(side="left")
        browse = ttk.Button(buttons, text="Choose GGUF file…", style="Panel.TButton", command=browse_model)
        browse.pack(side="left", padx=8)
        combo.bind("<<ComboboxSelected>>", update_choice)
        update_choice()

    def _build_models(self):
        if PORTABLE:
            self._build_portable_models()
            return
        self._page_heading(self.models_tab, "Models", "Choose which model WireSense runs on this Mac.")
        panel = ttk.Frame(self.models_tab, style="Panel.TFrame", padding=12)
        panel.pack(fill="x")
        ttk.Label(panel, text="Local MLX model", style="Heading.TLabel").pack(anchor="w")
        self.model_combo = ttk.Combobox(panel, textvariable=self.model_id_var, values=[
            "mlx-community/SmolLM2-360M-Instruct",
            "mlx-community/Qwen2.5-0.5B-Instruct-4bit",
            "Qwen/Qwen3-0.6B-MLX-4bit",
            "mlx-community/TinyLlama-1.1B-Chat-v1.0-4bit",
            "mlx-community/Llama-3.2-1B-Instruct-4bit",
            "mlx-community/gemma-3-1b-it-4bit",
            "mlx-community/Qwen2.5-1.5B-Instruct-4bit",
            "mlx-community/Qwen3-1.7B-4bit",
            "mlx-community/SmolLM2-1.7B-Instruct",
            "mlx-community/Llama-3.2-3B-Instruct-4bit",
        ], width=68)
        self.model_combo.pack(fill="x", pady=(8, 5))
        ttk.Label(panel, text="Quick picks range from 360M to 3B parameters. Tiny models are fast for extraction and short summaries but may miss nuance. Start with Qwen2.5 0.5B for a compact baseline or Qwen3 1.7B for more capacity; benchmark against your own reviewed test set before relying on results. Model changes take effect on the next app launch. Check each model card and license before use.", style="PanelNote.TLabel", wraplength=850).pack(anchor="w")
        ttk.Button(panel, text="Save model choice", style="Panel.Accent.TButton", command=self.save_settings).pack(anchor="w", pady=(14,0))
        ttk.Separator(self.models_tab).pack(fill="x", pady=18)
        ttk.Label(self.models_tab, text="Inference mode", style="Section.TLabel").pack(anchor="w")
        ttk.Label(self.models_tab, text="Built-in MLX runs locally on Apple Silicon. FastAPI Server connects to the URL in Settings; the model selection for that mode is controlled by the server.", style="Muted.TLabel", wraplength=850).pack(anchor="w", pady=6)
        

    def _build_training(self):
        self._page_heading(self.training_tab, "Training", "Collect and review training data." if PORTABLE else "Review training data and fine-tune candidate adapters.")

        stats = ttk.Frame(self.training_tab)
        stats.pack(fill="x", pady=(0, 14))
        self.article_total_frame, self.article_total_label = self._metric(stats, "Articles collected", "0")
        self.article_pending_frame, self.article_pending_label = self._metric(stats, "Pending review", "0")
        self.article_approved_frame, self.article_approved_label = self._metric(stats, "Approved for training", "0")
        for i, card in enumerate((self.article_total_frame, self.article_pending_frame, self.article_approved_frame)):
            card.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 9, 0))
            stats.columnconfigure(i, weight=1)

        panel = ttk.Frame(self.training_tab, style="Panel.TFrame", padding=12)
        panel.pack(fill="x")
        ttk.Label(panel, text="Collect public reporting", style="Heading.TLabel").pack(anchor="w")
        ttk.Label(panel, text="WireSense collects short article excerpts and source links. New records enter a pending queue; scraping does not silently change model weights.", style="PanelNote.TLabel", wraplength=850).pack(anchor="w", pady=(6, 12))
        row = ttk.Frame(panel, style="PanelContent.TFrame")
        row.pack(fill="x")
        ttk.Button(row, text="Run scraper once", style="Panel.Accent.TButton", command=self.run_scraper_once).grid(row=0, column=0, sticky="w", padx=(0, 8), pady=3)
        ttk.Button(row, text="Scrape every 30 min", style="Panel.TButton", command=self.run_scraper_loop).grid(row=0, column=1, sticky="w", padx=(0, 8), pady=3)
        ttk.Button(row, text="Stop scraper", style="Panel.TButton", command=self.stop_scraper).grid(row=0, column=2, sticky="w", padx=(0, 8), pady=3)
        ttk.Button(row, text="Review articles", style="Panel.TButton", command=self.review_articles).grid(row=1, column=0, columnspan=2, sticky="w", padx=(0, 8), pady=3)

        if not PORTABLE:
            self._build_adapter_controls()
        self._build_training_log()

    def _build_adapter_controls(self):
        train = ttk.Frame(self.training_tab, style="Panel.TFrame", padding=12)
        train.pack(fill="x", pady=(14, 0))
        ttk.Label(train, text="Train a threat-intelligence adapter", style="Heading.TLabel").pack(anchor="w")
        ttk.Label(train, text="Only articles you approve are used. The pipeline builds source-grounded extraction and digest examples, keeps a chronological holdout set, and trains a candidate LoRA adapter from the selected base model. Article data is never assigned packet-level benign/threat labels. One hundred approved articles is only a minimum pilot gate; a larger diverse corpus is preferred.", style="PanelNote.TLabel", wraplength=850).pack(anchor="w", pady=(6, 10))
        model_row = ttk.Frame(train, style="PanelContent.TFrame")
        model_row.pack(fill="x", pady=(0, 9))
        ttk.Label(model_row, text="Training base model", style="FieldLabel.TLabel").pack(anchor="w", pady=(0, 5))
        ttk.Combobox(model_row, textvariable=self.threat_model_var, values=[
            "mlx-community/SmolLM2-360M-Instruct",
            "mlx-community/Qwen2.5-0.5B-Instruct-4bit",
            "Qwen/Qwen3-0.6B-MLX-4bit",
            "mlx-community/TinyLlama-1.1B-Chat-v1.0-4bit",
            "mlx-community/Llama-3.2-1B-Instruct-4bit",
            "mlx-community/gemma-3-1b-it-4bit",
            "mlx-community/Qwen2.5-1.5B-Instruct-4bit",
            "mlx-community/Qwen3-1.7B-4bit",
            "mlx-community/SmolLM2-1.7B-Instruct",
            "mlx-community/Llama-3.2-3B-Instruct-4bit",
        ], width=30).pack(fill="x")
        python_row = ttk.Frame(train, style="PanelContent.TFrame")
        python_row.pack(fill="x", pady=(4, 8))
        ttk.Label(python_row, text="Python environment for fine-tuning", style="FieldLabel.TLabel").pack(anchor="w", pady=(0, 5))
        ttk.Button(python_row, text="Browse…", style="Panel.TButton", command=self.choose_training_python).pack(side="right", padx=(8, 0))
        ttk.Entry(python_row, textvariable=self.training_python_var, width=24).pack(side="left", fill="x", expand=True)
        actions = ttk.Frame(train, style="PanelContent.TFrame")
        actions.pack(fill="x", pady=(2, 8))
        ttk.Button(actions, text="Train from approved articles", style="Panel.Accent.TButton", command=self.start_threat_intel_training).pack(side="left")
        ttk.Button(actions, text="Set up MLX training", style="Panel.TButton", command=self.setup_training_environment).pack(side="left", padx=8)
        ttk.Checkbutton(train, text="Auto-train when 100 or more articles are approved", variable=self.auto_train_after_scrape_var, command=self.save_training_preferences).pack(anchor="w", pady=(5, 2))
        ttk.Label(train, text="Scraped articles first enter Pending Review. Once 100 or more articles are approved, automatic mode can start one candidate run. Candidates never activate automatically.", style="PanelNote.TLabel", wraplength=850).pack(anchor="w", pady=(2, 8))

        packet_train = ttk.Frame(self.training_tab, style="Panel.TFrame", padding=12)
        packet_train.pack(fill="x", pady=(14, 0))
        ttk.Label(packet_train, text="Train a packet feedback adapter", style="Heading.TLabel").pack(anchor="w")
        ttk.Label(packet_train, text="This separate task uses analyst-reviewed capture metadata, corrected benign/threat verdicts, categories and severity. Article text is never converted into packet labels. At least 50 distinct reviewed captures with both verdicts and multiple severity levels are required.", style="PanelNote.TLabel", wraplength=850).pack(anchor="w", pady=(6, 10))
        packet_controls = ttk.Frame(packet_train, style="PanelContent.TFrame")
        packet_controls.pack(fill="x")
        ttk.Button(packet_controls, text="Train packet adapter", style="Panel.Accent.TButton", command=self.start_packet_feedback_training).pack(side="left")
        ttk.Button(packet_controls, text="Training folder", style="Panel.TButton", command=self.open_training_folder).pack(side="left", padx=8)
        ttk.Button(packet_controls, text="Candidate reports", style="Panel.TButton", command=self.open_candidate_folder).pack(side="left", padx=8)
        ttk.Label(packet_train, text="Both training streams produce separate, review-only candidates. Neither replaces the active model automatically.", style="PanelNote.TLabel", wraplength=850).pack(anchor="w", pady=(9, 0))

    def _build_training_log(self):
        self.training_status = tk.StringVar(value="Idle")
        status_row = ttk.Frame(self.training_tab)
        status_row.pack(fill="x", pady=(14, 6))
        ttk.Label(status_row, textvariable=self.training_status, style="Muted.TLabel", wraplength=900).pack(side="left")
        ttk.Button(status_row, text="Refresh counts", command=self.refresh_training_counts).pack(side="right")
        if not PORTABLE:
            ttk.Button(status_row, text="Stop training", command=self.stop_training_process).pack(side="right", padx=8)
        log_panel = ttk.Frame(self.training_tab, style="Panel.TFrame", padding=14)
        log_panel.pack(fill="both", expand=True)
        self.training_log = tk.Text(log_panel, height=8, bg=PANEL, fg=TEXT, insertbackground=TEXT, relief="flat", highlightthickness=0, borderwidth=0, padx=14, pady=12, wrap="word", font=(DATA_FONT, -12))
        self.training_log.pack(fill="both", expand=True)
        self.training_log.insert("1.0", "Training activity will appear here.\n")
        self.training_log.configure(state="disabled")
        self.training_process = None
        self.training_log_path = DATA_DIR / "training.log"

    def _append_training_log(self, message):
        self.training_log.configure(state="normal")
        self.training_log.insert("end", message.rstrip() + "\n")
        try:
            line_count = int(self.training_log.index("end-1c").split(".")[0])
            if line_count > 1800:
                self.training_log.delete("1.0", f"{line_count - 1500}.0")
        except Exception:
            pass
        self.training_log.see("end")
        self.training_log.configure(state="disabled")

    def _start_process(self, args, label):
        import subprocess
        if getattr(self, "training_process", None) and self.training_process.poll() is None:
            messagebox.showwarning("Task already running", "Stop the current task before starting another.")
            return
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            self._training_log_handle = open(DATA_DIR / "training.log", "a", encoding="utf-8")
            self.training_process = subprocess.Popen(args, cwd=str(DATA_DIR), stdout=self._training_log_handle, stderr=subprocess.STDOUT, text=True, start_new_session=True)
            self._training_log_offset = self._training_log_handle.tell()
            self.training_status.set(label + " — running")
            self._append_training_log("\n--- " + label + " ---")
            self.root.after(500, self._poll_training_process)
        except Exception as exc:
            messagebox.showerror("Could not start task", str(exc))

    def _poll_training_process(self):
        proc = getattr(self, "training_process", None)
        if not proc: return
        log_path = DATA_DIR / "training.log"
        try:
            with log_path.open("r", encoding="utf-8", errors="replace") as handle:
                handle.seek(getattr(self, "_training_log_offset", 0)); chunk = handle.read(); self._training_log_offset = handle.tell()
            if chunk: self._append_training_log(chunk)
        except OSError: pass
        code = proc.poll()
        if code is None: self.root.after(500, self._poll_training_process)
        else:
            try: self._training_log_handle.close()
            except Exception: pass
            self.training_status.set(f"Task finished (exit code {code})")
            self._append_training_log(f"Process exited with code {code}.")
            if code == 0 and getattr(self, "current_training_kind", "") == "threat_intel":
                try:
                    signature = self._approved_article_signature()
                    self.settings["last_auto_trained_intel_signature"] = signature
                    save_json(SETTINGS_FILE, self.settings)
                    self._append_training_log("Threat-intelligence run completed. Inspect candidate_manifest.json and evaluation.json in the WireSense training folder; the adapter is not active until separately reviewed and approved.")
                except Exception as exc:
                    self._append_training_log(f"Could not update auto-training signature: {exc}")
            elif code == 0 and getattr(self, "current_training_kind", "") == "packet_feedback":
                self._append_training_log("Packet-feedback candidate run completed. Inspect candidate_manifest.json and evaluation.json in the WireSense training folder. The active model was not changed.")
            elif code == 0 and getattr(self, "current_training_kind", "") == "training_setup":
                self.training_python_var.set(str(DATA_DIR / "venvs" / "mlx-training" / "bin" / "python"))
                self.save_training_preferences()
                self._append_training_log("MLX training environment is ready and selected for future candidate runs.")
            self.current_training_kind = ""
            self.training_process = None

    def run_scraper_once(self): self._run_scraper(periodic=False)
    def run_scraper_loop(self): self._run_scraper(periodic=True)

    def _load_scraper_module(self):
        if getattr(self, "_scraper_module", None) is not None:
            return self._scraper_module
        module = importlib.import_module("html_scraper_train")
        module.DATA_DIR = DATA_DIR / "scraper"
        module.THREAT_INTEL_DIR = module.DATA_DIR / "threat_intel"
        module.SEEN_FILE = module.DATA_DIR / "seen_articles.txt"
        module.CORPUS_FILE = module.THREAT_INTEL_DIR / "articles.jsonl"
        module.TRAIN_FILE = module.THREAT_INTEL_DIR / "train.jsonl"
        module.VALID_FILE = module.THREAT_INTEL_DIR / "valid.jsonl"
        self._scraper_module = module
        return module

    def _run_scraper(self, periodic=False):
        if getattr(self, "scraper_thread", None) and self.scraper_thread.is_alive():
            messagebox.showwarning("Scraper already running", "Stop the current scraper first.")
            return
        try:
            module = self._load_scraper_module()
        except Exception as exc:
            messagebox.showerror("Scraper unavailable", f"Could not load scraper dependencies: {exc}")
            return
        self.scraper_stop = threading.Event()
        auto_train = bool(self.auto_train_after_scrape_var.get())
        def worker():
            while not self.scraper_stop.is_set():
                try:
                    count = module.scrape_cycle()
                    self.events.put(("scrape_finished", count, auto_train))
                except Exception as exc:
                    self.events.put(("training_log", f"Scraper error: {type(exc).__name__}: {exc}"))
                if not periodic or self.scraper_stop.wait(1800):
                    break
            self.events.put(("training_log", "Scraper stopped."))
        self.scraper_thread = threading.Thread(target=worker, name="WireSenseScraper", daemon=True)
        self.scraper_thread.start()
        self._schedule_event_poll()
        self._show_page("Training")
        self.training_status.set("Threat-intelligence scraper — running" + (" every 30 minutes" if periodic else " once"))

    def refresh_training_counts(self):
        try:
            module = self._load_scraper_module()
            counts = module.review_counts()
        except Exception as exc:
            counts = {"total": 0, "pending": 0, "approved": 0}
            if hasattr(self, "training_log"):
                self._append_training_log(f"Could not load article counts: {exc}")
        if hasattr(self, "article_total_label"):
            self.article_total_label.configure(text=str(counts.get("total", 0)))
            self.article_pending_label.configure(text=str(counts.get("pending", 0)))
            self.article_approved_label.configure(text=str(counts.get("approved", 0)))
        return counts

    def review_articles(self):
        try:
            module = self._load_scraper_module()
            rows = module.load_articles("pending")
        except Exception as exc:
            messagebox.showerror("Review queue unavailable", str(exc))
            return
        if not rows:
            messagebox.showinfo("Review queue", "There are no pending articles. Run the scraper first, then review new items.")
            self.refresh_training_counts()
            return
        window = tk.Toplevel(self.root)
        window.title("WireSense • Review intelligence")
        window.geometry("920x620")
        window.configure(bg=BACKGROUND)
        window.transient(self.root)
        window.grab_set()
        outer = ttk.Frame(window, padding=12)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="Review collected reporting", style="PageTitle.TLabel").pack(anchor="w")
        ttk.Label(outer, text="Approve only material that is relevant, source-grounded, and suitable for your private training corpus.", style="Muted.TLabel", wraplength=850).pack(anchor="w", pady=(4, 12))
        split = ttk.Frame(outer)
        split.pack(fill="both", expand=True)
        left = ttk.Frame(split, style="Panel.TFrame", padding=8)
        left.pack(side="left", fill="y", padx=(0, 12))
        listing = tk.Listbox(left, width=38, bg=PANEL, fg=TEXT, selectbackground=ACCENT_DARK, selectforeground=TEXT, relief="flat", highlightthickness=0, font=(UI_FONT, -13))
        listing.pack(fill="both", expand=True)
        right = ttk.Frame(split, style="Panel.TFrame", padding=12)
        right.pack(side="left", fill="both", expand=True)
        preview = tk.Text(right, bg=PANEL, fg=TEXT, insertbackground=TEXT, relief="flat", highlightthickness=0, borderwidth=0, wrap="word", padx=12, pady=12)
        preview.pack(fill="both", expand=True)
        state = {"index": 0}
        for item in rows:
            listing.insert("end", item.get("title", "Untitled")[:100])

        def show(index):
            if not rows:
                return
            index = max(0, min(index, len(rows)-1))
            state["index"] = index
            listing.selection_clear(0, "end")
            listing.selection_set(index)
            item = rows[index]
            body = (
                f"TITLE\n{item.get('title','')}\n\nSOURCE\n{item.get('url','')}\n\nCOLLECTED\n{item.get('collected_utc','')}\n\nEXCERPT\n{item.get('body','')}\n\n\nReview the source and excerpt before approval."
            )
            preview.configure(state="normal")
            preview.delete("1.0", "end")
            preview.insert("1.0", body)
            preview.configure(state="disabled")

        def decide(status):
            if not rows:
                return
            item = rows[state["index"]]
            try:
                if not module.set_review_status(item["fingerprint"], status):
                    raise ValueError("This article is no longer in the review queue.")
            except Exception as exc:
                messagebox.showerror("Could not save review", str(exc), parent=window)
                return
            self._append_training_log(f"Article {status}: {item.get('title','')[:100]}")
            rows.pop(state["index"])
            listing.delete(state["index"])
            if not rows:
                preview.configure(state="normal")
                preview.delete("1.0", "end")
                preview.insert("1.0", "Review queue complete.")
                preview.configure(state="disabled")
            else:
                show(min(state["index"], len(rows)-1))
            counts = self.refresh_training_counts()
            if status == "approved" and self.auto_train_after_scrape_var.get() and counts.get("approved", 0) >= 100:
                self.root.after(250, lambda: self.start_threat_intel_training(automatic=True))

        listing.bind("<<ListboxSelect>>", lambda _e: show(listing.curselection()[0]) if listing.curselection() else None)
        buttons = ttk.Frame(outer)
        buttons.pack(fill="x", pady=(12, 0))
        ttk.Button(buttons, text="Reject", command=lambda: decide("rejected")).pack(side="left")
        ttk.Button(buttons, text="Approve for training", style="Accent.TButton", command=lambda: decide("approved")).pack(side="left", padx=8)
        ttk.Button(buttons, text="Close", command=window.destroy).pack(side="right")
        show(0)

    def _find_training_python(self):
        preferred = Path(getattr(self, "training_python_var", tk.StringVar(value="")).get().strip()).expanduser()
        candidates = [
            preferred,
            DATA_DIR / "venvs" / "mlx-training" / "bin" / "python",
            Path.home() / "cyber-ai" / ".venv" / "bin" / "python",
            APP_DIR / ".build-venv" / "bin" / "python",
            APP_DIR.parents[3] / ".build-venv" / "bin" / "python" if len(APP_DIR.parents) > 3 else APP_DIR / ".missing-python",
            Path("/opt/homebrew/bin/python3"),
            Path("/usr/local/bin/python3"),
        ]
        discovered = shutil.which("python3")
        if discovered:
            candidates.append(Path(discovered))
        for candidate in candidates:
            if not candidate.exists():
                continue
            try:
                import subprocess
                check = subprocess.run([str(candidate), "-c", "import mlx, mlx_lm; print('ok')"], capture_output=True, text=True, timeout=12)
                if check.returncode == 0:
                    return str(candidate)
            except Exception:
                continue
        return None

    def _approved_article_signature(self):
        import hashlib
        module = self._load_scraper_module()
        approved = module.load_articles("approved")
        keys = sorted(str(row.get("content_sha256") or row.get("fingerprint")) for row in approved)
        return hashlib.sha256("\n".join(keys).encode("utf-8")).hexdigest()

    def start_threat_intel_training(self, automatic=False):
        active = getattr(self, "training_process", None)
        if active and active.poll() is None:
            self._append_training_log("Training request skipped: another training/setup task is already running.")
            return
        counts = self.refresh_training_counts()
        if automatic:
            try:
                signature = self._approved_article_signature()
                if signature == self.settings.get("last_auto_trained_intel_signature"):
                    self._append_training_log("Auto-training skipped: the approved corpus has not changed since the last successful run.")
                    return
            except Exception as exc:
                self._append_training_log(f"Auto-training could not inspect approved corpus: {exc}")
                return
        if counts.get("approved", 0) < 100:
            messagebox.showinfo("More reviewed articles needed", f"There are {counts.get('approved', 0)} approved article(s). Approve at least 100 useful, distinct articles before creating a training run.")
            return
        python_exe = self._find_training_python()
        if not python_exe:
            messagebox.showerror("Training environment missing", "No Python environment with both mlx and mlx_lm was found. Create/use a Python 3.11+ Apple Silicon environment with mlx-lm installed, then try again.")
            return
        script = resource_path("threat_intel_training.py")
        if not script.exists():
            messagebox.showerror("Training module missing", "threat_intel_training.py is missing from the app resources. Rebuild WireSense from the updated source bundle.")
            return
        model_id = self.threat_model_var.get().strip()
        corpus = DATA_DIR / "scraper" / "threat_intel" / "articles.jsonl"
        lowered_model = model_id.lower()
        num_layers = 4 if any(tag in lowered_model for tag in ("360m", "0.5b", "0.6b")) else 6 if any(tag in lowered_model for tag in ("1.1b", "1b", "1.5b")) else 8
        command = [python_exe, str(script), "--model", model_id, "--corpus", str(corpus), "--min-examples", "100", "--iters", "200", "--batch-size", "1", "--num-layers", str(num_layers)]
        if not automatic and not messagebox.askyesno("Start threat-intelligence training?", f"Train a separate candidate adapter from {counts.get('approved', 0)} human-approved articles using {model_id}?\n\nThis can use substantial memory and battery. The candidate will not be activated automatically."):
            return
        self.settings["threat_model_id"] = model_id
        self.settings["auto_train_approved_intel"] = bool(self.auto_train_after_scrape_var.get())
        save_json(SETTINGS_FILE, self.settings)
        try:
            if self.settings.get("mode") != "FastAPI Server":
                self._release_local_model_for_training()
        except RuntimeError as exc:
            messagebox.showwarning("Analysis still running", str(exc))
            return
        self.current_training_kind = "threat_intel"
        self._start_process(command, "Threat-intelligence candidate training")

    def stop_scraper(self):
        if getattr(self, "scraper_thread", None) and self.scraper_thread.is_alive():
            self.scraper_stop.set()
            self.training_status.set("Stopping scraper…")

    def stop_training_process(self):
        proc = getattr(self, "training_process", None)
        if proc and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                return
            self.training_status.set("Stopping training process…")

    def start_adapter_training(self):
        required = [resource_path("adapter_config.json"), resource_path("train.jsonl"), resource_path("valid.jsonl")]
        missing = [x.name for x in required if not x.exists()]
        if missing:
            messagebox.showinfo("Training data not configured", "Candidate training needs these validated files beside the app: " + ", ".join(missing) + ". Your feedback remains saved locally and is not silently added to training data.")
            return
        candidates = [Path.home() / "cyber-ai" / ".venv" / "bin" / "python", Path("/opt/homebrew/bin/python3")]
        trainer_python = next((str(x) for x in candidates if x.exists()), shutil.which("python3"))
        if not trainer_python:
            messagebox.showerror("Python not found", "Install Python 3.11+ with mlx-lm, or use your existing training environment."); return
        self._start_process([trainer_python, "-m", "mlx_lm.lora", "--config", str(required[0])], "MLX LoRA candidate training")

    def start_packet_feedback_training(self):
        python_exe = self._find_training_python()
        if not python_exe:
            messagebox.showerror("Training environment missing", "No Apple Silicon Python environment with mlx and mlx_lm was found. Choose one in the Training page or install mlx-lm in your Python 3.11+ environment.")
            return
        script = resource_path("packet_feedback_training.py")
        if not script.exists():
            messagebox.showerror("Training module missing", "packet_feedback_training.py is missing from the app resources. Rebuild WireSense from the updated bundle.")
            return
        model_id = self.model_id_var.get().strip()
        feedback_file = LOCAL_FEEDBACK
        if not feedback_file.exists():
            messagebox.showinfo("No reviewed feedback", "Review capture results first. At least 50 distinct packet captures with explicit benign/threat verdicts and at least two severity levels are required.")
            return
        confirm_text = (f"Train a separate candidate packet adapter from reviewed capture feedback using {model_id}?\n\n"
                        "This may use significant memory, battery and time. The active model will not be changed automatically.")
        if not messagebox.askyesno("Start packet-feedback training?", confirm_text):
            return
        try:
            if self.settings.get("mode") != "FastAPI Server":
                self._release_local_model_for_training()
        except RuntimeError as exc:
            messagebox.showwarning("Analysis still running", str(exc))
            return
        self.current_training_kind = "packet_feedback"
        self._start_process([python_exe, str(script), "--model", model_id, "--feedback", str(feedback_file), "--min-examples", "50"], "Packet-feedback candidate training")

    def open_training_folder(self):
        import subprocess
        folder = DATA_DIR / "training"
        folder.mkdir(parents=True, exist_ok=True)
        try:
            subprocess.Popen(["open", str(folder)])
        except Exception as exc:
            messagebox.showerror("Could not open folder", str(exc))

    def open_candidate_folder(self):
        import subprocess
        folder = DATA_DIR / "training"
        folder.mkdir(parents=True, exist_ok=True)
        try:
            subprocess.Popen(["open", str(folder)])
        except Exception as exc:
            messagebox.showerror("Could not open candidate folder", str(exc))

    def _build_settings(self):
        if PORTABLE:
            self._page_heading(self.settings_tab, "Settings", "Analysis runs on this computer.", ("Show Welcome", self._open_welcome))
            panel = ttk.Frame(self.settings_tab, style="Panel.TFrame", padding=18)
            panel.pack(fill="x")
            ttk.Label(panel, text="Local analysis", style="Heading.TLabel").pack(anchor="w")
            ttk.Label(panel, text="The local model receives aggregate traffic statistics. Choose the model and compute backend in Models.", wraplength=540, style="PanelNote.TLabel").pack(anchor="w", pady=10)
            ttk.Button(panel, text="Choose model…", style="Panel.TButton", command=lambda: self._show_page("Models")).pack(anchor="w")
            return
        self._page_heading(self.settings_tab, "Settings", "Choose where analysis runs and set up your connection.",
                           ("Show Welcome", self._open_welcome))
        box = ttk.Frame(self.settings_tab, style="Panel.TFrame", padding=12)
        box.pack(fill="x")
        ttk.Label(box, text="Analysis mode", style="Heading.TLabel").pack(anchor="w", pady=(0,8))
        mode = ttk.Frame(box, style="PanelContent.TFrame")
        mode.pack(anchor="w")
        ttk.Radiobutton(mode, text="Built-in MLX model on this Mac", variable=self.mode_var, value="Built-in MLX").pack(anchor="w", pady=4)
        ttk.Radiobutton(mode, text="Optional FastAPI server", variable=self.mode_var, value="FastAPI Server").pack(anchor="w", pady=4)
        ttk.Label(box, text="FastAPI server URL", style="FieldLabel.TLabel").pack(anchor="w", pady=(17,5))
        ttk.Entry(box, textvariable=self.server_url_var).pack(fill="x")
        ttk.Label(box, text="API token (leave blank to use the token file created by your server)", style="PanelNote.TLabel").pack(anchor="w", pady=(12,5))
        ttk.Entry(box, textvariable=self.token_var, show="•").pack(fill="x")
        ttk.Button(box, text="Save settings", style="Panel.Accent.TButton", command=self.save_settings).pack(anchor="w", pady=(16,0))
        ttk.Separator(self.settings_tab).pack(fill="x", pady=18)
        ttk.Label(self.settings_tab, text="Built-in model setup", style="Section.TLabel").pack(anchor="w")
        ttk.Label(self.settings_tab, text="The first local analysis downloads the selected MLX model and loads its configured LoRA adapter (if present). Model download requires internet the first time. Later inference runs locally.", style="Muted.TLabel", wraplength=800).pack(anchor="w", pady=7)
        ttk.Label(self.settings_tab, text="Capture data", style="Section.TLabel").pack(anchor="w", pady=(12,3))
        ttk.Label(self.settings_tab, text="Built-in MLX reads capture metadata on this Mac. FastAPI mode sends a PCAP/PCAPNG file or CSV summary to the configured server.", style="Muted.TLabel", wraplength=800).pack(anchor="w")

    def save_training_preferences(self):
        self.settings["auto_train_approved_intel"] = bool(self.auto_train_after_scrape_var.get())
        self.settings["threat_model_id"] = self.threat_model_var.get().strip()
        self.settings["training_python"] = self.training_python_var.get().strip()
        save_json(SETTINGS_FILE, self.settings)

    def choose_training_python(self):
        chosen = filedialog.askopenfilename(title="Choose Python with mlx and mlx_lm installed")
        if chosen:
            self.training_python_var.set(chosen)
            self.save_training_preferences()

    def setup_training_environment(self):
        script = resource_path("setup_training.command")
        if not script.exists():
            messagebox.showerror("Setup script missing", "setup_training.command is missing from the app resources. Rebuild from the updated WireSense bundle.")
            return
        if not messagebox.askyesno("Prepare MLX training tools?", "This creates a separate WireSense training environment and installs mlx-lm training dependencies. It does not modify the Python environment used by the desktop app."):
            return
        self.current_training_kind = "training_setup"
        self._start_process(["/bin/bash", str(script)], "MLX training environment setup")

    def save_settings(self):
        if PORTABLE:
            model = self.model_id_var.get()
            try:
                if model not in model_catalog.MODELS:
                    model = str(local_models.validate_model(model))
                updated = {**self.settings, "mode": LOCAL_MODE, "gguf_model": model,
                           "gguf_backend": self.gguf_backend_var.get()}
                save_json(SETTINGS_FILE, updated)
            except (ValueError, OSError, RuntimeError) as exc:
                messagebox.showerror("Could not save model choice", str(exc))
                return
            self.settings = updated
            self.status.set("Model saved · " + Path(model).name)
            return
        try:
            server_url = validate_server_url(self.server_url_var.get().strip() or DEFAULT_SERVER)
        except ValueError as exc:
            messagebox.showerror("Invalid server URL", str(exc))
            return
        token = self.token_var.get().strip()
        previous_url = self.settings.get("server_url", DEFAULT_SERVER)
        if server_url != previous_url and token == self.server_token:
            token = ""
        updated = {
            **self.settings,
            "mode": self.mode_var.get(),
            "server_url": server_url,
            "model_id": self.model_id_var.get().strip(),
            "threat_model_id": self.threat_model_var.get().strip(),
            "auto_train_approved_intel": bool(self.auto_train_after_scrape_var.get()),
            "training_python": self.training_python_var.get().strip(),
        }
        try:
            save_json(SERVER_CREDENTIALS, {"url": server_url, "token": token})
            save_json(SETTINGS_FILE, updated)
        except OSError as exc:
            messagebox.showerror("Could not save settings", str(exc))
            return
        self.settings = updated
        self.server_token = token
        self.token_var.set(token)
        self.server_url_var.set(server_url)
        self._sync_native_shell()
        if not self.history and not self.welcome_open:
            self._render_intro()
        os.environ["CYBERAI_MODEL"] = self.settings["model_id"]
        self.status.set("Settings saved.")
        messagebox.showinfo("WireSense", "Settings saved.")

    def choose_file(self):
        path = filedialog.askopenfilename(title="Choose Wireshark capture", filetypes=[("Wireshark captures and CSV", "*.pcap *.pcapng *.csv"), ("All files", "*.*")])
        if path:
            self._select_file(Path(path))

    def _select_file(self, path):
        self.current_file = path
        self._show_page("Analyze")
        self.file_label.configure(text=path.name, style="FieldLabel.TLabel")
        self.analyze_button.configure(state="disabled" if self.analysis_running else "normal")
        self.status.set("Capture selected")

    def analyze(self):
        if self.analysis_running:
            return
        running = getattr(self, "training_process", None)
        if running and running.poll() is None and getattr(self, "current_training_kind", "") in {"threat_intel", "packet_feedback"} and self.settings.get("mode") != "FastAPI Server":
            messagebox.showwarning("Training is using MLX", "Pause or finish local model training before running another local analysis. This avoids competing for unified memory on your Mac.")
            return
        if not self.current_file or not self.current_file.exists():
            messagebox.showwarning("Choose a capture", "Choose a Wireshark CSV, PCAP, or PCAPNG file first.")
            return
        if self.settings.get("mode") == "FastAPI Server" and self.current_file.suffix.lower() in {".pcap", ".pcapng"}:
            base = self.settings.get("server_url", DEFAULT_SERVER)
            if not messagebox.askyesno("Send capture?", f"Send this full capture, including any packet contents, to {base} for analysis?"):
                return
        self.analysis_running = True
        self.analyze_button.configure(state="disabled")
        self.progress.pack(fill="x", pady=(10, 0), before=self.result_panel)
        self.progress.start(24)
        self.status.set("Analyzing capture…")
        self.executor.submit(self._analysis_worker, self.current_file, dict(self.settings), self.server_token)
        self._schedule_event_poll()

    def _release_local_model_for_training(self):
        """Free the app-held MLX model before a second process fine-tunes weights."""
        if self.analysis_running:
            raise RuntimeError("Wait for the current capture analysis to finish before starting training.")
        engine = self.local_engine
        if engine is None:
            return
        self.local_engine = None
        try:
            engine.MODEL = None
            engine.TOKENIZER = None
        except Exception:
            pass
        try:
            import gc
            gc.collect()
        except Exception:
            pass
        try:
            import mlx.core as mx
            mx.clear_cache()
        except Exception:
            pass
        self._append_training_log("Released the app's in-memory local model to reduce memory contention during fine-tuning. It will reload on the next local analysis.")

    def _configure_model_adapter_path(self, model_id: str) -> Path:
        """Select an adapter directory dedicated to this exact base model."""
        safe_model = re.sub(r"[^A-Za-z0-9._-]+", "__", model_id).strip("._")[:150] or "selected-model"
        adapter_root = DATA_DIR / "adapters"
        model_adapter = adapter_root / safe_model
        adapter_root.mkdir(parents=True, exist_ok=True)
        try:
            adapter_root.chmod(0o700)
        except OSError:
            pass
        # The previously supplied adapter was trained for this one 3B base model.
        # Migrate it only for that exact base ID; other models start without it.
        if not ((model_adapter / "adapters.safetensors").is_file() and (model_adapter / "adapter_config.json").is_file()) and model_id == "mlx-community/Llama-3.2-3B-Instruct-4bit":
            for legacy in (adapter_root, resource_path("adapters")):
                if legacy.resolve() == model_adapter.resolve():
                    continue
                weights, config = legacy / "adapters.safetensors", legacy / "adapter_config.json"
                if weights.is_file() and config.is_file():
                    model_adapter.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(weights, model_adapter / weights.name)
                    shutil.copy2(config, model_adapter / config.name)
                    try:
                        model_adapter.chmod(0o700)
                        (model_adapter / weights.name).chmod(0o600)
                        (model_adapter / config.name).chmod(0o600)
                    except OSError:
                        pass
                    break
        model_adapter.mkdir(parents=True, exist_ok=True)
        try:
            model_adapter.chmod(0o700)
        except OSError:
            pass
        os.environ["CYBERAI_ADAPTER_PATH"] = str(model_adapter)
        return model_adapter

    def _analysis_worker(self, path, settings, token):
        try:
            mode = LOCAL_MODE if PORTABLE else settings.get("mode", LOCAL_MODE)
            if mode == "FastAPI Server":
                base = settings.get("server_url", DEFAULT_SERVER).rstrip("/")
                if path.suffix.lower() in {".pcap", ".pcapng"}:
                    payload = server_analyze_pcap(base, token, path)
                    result = payload.get("result", {})
                    summary = payload.get("capture_summary", {})
                elif path.suffix.lower() == ".csv":
                    summary = summarize_csv(path)
                    response = http_json(base + "/analyze", token, {"packets": [summary]})
                    result = (response.get("results") or [{}])[0]
                else:
                    raise ValueError("Supported files: .csv, .pcap, .pcapng")
                self.events.put(("success", path, mode, summary, result, base))
                return

            if path.suffix.lower() == ".csv":
                summary = summarize_csv(path)
            elif path.suffix.lower() in {".pcap", ".pcapng"}:
                if path.stat().st_size > MAX_CAPTURE_BYTES:
                    raise ValueError("Capture exceeds the 25 MB desktop import limit.")
                try:
                    from scapy.all import PcapReader, IP, IPv6, TCP, UDP
                except ImportError as e:
                    raise RuntimeError("PCAP support requires Scapy. Rebuild WireSense with the bundled build script.") from e
                count = total = syn = ack = rst = 0
                first = last = None
                flows, protocols = set(), Counter()
                with PcapReader(str(path)) as reader:
                    for pkt in reader:
                        count += 1
                        if count > MAX_CAPTURE_PACKETS:
                            raise ValueError(f"Capture exceeds the {MAX_CAPTURE_PACKETS:,}-packet desktop import limit.")
                        total += len(pkt)
                        try:
                            ts = float(pkt.time)
                            first = ts if first is None else min(first, ts)
                            last = ts if last is None else max(last, ts)
                        except Exception: pass
                        src = dst = None
                        if IP in pkt:
                            src, dst = str(pkt[IP].src), str(pkt[IP].dst)
                            protocols[{6:"TCP",17:"UDP",1:"ICMP"}.get(int(pkt[IP].proto), "IP-other")] += 1
                        elif IPv6 in pkt:
                            src, dst = str(pkt[IPv6].src), str(pkt[IPv6].dst)
                            protocols[{6:"TCP",17:"UDP",58:"ICMPv6"}.get(int(pkt[IPv6].nh), "IPv6-other")] += 1
                        else: protocols["Other"] += 1
                        if TCP in pkt:
                            t = pkt[TCP]; flags = int(t.flags)
                            syn += int(bool(flags & 2)); ack += int(bool(flags & 16)); rst += int(bool(flags & 4))
                            if src and dst: flows.add(("TCP", tuple(sorted([(src, int(t.sport)), (dst, int(t.dport))]))))
                        elif UDP in pkt:
                            u = pkt[UDP]
                            if src and dst: flows.add(("UDP", tuple(sorted([(src, int(u.sport)), (dst, int(u.dport))]))))
                if not count: raise ValueError("Capture contains no readable packets.")
                duration = max(0.0, (last-first)) if first is not None and last is not None else 0.0
                summary = {"capture_source":"offline_pcap","packet_count":count,"total_bytes":total,"duration_seconds":round(duration,6),"connection_count":len(flows),"tcp_syn_count":syn,"tcp_ack_count":ack,"tcp_rst_count":rst,"protocol_counts":dict(protocols)}
                if duration > 0:
                    summary["packets_per_second"] = round(count/duration,3)
                    summary["bytes_per_second"] = round(total/duration,3)
                summary["average_packet_size"] = round(total/count,3)
            else:
                raise ValueError("Supported files: .csv, .pcap, .pcapng")

            if PORTABLE:
                name = settings.get("gguf_model", model_catalog.DEFAULT_MODEL)
                cancel = getattr(self, "model_inference_stop", None)
                model = model_catalog.verify(MODEL_DIR, name, cancel) if name in model_catalog.MODELS else Path(name)
                if not model.is_file():
                    raise ValueError("Download the selected model or choose a local GGUF file in Models.")
                result = local_models.infer(summary, model, settings.get("gguf_backend", "Auto"),
                                            cancel=cancel)
                self.events.put(("success", path, LOCAL_MODE, summary, result, None))
                return

            # Keep MLX model loading and inference on the same dedicated worker thread.
            if self.local_engine is None:
                import importlib.util
                selected_model = self.session_model_id
                os.environ["CYBERAI_MODEL"] = selected_model
                self._configure_model_adapter_path(selected_model)
                server_path = resource_path("server.py")
                spec = importlib.util.spec_from_file_location("cyberai_local_engine", server_path)
                if spec is None or spec.loader is None:
                    raise RuntimeError("The bundled server.py model engine is missing.")
                module = importlib.util.module_from_spec(spec)
                import sys
                sys.modules[spec.name] = module
                spec.loader.exec_module(module)
                module.load_mlx_model()
                if module.MODEL is None:
                    raise RuntimeError("MLX model failed to load: " + str(module.MODEL_ERROR))
                self.local_engine = module
            prediction = self.local_engine._infer_one(summary)
            result = prediction.model_dump() if hasattr(prediction, "model_dump") else prediction.dict()
            self.events.put(("success", path, mode, summary, result, None))
        except Exception as exc:
            self.events.put(("error", f"{type(exc).__name__}: {exc}", traceback.format_exc()))

    def _schedule_event_poll(self):
        if self.event_poll is None:
            self.event_poll = self.root.after(150, self._poll_events)

    def _poll_events(self):
        self.event_poll = None
        analysis_finished = False
        try:
            while True:
                event = self.events.get_nowait()
                if event[0] == "training_log":
                    self._append_training_log(event[1]); self.training_status.set(event[1])
                elif event[0] == "scrape_finished":
                    _, count, auto_train = event
                    self._append_training_log(f"Scraper cycle completed: {count} new article(s). New articles are pending review.")
                    self.training_status.set(f"Scraper cycle complete — {count} new article(s) queued for review")
                    counts = self.refresh_training_counts()
                    approved = counts.get("approved", 0)
                    if auto_train and approved >= 100:
                        self.start_threat_intel_training(automatic=True)
                elif event[0] == "success":
                    analysis_finished = True
                    self.analysis_running = False
                    _, path, mode, summary, result, self.last_result_server = event
                    record = {"timestamp":datetime.now().isoformat(timespec="seconds"),"file":path.name,"path":str(path),"mode":mode,"summary":summary,"result":result}
                    self.last_result = record
                    self.history.insert(0, record)
                    self.history = self.history[:100]
                    self.history_dirty = True
                    self._show_result(record)
                    try:
                        save_json(HISTORY_FILE, self.history)
                    except OSError as exc:
                        self.status.set("Analysis complete · could not save history")
                        messagebox.showwarning("Could not save history", str(exc))
                    else:
                        self.status.set("Analysis complete · " + path.name)
                elif event[0] == "error":
                    analysis_finished = True
                    self.analysis_running = False
                    self.status.set("Analysis failed.")
                    messagebox.showerror("Analysis failed", event[1])
                    print(event[2])
        except queue.Empty:
            pass
        if analysis_finished:
            self.progress.stop()
            self.progress.pack_forget()
            self.analyze_button.configure(state="normal" if self.current_file else "disabled")
        scraper = getattr(self, "scraper_thread", None)
        if self.analysis_running or (scraper and scraper.is_alive()) or not self.events.empty():
            self._schedule_event_poll()

    def _show_result(self, record):
        summary, result = record["summary"], record["result"]
        verdict = result.get("attack_type", "Needs Review")
        confidence = result.get("confidence", 0)
        severity = result.get("severity", "Unknown")
        if hasattr(self, "corrected_verdict_var"):
            self.corrected_verdict_var.set("Not specified")
        if hasattr(self, "severity_var"):
            self.severity_var.set(severity if severity in {"Unknown", "Informational", "Low", "Medium", "High", "Critical"} else "Unknown")
        if hasattr(self, "corrected_attack_type_var"):
            self.corrected_attack_type_var.set(verdict if result.get("is_threat") else "")
        counters = f"{summary.get('tcp_syn_count', 0)} / {summary.get('tcp_ack_count', 0)} / {summary.get('tcp_rst_count', 0)}"
        protocols = " · ".join(f"{name} {count:,}" for name, count in sorted(summary.get("protocol_counts", {}).items()))
        indicators = result.get("suspicious_indicators") or []
        analysis_mode = record["mode"]
        if PORTABLE and result.get("inference_backend") in {"CPU", "Vulkan"}:
            analysis_mode = f"{analysis_mode} · {result['inference_backend']}"
        sections = (
            (record["file"], f"{verdict} · Severity {severity} · Confidence {confidence}% (uncalibrated)\n{analysis_mode}"),
            ("Traffic summary", "\n".join((
                f"Packets: {summary.get('packet_count', 0):,}    Bytes: {summary.get('total_bytes', 0):,}",
                f"Duration: {summary.get('duration_seconds', 0)} seconds    Estimated flows: {summary.get('connection_count', 0)}",
                f"Packets/sec: {summary.get('packets_per_second', 'not available')}    Bytes/sec: {summary.get('bytes_per_second', 'not available')}",
                f"TCP SYN / ACK / RST: {counters}",
                f"Protocols: {protocols or 'not available'}",
            ))),
            ("Model explanation", result.get("explanation") or "No explanation returned."),
            ("Indicators", "\n".join(f"• {indicator}" for indicator in indicators) if indicators else "None reported."),
        )
        self.result_text.configure(state="normal")
        self.result_text.delete("1.0", "end")
        for title, body in sections:
            self.result_text.insert("end", title + "\n", "section")
            self.result_text.insert("end", body + "\n\n")
        self.result_text.insert("end", "Treat anomaly flags as leads for review.", "note")
        self.result_text.configure(state="disabled")
        self.result_text.yview_moveto(0)
        self.feedback_panel.pack(fill="x", pady=(10, 0))
        self._update_overview(record)
        self._show_page("Analyze")

    def _load_history(self):
        if not hasattr(self, "history_tree"):
            return
        self.history_dirty = False
        if not self.history:
            self.history_table.pack_forget()
            self.history_empty.pack(fill="both", expand=True)
            return
        self.history_empty.pack_forget()
        self.history_table.pack(fill="both", expand=True)
        self.history_tree.delete(*self.history_tree.get_children())
        for index, record in enumerate(self.history):
            summary, result = record.get("summary", {}), record.get("result", {})
            date = record.get("timestamp", "").replace("T", " ", 1)
            self.history_tree.insert("", "end", tags=("alternate",) if index % 2 else (), values=(
                date, record.get("file", ""), record.get("mode", ""), result.get("attack_type", "Unknown"),
                summary.get("packet_count", 0),
            ))

    def submit_feedback(self, correct):
        if self.feedback_pending:
            return
        if self.last_result is None:
            messagebox.showinfo("No result", "Analyze a capture before submitting feedback.")
            return
        record = self.last_result
        result = record["result"]
        label = result.get("attack_type", "Needs Review")
        corrected_verdict = getattr(self, "corrected_verdict_var", tk.StringVar(value="Not specified")).get()
        corrected_severity = getattr(self, "severity_var", tk.StringVar(value="Unknown")).get()
        if corrected_verdict not in {"Benign", "Threat"}:
            messagebox.showwarning("Review label required", "Choose Benign or Threat as the reviewed verdict before submitting feedback.")
            return
        if corrected_severity not in {"Informational", "Low", "Medium", "High", "Critical"}:
            messagebox.showwarning("Severity required", "Choose an explicit severity from Informational through Critical before submitting training feedback.")
            return
        corrected_attack_type = getattr(self, "corrected_attack_type_var", tk.StringVar(value="")).get().strip()
        if corrected_verdict == "Threat" and not corrected_attack_type:
            corrected_attack_type = str(result.get("attack_type", "")).strip()
        if corrected_verdict == "Threat" and not corrected_attack_type:
            messagebox.showwarning("Threat category needed", "Add a short corrected threat category, or use a general category such as 'Threat (type unspecified)'.")
            return
        feedback = {"timestamp":datetime.now().isoformat(timespec="seconds"),"capture":record["file"],"summary":record["summary"],"model_result":result,"reviewer_says_correct":bool(correct),"corrected_severity":corrected_severity,"corrected_verdict":corrected_verdict,"corrected_attack_type":corrected_attack_type,"review_status":"approved" if correct else "needs_correction","validated":True}
        try:
            LOCAL_FEEDBACK.parent.mkdir(parents=True, exist_ok=True)
            with LOCAL_FEEDBACK.open("a", encoding="utf-8") as f:
                f.write(json.dumps(feedback)+"\n")
        except OSError as exc:
            messagebox.showerror("Could not save feedback", str(exc))
            return
        try: LOCAL_FEEDBACK.chmod(0o600)
        except OSError: pass
        if record["mode"] != "FastAPI Server":
            messagebox.showinfo("WireSense", "Your review was saved locally.")
            return
        base = self.settings.get("server_url", DEFAULT_SERVER).rstrip("/")
        if base != self.last_result_server:
            messagebox.showwarning("Feedback saved locally", "The configured server changed since this analysis. Your review was saved locally.")
            return
        token = self.server_token
        payload = {
            "packet": record["summary"],
            "is_threat": corrected_verdict == "Threat",
            "attack_type": ((corrected_attack_type or label) if corrected_verdict == "Threat" else "Verified Benign")[:100],
            "severity": corrected_severity,
            "explanation": "Human-reviewed correction submitted from WireSense.",
            "validated": True,
        }
        future = self.background_io.submit(http_json, base + "/feedback", token, payload, timeout=15)
        self.feedback_pending = True

        def show_feedback_status():
            if not future.done():
                self.root.after(100, show_feedback_status)
                return
            self.feedback_pending = False
            try:
                future.result()
            except Exception as exc:
                messagebox.showwarning("Feedback saved locally", f"Local feedback was saved, but the server did not accept it:\n{exc}")
            else:
                messagebox.showinfo("WireSense", "Your review was saved locally. The server was also updated.")

        show_feedback_status()

def main():
    root = tk.Tk()
    WireSenseApp(root)
    root.mainloop()

if __name__ == "__main__":
    main()
