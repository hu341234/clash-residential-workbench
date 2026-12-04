# -*- coding: utf-8 -*-
"""住宅IP配置工作台无黑框桌面生命周期启动器 (launcher.pyw)

随开随启、单实例置顶、关闭窗口自动关停本地 HTTP 服务，零后台孤儿进程残留。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes
import json
import os
import socket
import subprocess
import sys
import time
import traceback
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def _resolve_python_exe() -> str:
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        cand = exe.with_name("python.exe")
        if cand.exists():
            return str(cand)
    return str(exe)


PYTHON_EXE = _resolve_python_exe()
SERVER_SCRIPT = BASE_DIR / "server.py"
RUNTIME_FILE = BASE_DIR / "runtime.json"
LOG_FILE = BASE_DIR / "launcher.log"
UI_PROFILE_DIR = BASE_DIR / "ui-app-profile"

APP_TITLE_KEYWORD = "住宅IP配置工作台"
MUTEX_NAME = "Local\\ClashResidentialWorkbench_Mutex"
ERROR_ALREADY_EXISTS = 183
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
kernel32_err = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32_err.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
kernel32_err.CreateMutexW.restype = ctypes.c_void_p
WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)


def log(msg: str) -> None:
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(f"[{ts}] [PID {os.getpid()}] {msg}\n")
    except Exception:
        pass


def get_current_desktop_name() -> str:
    try:
        hdesk = user32.GetThreadDesktop(kernel32.GetCurrentThreadId())
        if not hdesk:
            return ""
        buf = ctypes.create_unicode_buffer(256)
        needed = ctypes.wintypes.DWORD(0)
        if user32.GetUserObjectInformationW(hdesk, 2, buf, ctypes.sizeof(buf), ctypes.byref(needed)):
            return buf.value
    except Exception:
        pass
    return ""


def find_edge_exe() -> str | None:
    for p in (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ):
        if os.path.exists(p):
            return p
    return None


def pick_port(preferred: int = 18836) -> int:
    for pt in range(preferred, preferred + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", pt))
                return pt
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def ping_server(port: int) -> bool:
    try:
        with NO_PROXY_OPENER.open(f"http://127.0.0.1:{port}/api/ping", timeout=1.2) as r:
            return r.status == 200
    except Exception:
        return False


def find_app_hwnds(port: int = 0) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []

    def _cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value
        if APP_TITLE_KEYWORD in title or (port > 0 and f"127.0.0.1:{port}" in title):
            found.append((hwnd, title))
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return found


def bring_to_front(hwnd: int) -> None:
    try:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)
        user32.SetForegroundWindow(hwnd)
    except Exception:
        pass


def launch_app_window(port: int) -> subprocess.Popen | None:
    edge = find_edge_exe()
    if not edge:
        return None
    UI_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    first_run = UI_PROFILE_DIR / "First Run"
    if not first_run.exists():
        try:
            first_run.write_bytes(b"")
        except Exception:
            pass
    url = f"http://127.0.0.1:{port}/"
    args = [
        edge,
        f"--user-data-dir={UI_PROFILE_DIR}",
        f"--app={url}",
        "--new-window",
        "--window-size=1100,840",
        "--no-first-run",
        "--no-proxy-server",
        "--no-default-browser-check",
        "--disable-background-mode",
        "--disable-component-update",
        "--disable-extensions",
        "--disable-sync",
        "--disable-features=msEdgeFre,msImplicitSignin,EdgeVisualSearch,Translate",
    ]
    return subprocess.Popen(
        args,
        cwd=str(BASE_DIR),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def kill_tree(pid: int) -> None:
    if pid <= 0 or pid == os.getpid():
        return
    try:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
            check=False,
        )
    except Exception:
        pass


def main() -> int:
    desk_name = get_current_desktop_name()
    if desk_name and desk_name.lower() != "default" and "--allow-non-default-desktop" not in sys.argv:
        log(f"拒绝在非交互桌面 ({desk_name}) 启动 GUI")
        return 2

    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ClashResidentialWorkbench.App")
    except Exception:
        pass

    mutex = None
    try:
        mutex = kernel32_err.CreateMutexW(None, False, MUTEX_NAME)
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            hwnds = find_app_hwnds()
            if hwnds:
                bring_to_front(hwnds[0][0])
                return 0
            return 0

        port = pick_port(18836)
        srv_log = open(BASE_DIR / "server.log", "a", encoding="utf-8")
        srv_proc: subprocess.Popen | None = None
        app_proc: subprocess.Popen | None = None
        try:
            srv_proc = subprocess.Popen(
                [PYTHON_EXE, "-B", "-X", "utf8", str(SERVER_SCRIPT), "--port", str(port)],
                cwd=str(BASE_DIR),
                stdin=subprocess.DEVNULL,
                stdout=srv_log,
                stderr=srv_log,
                creationflags=CREATE_NO_WINDOW,
            )
            RUNTIME_FILE.write_text(
                json.dumps({"port": port, "server_pid": srv_proc.pid, "launcher_pid": os.getpid()}, indent=2),
                encoding="utf-8",
            )

            ready = False
            for _ in range(60):
                if srv_proc.poll() is not None:
                    break
                if ping_server(port):
                    ready = True
                    break
                time.sleep(0.15)
            if not ready:
                log("后端未就绪")
                return 1

            app_proc = launch_app_window(port)
            if app_proc is None:
                log("未找到 msedge.exe")
                return 1

            saw_window = False
            for _ in range(48):
                hwnds = find_app_hwnds(port)
                if hwnds:
                    saw_window = True
                    bring_to_front(hwnds[0][0])
                    break
                if app_proc.poll() is not None:
                    break
                time.sleep(0.25)

            wait_start = time.monotonic()
            while True:
                time.sleep(0.5)
                hwnds = find_app_hwnds(port)
                if hwnds:
                    saw_window = True
                    continue
                if saw_window:
                    time.sleep(0.7)
                    if not find_app_hwnds(port):
                        break
                elif app_proc.poll() is not None:
                    break
                elif time.monotonic() - wait_start > 15.0:
                    break

            try:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/shutdown",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with NO_PROXY_OPENER.open(req, timeout=3.0):
                    pass
            except Exception:
                pass

            for _ in range(20):
                if srv_proc.poll() is not None:
                    break
                time.sleep(0.1)
            return 0
        finally:
            if app_proc is not None and app_proc.poll() is None:
                kill_tree(app_proc.pid)
            if srv_proc is not None and srv_proc.poll() is None:
                kill_tree(srv_proc.pid)
            RUNTIME_FILE.unlink(missing_ok=True)
            try:
                srv_log.close()
            except Exception:
                pass
    except Exception:
        log("FATAL:\n" + traceback.format_exc())
        return 1
    finally:
        if mutex:
            try:
                kernel32.ReleaseMutex(mutex)
                kernel32.CloseHandle(mutex)
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
