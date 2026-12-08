"""Local foreground activity timing for Codex, editors, and brief review windows.

Only process names and Windows' last-input timestamp are read. Unknown apps are
timed only during a recent, bounded Codex response-review window. No window title,
screen, keystroke, mouse position, or entered text is collected.
"""
from __future__ import annotations

import ctypes
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from .codex_history import latest_response_complete, latest_session_info


# The Windows desktop Codex client currently runs under ChatGPT.exe on this machine.
CODEX_PROCESSES = {"codex.exe", "codex", "chatgpt.exe", "chatgpt"}
EDITOR_PROCESSES = {
    "code.exe", "cursor.exe", "windsurf.exe", "devenv.exe", "idea64.exe",
    "pycharm64.exe", "webstorm64.exe", "sublime_text.exe", "notepad++.exe",
    "zed.exe", "atom.exe", "rider64.exe", "goland64.exe", "fleet.exe",
}
ACTIVE_IDLE_SECONDS = 20
REVIEW_ESTIMATE_LIMIT_SECONDS = 300
SESSION_ASSOCIATION_SECONDS = 7200
FLUSH_SECONDS = 20


def _utc_now():
    return datetime.now(timezone.utc)


class _LastInputInfo(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]


class ForegroundActivityTracker:
    def __init__(self, path: str | Path, poll_seconds: float = 2.0):
        self.path = Path(path)
        self.poll_seconds = poll_seconds
        self.supported = os.name == "nt"
        self._thread = None
        self._stop = threading.Event()
        self._write_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._current = {"app": None, "category": None, "session_id": None, "idle_seconds": None, "foreground_process": None}
        self._segment = None
        self._last_session_id = None
        self._last_session_updated_at = None
        self._last_session_check = 0.0
        self._last_codex_foreground = 0.0
        self._codex_complete = False
        self._completed_session_id = None
        self._completed_session_updated_at = None
        self._response_completed_tick = None
        self._error = None
        if self.supported:
            self._user32 = ctypes.windll.user32
            self._kernel32 = ctypes.windll.kernel32
            self._user32.GetForegroundWindow.restype = ctypes.c_void_p
            self._user32.GetWindowThreadProcessId.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint))
            self._user32.GetWindowThreadProcessId.restype = ctypes.c_uint
            self._user32.GetLastInputInfo.argtypes = (ctypes.POINTER(_LastInputInfo),)
            self._user32.GetLastInputInfo.restype = ctypes.c_bool
            self._kernel32.OpenProcess.argtypes = (ctypes.c_uint, ctypes.c_bool, ctypes.c_uint)
            self._kernel32.OpenProcess.restype = ctypes.c_void_p
            self._kernel32.QueryFullProcessImageNameW.argtypes = (
                ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_wchar), ctypes.POINTER(ctypes.c_uint)
            )
            self._kernel32.QueryFullProcessImageNameW.restype = ctypes.c_bool
            self._kernel32.GetTickCount.restype = ctypes.c_uint
            self._kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
            self._kernel32.CloseHandle.restype = ctypes.c_bool

    def start(self):
        if not self.supported or (self._thread and self._thread.is_alive()):
            return
        self._thread = threading.Thread(target=self._run, name="roi-activity-tracker", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
        self._close_segment()

    def status(self):
        with self._state_lock:
            return {"supported": self.supported, "enabled": bool(self._thread and self._thread.is_alive()),
                    "error": self._error, **self._current}

    def _foreground_process(self):
        hwnd = self._user32.GetForegroundWindow()
        if not hwnd:
            return None
        pid = ctypes.c_uint()
        self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return None
        handle = self._kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            size = ctypes.c_uint(32768)
            buffer = ctypes.create_unicode_buffer(size.value)
            if not self._kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                return None
            return Path(buffer.value).name.lower()
        finally:
            self._kernel32.CloseHandle(handle)

    def _idle_seconds(self):
        info = _LastInputInfo()
        info.cbSize = ctypes.sizeof(info)
        if not self._user32.GetLastInputInfo(ctypes.byref(info)):
            return None
        tick = self._kernel32.GetTickCount()
        return ((tick - info.dwTime) & 0xFFFFFFFF) / 1000.0

    def _sample(self):
        if not self.supported:
            return None
        process = self._foreground_process()
        idle = self._idle_seconds()
        now_tick = time.monotonic()
        if now_tick - self._last_session_check >= 15:
            latest = latest_session_info()
            if latest:
                was_complete = self._codex_complete
                self._last_session_id, self._last_session_updated_at = latest
                self._codex_complete = latest_response_complete(self._last_session_id)
                marker = (self._last_session_id, self._last_session_updated_at)
                if self._codex_complete:
                    if not was_complete or marker != (self._completed_session_id, self._completed_session_updated_at):
                        self._completed_session_id, self._completed_session_updated_at = marker
                        try:
                            updated = datetime.fromisoformat((self._last_session_updated_at or "").replace("Z", "+00:00"))
                            age = (_utc_now() - updated).total_seconds()
                            self._response_completed_tick = now_tick - max(0.0, age) if 0 <= age <= REVIEW_ESTIMATE_LIMIT_SECONDS else None
                        except ValueError:
                            self._response_completed_tick = None
                else:
                    self._response_completed_tick = None
                    self._completed_session_id, self._completed_session_updated_at = marker
            self._last_session_check = now_tick
        is_codex = process in CODEX_PROCESSES or bool(process and "codex" in process)
        is_editor = process in EDITOR_PROCESSES
        if is_codex:
            app = "Codex"
            self._last_codex_foreground = now_tick
        elif is_editor:
            app = process.removesuffix(".exe")
        elif process and self._response_completed_tick is not None and now_tick - self._response_completed_tick <= REVIEW_ESTIMATE_LIMIT_SECONDS:
            # Results are often opened in a standalone app. During the short,
            # bounded post-response window, observe only foreground process
            # timing and never the app's title or content.
            app = "其他软件"
        else:
            app = None
        response_window = (self._response_completed_tick is not None and
                           now_tick - self._response_completed_tick <= REVIEW_ESTIMATE_LIMIT_SECONDS)
        if app == "Codex":
            if idle is not None and idle <= ACTIVE_IDLE_SECONDS:
                category = "human_active"
            elif response_window and idle is not None and idle <= REVIEW_ESTIMATE_LIMIT_SECONDS:
                category = "review_estimate"
            else:
                category = None
        elif is_editor:
            if idle is not None and idle <= ACTIVE_IDLE_SECONDS:
                category = "human_active"
            elif response_window and idle is not None and idle <= REVIEW_ESTIMATE_LIMIT_SECONDS:
                category = "review_estimate"
            else:
                category = "human_active" if idle is not None and idle <= 90 else None
        elif app == "其他软件" and response_window and idle is not None:
            category = ("human_active" if idle <= ACTIVE_IDLE_SECONDS else
                        "review_estimate" if idle <= REVIEW_ESTIMATE_LIMIT_SECONDS else None)
        else:
            category = None
        index_is_recent = False
        if self._last_session_updated_at:
            try:
                updated = datetime.fromisoformat(self._last_session_updated_at.replace("Z", "+00:00"))
                index_is_recent = 0 <= (_utc_now() - updated).total_seconds() <= SESSION_ASSOCIATION_SECONDS
            except ValueError:
                pass
        recent_codex_focus = now_tick - self._last_codex_foreground <= SESSION_ASSOCIATION_SECONDS
        session_id = self._last_session_id if app == "Codex" or (app and (index_is_recent or recent_codex_focus)) else None
        with self._state_lock:
            self._current = {"app": app, "category": category, "session_id": session_id,
                             "idle_seconds": round(idle, 1) if idle is not None else None,
                             "foreground_process": process}
        if not app or not category:
            return None
        return {"app": app, "category": category, "session_id": session_id}

    def _run(self):
        while not self._stop.is_set():
            try:
                self._error = None
                sample = self._sample()
                now = _utc_now()
                if sample is None:
                    self._close_segment(now)
                elif self._segment is None or any(self._segment[k] != sample[k] for k in sample):
                    self._close_segment(now)
                    self._segment = {**sample, "started_at": now, "last_flush": now}
                elif (now - self._segment["last_flush"]).total_seconds() >= FLUSH_SECONDS:
                    self._flush_segment(now)
            except (OSError, AttributeError, ctypes.ArgumentError) as exc:
                self._close_segment(_utc_now())
                self._error = str(exc)
            self._stop.wait(self.poll_seconds)

    def _close_segment(self, ended_at=None):
        if self._segment is not None:
            self._flush_segment(ended_at or _utc_now())
            self._segment = None

    def _flush_segment(self, ended_at):
        segment = self._segment
        if not segment:
            return
        started = segment["last_flush"]
        seconds = max(0.0, (ended_at - started).total_seconds())
        if seconds >= 0.5:
            row = {"session_id": segment["session_id"], "association": "session" if segment["session_id"] else "unassigned",
                   "app": segment["app"],
                   "category": segment["category"], "started_at": started.isoformat(timespec="seconds"),
                   "ended_at": ended_at.isoformat(timespec="seconds"), "seconds": round(seconds, 2),
                   "basis": "windows_foreground_and_idle_timer"}
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self._write_lock, self.path.open("a", encoding="utf-8", newline="\n") as stream:
                    stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
            except OSError as exc:
                self._error = str(exc)
        segment["last_flush"] = ended_at
