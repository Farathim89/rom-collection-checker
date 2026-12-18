"""Self-update from the GitHub releases: is there a newer version, download its exe (checked against GitHub's
SHA-256), and let the NEW exe put itself in place. No helper script (.cmd, PowerShell, VBScript): antivirus programs
stop hidden scripts that swap exes, and remove what they wrote - which left people without an exe. The data folder
next to the exe (settings, lists, logs) is never touched; every step goes into its update.log.

How the swap goes:
1. The running app downloads <name>.update.exe next to itself and starts it with --finish-update.
2. The new exe says it runs (a named event), and only then does the app close. If it never says so (an antivirus
   program stopped it), the app stays open and tells you.
3. The new exe waits until the app (and its one-file launcher) has exited. Then two plain renames - Windows lets a
   running exe be renamed, not deleted or overwritten: the old exe to <name>.old.exe, itself to <name>.exe. It
   starts itself under that name with --update-done.
4. That start says it's up (another named event) and removes <name>.old.exe. If it doesn't come up, the new exe
   goes back to <name>.update.exe, the old one back to <name>.exe, and the old one is started again
   (--update-failed). The old exe is never removed before the new one runs."""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

from .. import __version__
from ..portable import portable_dir

REPO = "Farathim89/rom-collection-checker"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
EXE = "ROMCollectionChecker.exe"
UA = "ROMCollectionChecker-updater"

FINISH_FLAG = "--finish-update"     # <name>.update.exe --finish-update <exe> --wait <pids> --ready <event>
DONE_FLAG = "--update-done"         # <name>.exe --update-done <event>: the new version, started by the swap
FAILED_FLAG = "--update-failed"     # <name>.exe --update-failed: the old version, started again after a failed swap
WAIT_START = 120     # s for the new exe to start (antivirus programs scan a new exe at its first start)
WAIT_CLOSE = 300     # s for the old app to close (a running scan stops first)
WAIT_UP = 600        # s for the new version to come up after the swap
EVENT_PREFIX = "Local\\ROMCollectionChecker-update-"
_download_started = threading.Event()     # leftovers cleaning keeps off the update files from then on


@dataclass
class Release:
    version: str        # "0.1.2"
    notes: str          # the release text (Markdown)
    url: str            # the exe's download link
    sha256: str         # from GitHub's asset digest ("" when GitHub gives none)
    size: int
    page: str           # the release page


def parse_version(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:4])


def newer(latest: str, current: str) -> bool:
    return parse_version(latest) > parse_version(current)


def can_update() -> bool:
    """Only the built exe replaces itself (from source there is nothing to swap)."""
    return bool(getattr(sys, "frozen", False)) and Path(sys.executable).name.lower().endswith(".exe")


def old_path(exe: Path) -> Path:
    return exe.with_name(exe.stem + ".old.exe")


def new_path(exe: Path) -> Path:
    """Where the download goes: next to the exe (same drive, so the swap is a rename)."""
    return exe.with_name(exe.stem + ".update.exe")


# -- the log ---------------------------------------------------------------------------------------------
def log_file(exe: Path | None = None) -> Path:
    """update.log in the data folder next to the exe (RomChecker-data), else in the profile's data folder."""
    folder = Path(exe or sys.executable).parent
    data = portable_dir(folder) or Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "ROMCollectionChecker"
    return data / "update.log"


def log(msg: str, exe: Path | None = None) -> None:
    f = log_file(exe)
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        if f.is_file() and f.stat().st_size > 256 * 1024:          # keep the newest half (whole lines)
            tail = f.read_bytes()[-128 * 1024:]
            f.write_bytes(tail[tail.find(b"\n") + 1:])
        with open(f, "a", encoding="utf-8") as out:
            out.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {__version__} (pid {os.getpid()})  {msg}\n")
    except OSError:
        pass


# -- Windows: named events and waiting for processes (no psutil) -----------------------------------------------
if os.name == "nt":
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    _k32.CreateEventW.restype = wintypes.HANDLE
    _k32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    _k32.OpenEventW.restype = wintypes.HANDLE
    _k32.SetEvent.argtypes = [wintypes.HANDLE]
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.WaitForSingleObject.restype = wintypes.DWORD
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD)]
else:                                                    # (the tests on other systems only parse versions)
    _k32 = None


