"""
Pixel Photos — фоновое приложение в системном трее Windows (без окна CMD).

Работает в сессии пользователя (поэтому корректно открывается окно входа в Google Chrome
и доступны диски/сетевые папки пользователя — в отличие от службы LocalSystem в Session 0).

Возможности:
- сам запускает скрытый сервер app.py (python с CREATE_NO_WINDOW) и следит за ним (watchdog);
- меню трея: открыть страницу в браузере по умолчанию (двойной клик — тоже), статус заданий,
  обновить с GitHub и перезапустить, перезапустить сервер, автозагрузка Windows, ПКМ, выход;
- режим --takeover: берёт управление на себя, останавливая ранее запущенный из консоли app.py
  (PID берётся из data/server.pid, если это процесс app.py этого проекта);
- один экземпляр (mutex): повторный запуск просто открывает страницу в браузере.
"""

import argparse
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from backend.core import updater  # noqa: E402
from backend.core.server_control import SystemIntegration, get_pythonw, process_alive  # noqa: E402

PORT = int(os.environ.get("GP_PORT", "5000"))
LOCAL_URL = f"http://127.0.0.1:{PORT}"
SUPERVISOR_FILE = BASE_DIR / "data" / "supervisor.json"
SERVER_PID_FILE = BASE_DIR / "data" / "server.pid"
TRAY_LOG = BASE_DIR / "logs" / "tray.log"


