"""
Системная интеграция Windows и локальной сети (только по явному действию пользователя):
- автозагрузка фонового трей-приложения (ярлык в Startup);
- пункт в контекстном меню Проводника «Загрузить через Pixel Photos» (HKCU, без прав админа);
- LAN-адреса сервера и QR-код (SVG) для быстрого открытия на телефоне/другом ПК.
"""

import io
import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

APP_NAME = "Pixel Photos"
SHORTCUT_NAME = "Pixel Photos.lnk"
REG_BASE_KEYS = (
    r"Software\Classes\*\shell\PixelPhotos",
    r"Software\Classes\Directory\shell\PixelPhotos",
)
CONTEXT_VERB_TEXT = "Загрузить через Pixel Photos"


def get_pythonw() -> str:
    exe = Path(sys.executable)
    pyw = exe.parent / "pythonw.exe"
    return str(pyw) if pyw.is_file() else str(exe)


def default_startup_dir() -> Path:
    appdata = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    return appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


class SystemIntegration:
    def __init__(
        self,
        base_dir: Path,
        startup_dir: Optional[Path] = None,
        config_dir: Optional[Path] = None,
        reg: Any = None,
        shortcut_writer: Optional[Callable[[Path, str, str, str], None]] = None,
    ):
        self.base_dir = Path(base_dir)
        self._startup_dir = Path(startup_dir) if startup_dir is not None else None
        self._config_dir = Path(config_dir) if config_dir is not None else None
        self._reg = reg
        self._shortcut_writer = shortcut_writer

    # --- Пути ---
    def shortcut_path(self) -> Path:
        folder = self._startup_dir if self._startup_dir is not None else default_startup_dir()
        return folder / SHORTCUT_NAME

    def config_file(self) -> Path:
        folder = self._config_dir
        if folder is None:
            appdata = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
            folder = appdata / "PixelPhotos"
        return folder / "context_menu.json"

    def tray_script(self) -> Path:
        return self.base_dir / "integrations" / "windows" / "tray_app.py"

    def launcher_script(self) -> Path:
        return self.base_dir / "integrations" / "windows" / "context_menu_launcher.py"

    def icon_path(self) -> Path:
        return self.base_dir / "frontend" / "static" / "icon.ico"

    # --- Автозагрузка (трей + фон без окна консоли) ---
    def is_autostart_enabled(self) -> bool:
        try:
            return self.shortcut_path().is_file()
        except OSError:
            return False

    def _write_shortcut(self, target: Path, pythonw: str, arguments: str, workdir: str) -> None:
        if self._shortcut_writer is not None:
            self._shortcut_writer(target, pythonw, arguments, workdir)
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        def esc(s: str) -> str:
            return s.replace('"', '""')
        ps = (
            f'$ws = New-Object -ComObject WScript.Shell\n'
            f'$s = $ws.CreateShortcut("{esc(str(target))}")\n'
            f'$s.TargetPath = "{esc(pythonw)}"\n'
            f'$s.Arguments = "{esc(arguments)}"\n'
            f'$s.WorkingDirectory = "{esc(workdir)}"\n'
            f'$s.IconLocation = "{esc(str(self.icon_path()))}"\n'
            f'$s.WindowStyle = 7\n'
            f'$s.Description = "Pixel Photos — фоновый сервис в трее"\n'
            f'$s.Save()\n'
        )
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", ps],
            capture_output=True, text=True, timeout=20,
        )
        if res.returncode != 0 or not target.exists():
            raise RuntimeError(f"Не удалось создать ярлык автозагрузки: {(res.stderr or '').strip()}")

    def set_autostart(self, enabled: bool) -> bool:
        target = self.shortcut_path()
        if enabled:
            script = self.tray_script()
            if not script.is_file():
                raise RuntimeError(f"Файл трей-приложения не найден: {script}")
            self._write_shortcut(target, get_pythonw(), f'"{script}"', str(self.base_dir))
            return True
        try:
            target.unlink(missing_ok=True)
        except OSError as exc:
            raise RuntimeError(f"Не удалось удалить ярлык автозагрузки: {exc}") from exc
        return False

    # --- Контекстное меню Проводника (HKCU — без UAC) ---
    def _winreg(self):
        if self._reg is not None:
            return self._reg
        import winreg  # Windows-only
        return winreg

    def read_context_config(self) -> Dict[str, Any]:
        cfg_file = self.config_file()
        try:
            if cfg_file.is_file():
                data = json.loads(cfg_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
        except Exception:  # noqa: BLE001
            pass
        return {}

    def write_context_config(self, server_url: str, lan_key: str = "") -> None:
        cfg_file = self.config_file()
        cfg_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "server_url": (server_url or "http://127.0.0.1:5000").rstrip("/"),
            "lan_key": lan_key or "",
        }
        tmp = cfg_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, cfg_file)

    def build_context_command(self, pythonw: Optional[str] = None) -> str:
        pyw = pythonw or get_pythonw()
        script = self.launcher_script()
        return f'"{pyw}" "{script}" "%1"'

    def sendto_shortcut_path(self) -> Path:
        return self.shortcut_path().parent.parent.parent.parent / "SendTo" / SHORTCUT_NAME

    def is_context_menu_enabled(self) -> bool:
        reg = self._winreg()
        try:
            key = reg.OpenKey(reg.HKEY_CURRENT_USER, REG_BASE_KEYS[0], 0, reg.KEY_READ)
            try:
                reg.CloseKey(key)
            except Exception:  # noqa: BLE001
                pass
            return True
        except FileNotFoundError:
            return False
        except Exception:  # noqa: BLE001
            return False

    def set_context_menu(self, enabled: bool, server_url: str = "", lan_key: Optional[str] = None) -> bool:
        reg = self._winreg()
        script = self.launcher_script()
        icon = self.icon_path()

        if enabled:
            if not script.is_file():
                raise RuntimeError(f"Лаунчер контекстного меню не найден: {script}")
            command = self.build_context_command()
            for subkey in REG_BASE_KEYS:
                key = reg.CreateKeyEx(reg.HKEY_CURRENT_USER, subkey, 0, reg.KEY_SET_VALUE)
                try:
                    reg.SetValueEx(key, "", 0, reg.REG_SZ, CONTEXT_VERB_TEXT)
                    reg.SetValueEx(key, "MUIVerb", 0, reg.REG_SZ, CONTEXT_VERB_TEXT)
                    if icon.is_file():
                        reg.SetValueEx(key, "Icon", 0, reg.REG_SZ, str(icon))
                    # Single => Проводник вызывает команду по разу на файл; лаунчер сам собирает
                    # множественный выбор за 0.8 сек в единый список путей.
                    reg.SetValueEx(key, "MultiSelectModel", 0, reg.REG_SZ, "Single")
                finally:
                    reg.CloseKey(key)
                cmd_key = reg.CreateKeyEx(reg.HKEY_CURRENT_USER, subkey + r"\command", 0, reg.KEY_SET_VALUE)
                try:
                    reg.SetValueEx(cmd_key, "", 0, reg.REG_SZ, command)
                finally:
                    reg.CloseKey(cmd_key)

            # Ярлык в SendTo («Отправить»): в Windows 11 виден сразу в главном современном меню ПКМ.
            # Explorer сам передаёт все выделенные пути аргументами в один процесс.
            sendto = self.sendto_shortcut_path()
            launcher = self.launcher_script()
            self._write_shortcut(sendto, get_pythonw(), f'"{launcher}"', str(self.base_dir))

            existing = self.read_context_config()
            self.write_context_config(
                server_url or existing.get("server_url") or "http://127.0.0.1:5000",
                lan_key if lan_key is not None else existing.get("lan_key", ""),
            )
            return True

        try:
            self.sendto_shortcut_path().unlink(missing_ok=True)
        except OSError:
            pass

        for subkey in reversed(REG_BASE_KEYS):
            # Удаляем подключ \command и сам ключ
            for path in (subkey + r"\command", subkey):
                try:
                    reg.DeleteKey(reg.HKEY_CURRENT_USER, path)
                except FileNotFoundError:
                    pass
                except OSError:
                    # Если внутри остались другие подключи — рекурсивно чистим не будем, только наши известные
                    pass
        return False