class Event:
    """A named event one process waits for and another sets ('I run')."""

    def __init__(self, what: str) -> None:
        self.name = f"{EVENT_PREFIX}{what}-{os.getpid()}-{time.monotonic_ns()}"
        self.handle = _k32.CreateEventW(None, True, False, self.name)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())

    def is_set(self, wait_ms: int = 0) -> bool:
        return _k32.WaitForSingleObject(self.handle, wait_ms) == 0

    def close(self) -> None:
        if self.handle:
            _k32.CloseHandle(self.handle)
            self.handle = None


def signal(name: str) -> bool:
    """Sets the event another process made (only ours: the name is checked)."""
    if not name.startswith(EVENT_PREFIX):
        return False
    h = _k32.OpenEventW(0x0002, False, name)              # EVENT_MODIFY_STATE
    if not h:
        return False
    try:
        return bool(_k32.SetEvent(h))
    finally:
        _k32.CloseHandle(h)


def _image(handle) -> str:
    buf = ctypes.create_unicode_buffer(32768)
    n = wintypes.DWORD(len(buf))
    return buf.value if _k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(n)) else ""


def _open_processes(pids: list[int], exe_name: str) -> list:
    """Handles to the old app's processes (gone ones are skipped, and an id another program has by now)."""
    out = []
    for pid in pids:
        h = _k32.OpenProcess(0x00100000 | 0x1000, False, pid)     # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            continue
        img = _image(h)
        if img and os.path.basename(img).lower() != exe_name.lower():
            _k32.CloseHandle(h)
            continue
        out.append(h)
    return out


def _wait_gone(handles: list, timeout: float) -> bool:
    end = time.monotonic() + timeout
    try:
        for h in handles:
            if _k32.WaitForSingleObject(h, max(0, int((end - time.monotonic()) * 1000))) != 0:
                return False
        return True
    finally:
        for h in handles:
            _k32.CloseHandle(h)