def _log(msg: str) -> None:
    try:
        TRAY_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(TRAY_LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except Exception:  # noqa: BLE001
        pass


def _server_ready() -> bool:
    try:
        with urllib.request.urlopen(f"{LOCAL_URL}/api/update/ping", timeout=1.0) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


class TraySupervisor:
    def __init__(self, takeover: bool = False):
        self.takeover = takeover
        self.sysint = SystemIntegration(BASE_DIR)
        self.child = None
        self.owns_child = False
        self.stopping = False
        self.lock = threading.Lock()
        self.status_text = "Сервер запускается..."
        self.icon = None
        self._restart_lock = threading.Lock()

    def start_child(self) -> None:
        with self.lock:
            if self.stopping or self.child is not None:
                return
            logs_dir = BASE_DIR / "logs"
            logs_dir.mkdir(exist_ok=True)
            log_f = open(logs_dir / "server.log", "ab")
            env = dict(os.environ)
            env["GP_SUPERVISED"] = "1"
            env["GP_SUPERVISOR_PID"] = str(os.getpid())
            env.pop("GP_HOST", None)  # пусть app.py берёт host из настроек (LAN или 127.0.0.1)
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            exe = sys.executable
            if exe.lower().endswith("pythonw.exe"):
                candidate = str(Path(exe).with_name("python.exe"))
                if Path(candidate).is_file():
                    exe = candidate
            proc = subprocess.Popen(
                [exe, str(BASE_DIR / "app.py")],
                cwd=str(BASE_DIR),
                stdout=log_f,
                stderr=subprocess.STDOUT,
                env=env,
                creationflags=creationflags,
            )
            self.child = proc
            self.owns_child = True
            _log(f"Started server child pid={proc.pid}")

    def _wait_old_server_exit_and_takeover(self) -> None:
        """Безопасно останавливает предыдущий сервер только по PID из data/server.pid (если это наш app.py)."""
        old_pid = None
        try:
            if SERVER_PID_FILE.exists():
                old_pid = int(SERVER_PID_FILE.read_text(encoding="utf-8").strip())
        except Exception:  # noqa: BLE001
            pass
        stopped = False
        if old_pid and old_pid != os.getpid() and process_alive(old_pid):
            try:
                res = subprocess.run(
                    ["powershell.exe", "-NoProfile", "-Command",
                     f"(Get-CimInstance Win32_Process -Filter 'ProcessId={old_pid}').CommandLine"],
                    capture_output=True, text=True, timeout=10,
                )
                cmdline = (res.stdout or "").strip()
                if "app.py" in cmdline:
                    _log(f"Takeover: stopping previous app.py pid={old_pid}")
                    subprocess.run(["taskkill", "/PID", str(old_pid), "/T", "/F"], capture_output=True, timeout=10)
                    stopped = True
            except Exception as exc:  # noqa: BLE001
                _log(f"Takeover warning: {exc}")

        if stopped:
            deadline = time.time() + 15
            while time.time() < deadline and _server_ready():
                time.sleep(0.3)

    def watchdog_loop(self) -> None:
        last_status_poll = 0.0
        rapid_failures = 0
        last_start_ts = time.time()

        while not self.stopping:
            try:
                now = time.time()
                # Heartbeat супервизора, чтобы сервер знал, что его перезапуск подхватит watchdog
                try:
                    SUPERVISOR_FILE.parent.mkdir(parents=True, exist_ok=True)
                    tmp = SUPERVISOR_FILE.with_suffix(".tmp")
                    tmp.write_text(json.dumps({"pid": os.getpid(), "ts": now}), encoding="utf-8")
                    os.replace(tmp, SUPERVISOR_FILE)
                except Exception:  # noqa: BLE001
                    pass

                if self.owns_child:
                    with self.lock:
                        proc = self.child
                    if proc is not None and proc.poll() is not None:
                        _log(f"Server child exited with code {proc.returncode}")
                        if now - last_start_ts < 15:
                            rapid_failures += 1
                        else:
                            rapid_failures = 0
                        last_start_ts = now
                        with self.lock:
                            self.child = None
                        backoff = min(15, max(1, rapid_failures * 2))
                        if not self.stopping:
                            time.sleep(backoff)
                            self.start_child()
                            last_start_ts = time.time()

                if now - last_status_poll >= 4:
                    last_status_poll = now
                    self._refresh_status_text()
            except Exception as exc:  # noqa: BLE001
                _log(f"Watchdog error: {exc}")
            time.sleep(2.0)

    def _refresh_status_text(self) -> None:
        if not _server_ready():
            self.status_text = "Сервер запускается (или перезапуск)..."
            return
        try:
            with urllib.request.urlopen(f"{LOCAL_URL}/api/jobs", timeout=2.0) as r:
                data = json.loads(r.read().decode("utf-8"))
            jobs = [j for j in data.get("jobs", []) if j.get("status") in ("running", "queued")]
            if jobs:
                done = sum(j.get("done", 0) for j in jobs)
                total = sum(j.get("total", 0) for j in jobs)
                self.status_text = f"Загрузка: {done}/{total} (заданий: {len(jobs)})"
            else:
                self.status_text = "Работает в фоне · готов к загрузке"
        except Exception:  # noqa: BLE001
            self.status_text = "Работает в фоне"

    # --- Действия меню ---
    def open_browser(self, icon=None, item=None) -> None:
        webbrowser.open(LOCAL_URL)

    def restart_server(self, icon=None, item=None) -> None:
        def _job():
            if self.owns_child:
                with self.lock:
                    proc = self.child
                    self.child = None
                if proc and proc.poll() is None:
                    try:
                        proc.terminate()
                        proc.wait(timeout=8)
                    except Exception:  # noqa: BLE001
                        try:
                            proc.kill()
                        except Exception:  # noqa: BLE001
                            pass
                self.start_child()
            else:
                try:
                    req = urllib.request.Request(f"{LOCAL_URL}/api/system/restart", data=b"{}", method="POST", headers={"Content-Type": "application/json"})
                    urllib.request.urlopen(req, timeout=5)
                except Exception:  # noqa: BLE001
                    pass
        threading.Thread(target=_job, daemon=True).start()

    def update_and_restart(self, icon=None, item=None) -> None:
        def _job():
            self.status_text = "Обновление с GitHub..."
            if self.icon:
                self.icon.update_menu()
            try:
                if _server_ready():
                    body = json.dumps({"restart": True, "force": True}).encode("utf-8")
                    req = urllib.request.Request(
                        f"{LOCAL_URL}/api/update/apply", data=body, method="POST",
                        headers={"Content-Type": "application/json"},
                    )
                    with urllib.request.urlopen(req, timeout=180) as r:
                        resp = json.loads(r.read().decode("utf-8"))
                    _log(f"Update via API: {resp.get('message', resp)}")
                    if self.owns_child:
                        # Сервер сам перезапустится через watchdog; подождём и обновим статус
                        time.sleep(2.0)
                else:
                    res = updater.apply_update(BASE_DIR)
                    _log(f"Update offline: {res.get('message')}")
                    self.restart_server()
            except Exception as exc:  # noqa: BLE001
                _log(f"Update failed: {exc}")
                self.status_text = f"Ошибка обновления: {str(exc)[:60]}"
                if self.icon:
                    try:
                        self.icon.notify(str(exc)[:200], "Pixel Photos — обновление")
                    except Exception:  # noqa: BLE001
                        pass
        threading.Thread(target=_job, daemon=True).start()

    def toggle_autostart(self, icon=None, item=None) -> None:
        def _job():
            try:
                self.sysint.set_autostart(not self.sysint.is_autostart_enabled())
                if self.icon:
                    self.icon.update_menu()
            except Exception as exc:  # noqa: BLE001
                _log(f"Autostart toggle failed: {exc}")
        threading.Thread(target=_job, daemon=True).start()

    def toggle_context_menu(self, icon=None, item=None) -> None:
        def _job():
            try:
                enabled = not self.sysint.is_context_menu_enabled()
                self.sysint.set_context_menu(enabled, server_url=LOCAL_URL)
                if self.icon:
                    self.icon.update_menu()
            except Exception as exc:  # noqa: BLE001
                _log(f"Context menu toggle failed: {exc}")
        threading.Thread(target=_job, daemon=True).start()

    def quit(self, icon=None, item=None) -> None:
        self.stopping = True
        try:
            if SUPERVISOR_FILE.exists():
                data = json.loads(SUPERVISOR_FILE.read_text(encoding="utf-8"))
                if int(data.get("pid") or 0) == os.getpid():
                    SUPERVISOR_FILE.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass
        with self.lock:
            proc = self.child if self.owns_child else None
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=8)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
        if self.icon:
            self.icon.stop()


