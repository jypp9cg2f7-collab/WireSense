"""Local, bounded capture using Wireshark's privilege-separated dumpcap."""
from collections import Counter
from pathlib import Path
import os
import re
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time

MAC = sys.platform == "darwin"
WINDOWS = sys.platform == "win32"
if MAC:
    SETUP = "Install Wireshark and its ChmodBPF package, then sign in again."
elif WINDOWS:
    SETUP = "Install Wireshark with Npcap and check that your account has capture permission."
else:
    SETUP = "Install Wireshark’s dumpcap and enable capture permissions for your user, then sign in again."
IP_PROTOCOLS = {6: "TCP", 17: "UDP", 1: "ICMP", 58: "ICMPv6"}
LINK_OFFSETS = {0: 4, 108: 4, 101: 0, 228: 0, 229: 0}


def tool(name):
    if WINDOWS:
        for key in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
            folder = os.environ.get(key)
            if folder and Path(folder).is_absolute():
                candidate = Path(folder) / "Wireshark" / f"{name}.exe"
                if candidate.is_file():
                    return str(candidate)
        return None
    install_dirs = ("/Applications/Wireshark.app/Contents/MacOS", "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin")
    for folder in (*install_dirs, *os.get_exec_path()):
        directory = Path(folder)
        if not directory.is_absolute():
            continue
        path = directory / name
        try:
            candidate = path.resolve(strict=True)
            mode = candidate.stat().st_mode
            if not stat.S_ISREG(mode) or mode & stat.S_IWOTH or not os.access(candidate, os.X_OK):
                continue
            if any(parent.stat().st_mode & stat.S_IWOTH for parent in (*path.parents, *candidate.parents)):
                continue
        except (OSError, RuntimeError):
            continue
        return str(candidate)
    return None


def interfaces():
    binary = tool("dumpcap")
    if not binary:
        raise RuntimeError(SETUP)
    try:
        options = {"creationflags": subprocess.CREATE_NO_WINDOW} if WINDOWS else {}
        result = subprocess.run([binary, "-D"], capture_output=True, text=True, errors="replace", timeout=8, **options)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("Could not list capture interfaces. " + SETUP) from exc
    local = set() if WINDOWS else {name for _, name in socket.if_nameindex()}
    devices = {}
    for line in result.stdout.splitlines():
        match = re.match(r"^\d+\. (\S+)(.*)", line)
        if not match:
            continue
        name, description = match.groups()
        if WINDOWS:
            if re.fullmatch(r"\\Device\\NPF_(?:\{[a-f0-9-]{36}\}|Loopback)", name, re.IGNORECASE):
                label = f"{description.strip().strip('()')} · {name}" if description.strip() else name
                devices[label] = name
        elif name in local:
            devices[name + description] = name
    if not devices or result.returncode:
        raise RuntimeError("No accessible interfaces. " + SETUP)
    return devices


def protocol(frame, link):
    if link == 1:
        offset = 14
        while frame[offset-2:offset] in (b"\x81\x00", b"\x88\xa8"):
            offset += 4
        kind = frame[offset-2:offset]
    elif link in (113, 276):
        offset = 16 if link == 113 else 20
        kind = frame[14:16] if link == 113 else frame[:2]
    else:
        offset = LINK_OFFSETS.get(link)
        kind = None
    if kind == b"\x08\x06":
        return "ARP"
    if kind is not None and kind not in (b"\x08\x00", b"\x86\xdd"):
        return "Other"
    if offset is None or len(frame) < offset + 10:
        return "Other"
    version = frame[offset] >> 4
    if version not in (4, 6):
        return "Other"
    number = frame[offset + (9 if version == 4 else 6)]
    return IP_PROTOCOLS.get(number, "Other")