def clean_env() -> dict[str, str]:
    """The exe started must not inherit this one-file exe's own variables, or it looks for this run's (by then
    deleted) unpack folder: "Failed to load Python DLL ...\\_MEIxxxx\\python310.dll"."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("_MEI", "_PYI", "PYINSTALLER"))}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def start(exe: Path, *args: str) -> subprocess.Popen:
    """Starts the exe on its own (not tied to this process, which is about to end)."""
    return subprocess.Popen([str(exe), *args], cwd=str(exe.parent), env=clean_env(), close_fds=True,  # noqa: S603
                            creationflags=0x00000008 | 0x00000200)    # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP


# -- GitHub --------------------------------------------------------------------------------------------------
def latest(timeout: float = 20) -> Release | None:
    req = urllib.request.Request(API, headers={"User-Agent": UA, "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:   # noqa: S310 - fixed https host
        data = json.loads(r.read().decode("utf-8"))
    asset = next((a for a in data.get("assets") or [] if a.get("name") == EXE), None)
    if not asset:
        return None
    digest = str(asset.get("digest") or "")
    return Release(str(data.get("tag_name", "")).lstrip("v"), data.get("body") or "", asset["browser_download_url"],
                   digest.split(":", 1)[1].lower() if digest.startswith("sha256:") else "", int(asset.get("size") or 0),
                   data.get("html_url") or f"https://github.com/{REPO}/releases")


def download(rel: Release, to: Path, progress=lambda done, total: None, stop=lambda: False) -> Path:
    """The new exe next to the running one as <name>.update.exe (same drive: the swap is a rename)."""
    _download_started.set()
    tmp = to.with_name(to.name + ".part")
    h = hashlib.sha256()
    req = urllib.request.Request(rel.url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:   # noqa: S310
        total = int(r.headers.get("Content-Length") or rel.size or 0)
        done = 0
        while True:
            if stop():
                raise InterruptedError("stopped")
            chunk = r.read(256 * 1024)
            if not chunk:
                break
            f.write(chunk)
            h.update(chunk)
            done += len(chunk)
            progress(done, total)
    if rel.size and done != rel.size:
        tmp.unlink(missing_ok=True)
        raise OSError(f"the download is {done} bytes, the release says {rel.size}")
    if rel.sha256 and h.hexdigest() != rel.sha256:
        tmp.unlink(missing_ok=True)
        raise OSError("the download doesn't match GitHub's checksum - not installed")
    tmp.replace(to)
    log(f"downloaded {rel.version} as {to.name} ({done} bytes, sha256 {'checked' if rel.sha256 else 'not given'})")
    return to


# -- 1-2: the running app hands over to the new exe --------------------------------------------------------
class Handoff:
    """The new exe starting (install()). state(): 'ready' once it runs and waits for this app to close - then
    close; 'gone' when it ended first, 'timeout' when it never answered, else 'waiting'."""

    def __init__(self, proc: subprocess.Popen, ready: Event, new_exe: Path) -> None:
        self.proc, self.ready, self.new_exe = proc, ready, new_exe
        self.end = time.monotonic() + WAIT_START

    def state(self) -> str:
        if self.ready.is_set():
            return "ready"
        if self.proc.poll() is not None:
            return "gone"
        return "timeout" if time.monotonic() > self.end else "waiting"

    def give_up(self) -> str:
        """The new exe didn't come up: it's ended if still there (it changes nothing before this app has closed)
        and its download removed. Returns why, for the message."""
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                pass
            why = f"the new version didn't start within {WAIT_START} s"
        else:
            why = f"the new version ended right away (exit code {self.proc.returncode})"
        self.ready.close()
        try:
            self.new_exe.unlink(missing_ok=True)
        except OSError:
            pass
        log(f"update not started: {why} - an antivirus program may have stopped it; {__version__} stays")
        return why


def install(new_exe: Path) -> Handoff:
    """Starts the downloaded exe to finish the update (OSError when it can't start). The caller closes the app
    once the handoff is 'ready'."""
    exe = Path(sys.executable)
    pids = [os.getpid()]
    parent = os.getppid()                      # a one-file exe runs as two processes: its launcher and this one
    launcher = _open_processes([parent], exe.name) if parent else []
    if launcher:
        pids.append(parent)
        _k32.CloseHandle(launcher[0])
    ready = Event("ready")
    try:
        proc = start(new_exe, FINISH_FLAG, str(exe), "--wait", ",".join(map(str, pids)), "--ready", ready.name)
    except OSError as e:
        ready.close()
        log(f"couldn't start {new_exe.name}: {e} - {__version__} stays")
        try:
            new_exe.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    log(f"started {new_exe.name} (pid {proc.pid}) to finish the update; this app closes once it runs")
    return Handoff(proc, ready, new_exe)


# -- 3-4: the new exe puts itself in place ----------------------------------------------------------------
def _arg(argv: list[str], flag: str) -> str:
    i = argv.index(flag)
    if i + 1 >= len(argv):
        raise ValueError(f"{flag} without a value")
    return argv[i + 1]


def _move(src: Path, dst: Path, tries: int = 20) -> None:
    """A rename, tried for 10 s (an antivirus program may still be reading the file)."""
    for i in range(tries):
        try:
            os.replace(src, dst)
            return
        except FileNotFoundError:
            raise
        except OSError:
            if i == tries - 1:
                raise
            time.sleep(0.5)


def finish(argv: list[str]) -> int:
    """<name>.update.exe --finish-update: wait for the old app to close, then swap() (no window)."""
    me = Path(sys.executable)
    try:
        target = Path(_arg(argv, FINISH_FLAG))
        pids = [int(p) for p in _arg(argv, "--wait").split(",") if p.strip()] if "--wait" in argv else []
        ready = _arg(argv, "--ready") if "--ready" in argv else ""
    except ValueError as e:
        log(f"update: bad command line ({e}) - nothing changed", me)
        return 2
    # only <name>.update.exe next to <name>.exe swaps itself in (nothing else is ever renamed)
    if (target.suffix.lower() != ".exe" or me.name.lower() != new_path(target).name.lower()
            or os.path.normcase(os.path.abspath(me.parent)) != os.path.normcase(os.path.abspath(target.parent))):
        log(f"update: {me.name} doesn't replace {target} - nothing changed", target)
        return 2
    handles = _open_processes(pids, target.name)
    if ready and not signal(ready):
        log("update: couldn't tell the app that started this one that it runs (is it gone?)", target)
    log(f"update: waiting for {target.name} to close", target)
    if not _wait_gone(handles, WAIT_CLOSE):
        log(f"update: {target.name} is still open after {WAIT_CLOSE} s - nothing changed, it stays as it is", target)
        return 1
    try:
        return swap(me, target)
    except Exception as e:  # noqa: BLE001 - whatever went wrong, the old exe must be there and running
        log(f"update failed: {type(e).__name__}: {e}", target)
        old = old_path(target)
        if not target.exists() and old.exists():
            try:
                _move(old, target)
                start(target, FAILED_FLAG)
                log("put the old version back and started it again", target)
            except OSError as e2:
                log(f"couldn't put {old.name} back: {e2} - start it yourself", target)
        return 1


def swap(me: Path, target: Path, run=start, wait_up: float = WAIT_UP) -> int:
    """me (the new exe) becomes target; the old exe is kept as <name>.old.exe until the new one runs, and is put
    back and started again on any failure."""
    old = old_path(target)
    had_old, placed = target.exists(), False

    def roll_back(why: str) -> int:
        log(f"update failed: {why}", target)
        try:
            if placed and target.exists():
                _move(target, me)                        # the new exe out of the way again
            if had_old:
                _move(old, target)                       # and the old one back
        except OSError as e:
            log(f"couldn't put the old version back as {target.name}: {e}", target)
        back = target if target.exists() else old
        if back.exists():
            try:
                run(back, FAILED_FLAG)
                log(f"started the old version again ({back.name})", target)
            except OSError as e:
                log(f"couldn't start {back.name}: {e} - start it yourself", target)
        return 1

    if had_old:
        try:
            _move(target, old)
        except OSError as e:
            had_old = False                              # still in its place: nothing to put back
            return roll_back(f"couldn't rename {target.name} to {old.name}: {e}")
    try:
        _move(me, target)
        placed = True
    except OSError as e:
        return roll_back(f"couldn't rename {me.name} to {target.name}: {e}")
    log(f"renamed {target.name} -> {old.name} and {me.name} -> {target.name}; starting it", target)
    up = None
    try:
        try:
            up = Event("up")
            proc = run(target, DONE_FLAG, up.name)
        except OSError as e:
            return roll_back(f"the new version couldn't start: {e}")
        end = time.monotonic() + wait_up
        while not up.is_set(250):
            if proc.poll() is not None:
                return roll_back(f"the new version ended (exit code {proc.returncode}) before it was up")
            if time.monotonic() > end:
                log(f"the new version hasn't come up in {wait_up:.0f} s; {old.name} stays until it does", target)
                return 1
        log("update done: the new version runs", target)
        return 0
    finally:
        if up is not None:
            up.close()


# -- after a start -----------------------------------------------------------------------------------------
def after_start(argv: list[str]) -> None:
    """Called once the window shows: after a swap, tell it this version runs; then remove what earlier updates
    left (the old exe, a download, the .cmd helper older versions used)."""
    if not can_update():
        return
    exe = Path(sys.executable)
    if DONE_FLAG in argv:
        try:
            signal(_arg(argv, DONE_FLAG))
        except ValueError:
            pass
        log(f"{exe.name} {__version__} is up", exe)
    threading.Thread(target=clean_leftovers, args=(exe,), daemon=True).start()


def clean_leftovers(exe: Path, tries: int = 30, pause: float = 2.0) -> list[Path]:
    """Removes them, retrying for a minute while one is still in use (the swap's process ending, a virus scan).
    Returns what it couldn't remove."""
    new = new_path(exe)
    files = [old_path(exe), new, new.with_name(new.name + ".part"),
             exe.with_name(exe.name + ".new"), exe.with_name(exe.name + ".new.part"),     # older versions' names
             Path(tempfile.gettempdir()) / "romchecker-update.cmd"]
    left = [p for p in files if p.exists() and p != exe]
    for i in range(tries):
        for p in list(left):
            if _download_started.is_set() and p.name.startswith(new.name):
                left.remove(p)                            # an update is downloading now: its files stay
                continue
            try:
                p.unlink()
                log(f"removed {p.name}", exe)
            except FileNotFoundError:
                pass
            except OSError:
                continue
            left.remove(p)
        if not left or i == tries - 1:
            break
        time.sleep(pause)
    for p in left:
        log(f"couldn't remove {p.name} (in use) - the next start tries again", exe)
    return left