def run_tray(takeover: bool = False, open_on_start: bool = False) -> int:
    import pystray
    from PIL import Image

    # Файловый лок — защита от повторного запуска без прав администратора; ОС снимает лок сама при выходе
    lock_path = BASE_DIR / "data" / "tray.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o666)
    try:
        os.lseek(lock_fd, 0, 0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock_fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lock_fd)
        webbrowser.open(LOCAL_URL)
        return 0

    sup = TraySupervisor(takeover=takeover)
    if takeover and _server_ready():
        sup._wait_old_server_exit_and_takeover()

    if _server_ready():
        # Сервер уже работает и не был перехвачен (или чужой) — подключаемся к нему без дублирования
        sup.owns_child = False
        sup.status_text = "Подключено к запущенному серверу"
    else:
        sup.start_child()

    icon_img = Image.open(BASE_DIR / "frontend" / "static" / "icon.png")
    menu = pystray.Menu(
        pystray.MenuItem("Открыть Pixel Photos", sup.open_browser, default=True),
        pystray.MenuItem(lambda item: sup.status_text, None, enabled=False),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Обновить с GitHub и перезапустить", sup.update_and_restart),
        pystray.MenuItem("Перезапустить сервер", sup.restart_server),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Автозагрузка при входе в Windows", sup.toggle_autostart, checked=lambda item: sup.sysint.is_autostart_enabled()),
        pystray.MenuItem("Пункт «Загрузить через Pixel Photos» в ПКМ", sup.toggle_context_menu, checked=lambda item: sup.sysint.is_context_menu_enabled()),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Выход (остановить фоновый сервер)", sup.quit),
    )
    sup.icon = pystray.Icon("PixelPhotos", icon_img, "Pixel Photos — фоновый режим", menu)

    wt = threading.Thread(target=sup.watchdog_loop, name="tray-watchdog", daemon=True)
    wt.start()

    def _delayed_open():
        deadline = time.time() + 20
        while time.time() < deadline and not _server_ready():
            time.sleep(0.5)
        webbrowser.open(LOCAL_URL)

    if open_on_start:
        threading.Thread(target=_delayed_open, daemon=True).start()

    try:
        sup.icon.run()
    finally:
        sup.stopping = True
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--takeover", action="store_true", help="Перехватить управление у ранее запущенного консольного сервера")
    parser.add_argument("--open", action="store_true", help="Открыть страницу в браузере после запуска")
    args = parser.parse_args()
    return run_tray(takeover=args.takeover, open_on_start=args.open)


if __name__ == "__main__":
    raise SystemExit(main())