class Capture:
    def __init__(self):
        self.stop = threading.Event()
        self.stats = (0, 0, {})
        self.error = ""
        self.warning = ""
        self.path = None
        self.started = None
        self.finished = None
        self.thread = None

    def start(self, interface):
        if self.thread is not None:
            raise RuntimeError("Create a new capture for each session.")
        self.launched = time.monotonic()
        self.thread = threading.Thread(target=self._run, args=(interface,), name="WireSense capture")
        self.thread.start()

    def _run(self, interface):
        try:
            binary = tool("dumpcap")
            if not binary:
                raise RuntimeError(SETUP)
            with tempfile.TemporaryDirectory(prefix="wiresense-") as folder:
                # Export from a private directory only after the writer has stopped.
                path = Path(folder) / "session.pcap"
                command = [binary, "-i", interface, "-p", "-P", "-w", str(path),
                           "-a", "filesize:24000", "-c", "250000", "-a", "duration:900", "-q"]
                options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if WINDOWS else {}
                with tempfile.TemporaryFile() as errors:
                    with subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=errors, **options) as process:
                        try:
                            self._watch(process, path)
                        finally:
                            if process.poll() is None:
                                process.kill()
                                process.wait()
                    requested_exit = self.stop.is_set() and (
                        process.returncode == -signal.SIGINT if not WINDOWS
                        else self.warning or process.returncode == 0xC000013A
                    )
                    if process.returncode and not requested_exit:
                        errors.seek(0)
                        detail = errors.read(2048).decode(errors="replace").strip().splitlines()
                        raise RuntimeError((detail[-1][:115] + " " if detail else "") + SETUP)
                if self.stats[0]:
                    self.storage = tempfile.TemporaryDirectory(prefix="wiresense-review-")
                    self.path = Path(self.storage.name) / time.strftime("Capture-%Y%m%d-%H%M%S.pcap")
                    path.replace(self.path)
        except Exception as exc:
            self.path = None
            self.error = str(exc)
        finally:
            self.finished = time.monotonic()

    def _watch(self, process, path):
        offset = count = total = 0
        counts = Counter()
        stopping = None
        while True:
            done = process.poll() is not None
            now = time.monotonic()
            if not done and self.stop.is_set():
                if stopping is None:
                    stopping = now
                    try:
                        process.send_signal(signal.CTRL_BREAK_EVENT if WINDOWS else signal.SIGINT)
                    except ProcessLookupError:
                        pass
                    except OSError:
                        if not WINDOWS:
                            raise
                        self._force_stop_windows(process)
                elif now - stopping > 3:
                    if WINDOWS:
                        self._force_stop_windows(process)
                    else:
                        try:
                            process.kill()
                        except ProcessLookupError:
                            pass
            if path.exists():
                with path.open("rb") as stream:
                    stream.seek(offset)
                    if not offset:
                        header = stream.read(24)
                        if len(header) == 24:
                            endian = {b"\xd4\xc3\xb2\xa1": "<", b"\xa1\xb2\xc3\xd4": ">",
                                      b"\x4d\x3c\xb2\xa1": "<", b"\xa1\xb2\x3c\x4d": ">"}.get(header[:4])
                            if not endian:
                                raise ValueError("Unexpected capture format. Update Wireshark and retry.")
                            link = struct.unpack_from(endian + "I", header, 20)[0] & 65535
                            record = struct.Struct(endian + "IIII")
                            self.started = now
                            offset = 24
                    while offset:
                        header = stream.read(16)
                        if len(header) != 16:
                            break
                        _, _, size, wire_size = record.unpack(header)
                        if size > 16 * 1024 * 1024:
                            raise ValueError("Invalid packet length.")
                        frame = stream.read(size)
                        if len(frame) != size:
                            break
                        offset += 16 + size
                        counts[protocol(frame, link)] += 1
                        total += wire_size
                        count += 1
                    self.stats = count, total, dict(counts)
            if done:
                if path.exists() and path.stat().st_size != offset:
                    if WINDOWS and self.warning:
                        with path.open("r+b") as stream:
                            stream.truncate(offset)
                    else:
                        raise ValueError("Capture ended with an incomplete packet. Try again.")
                return
            if not self.started and now - self.launched > 12:
                raise RuntimeError("Capture could not start. " + SETUP)
            time.sleep(.2)

    def _force_stop_windows(self, process):
        try:
            process.kill()
        except ProcessLookupError:
            return
        self.warning = "Capture stopped with only complete packets retained. The last buffered packets may be missing."