# ---------------------------------------------------------------------------
# Локальная сеть (LAN) и QR-код
# ---------------------------------------------------------------------------

def get_lan_ipv4s() -> List[str]:
    import ipaddress
    found = set()
    primary = None

    # UDP connect не отправляет пакеты в сеть — просто узнаёт исходящий IP основного интерфейса
    # по таблице маршрутизации (то, что реально используется для связи с другими ПК).
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("192.0.2.1", 9))  # TEST-NET-1, трафик не уходит
            primary = s.getsockname()[0]
            found.add(primary)
        finally:
            s.close()
    except OSError:
        pass

    try:
        hostname = socket.gethostname()
        for ip in socket.gethostbyname_ex(hostname)[2]:
            found.add(ip)
    except OSError:
        pass

    valid = []
    for ip in found:
        try:
            addr = ipaddress.ip_address(ip)
            if addr.version == 4 and not addr.is_loopback and not addr.is_link_local and not addr.is_multicast:
                valid.append(str(addr))
        except ValueError:
            continue

    def _rank(ip: str):
        # Для LAN-устройств важнее адрес физической локальной сети (обычно 192.168.x.x),
        # чем адрес VPN-туннеля или моста Docker/WSL (172.x.x.x).
        if ip.startswith("192.168.") and not ip.startswith("192.168.56."):
            group = 0
        elif primary and ip == primary:
            group = 1
        else:
            group = 2
        return (group, ip)

    return sorted(valid, key=_rank)


def make_qr_svg(text: str) -> str:
    import qrcode
    import qrcode.image.svg

    img = qrcode.make(str(text), image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=2)
    buf = io.BytesIO()
    img.save(buf)
    raw = buf.getvalue().decode("utf-8")
    # Убираем XML-декларацию, чтобы inline-SVG корректно вставлялся в HTML
    if raw.startswith("<?xml"):
        raw = raw.split("?>", 1)[1].lstrip()
    return raw


def process_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes
    handle = ctypes.windll.kernel32.OpenProcess(0x00100000, False, int(pid))
    if not handle:
        return False
    try:
        return ctypes.windll.kernel32.WaitForSingleObject(handle, 0) != 0
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)
