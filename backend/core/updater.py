"""
Самообновление Pixel Photos из Git и безопасный перезапуск сервера.

Принципы безопасности:
- Только `git pull --ff-only` — никаких merge/reset, история и коммиты не переписываются.
- Если есть локальные правки tracked-файлов — не трогаем без явного разрешения (можно сохранить в git stash).
- Если менялся requirements.txt — обновляем зависимости в venv сервера.
- Перезапуск не начинается, пока идут активные задания (или ставится в план «после завершения»).
- GIT_TERMINAL_PROMPT=0 — git никогда не зависает в ожидании пароля.
"""

import glob
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

_UPDATE_LOCK = threading.Lock()
_PENDING_PATH_NAME = "update_pending.json"


class UpdateError(Exception):
    def __init__(self, message: str, code: str = "update_error"):
        super().__init__(message)
        self.code = code


def find_git() -> Optional[str]:
    env_git = os.environ.get("GP_GIT")
    candidates: List[str] = []
    if env_git:
        candidates.append(env_git)
    which = shutil.which("git")
    if which:
        candidates.append(which)
    candidates.extend([
        r"C:\Program Files\Git\cmd\git.exe",
        r"C:\Program Files\Git\bin\git.exe",
        r"C:\Program Files (x86)\Git\cmd\git.exe",
    ])
    local_app = os.environ.get("LOCALAPPDATA") or ""
    if local_app:
        # GitHub Desktop хранит свой git в LocalAppData\GitHubDesktop\app-<версия>\resources\app\git\cmd\git.exe
        pattern = os.path.join(local_app, "GitHubDesktop", "app-*", "resources", "app", "git", "cmd", "git.exe")
        desktop_gits = sorted(glob.glob(pattern), reverse=True)
        candidates.extend(desktop_gits)

    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def _run_git(base_dir: Path, args: List[str], timeout: int = 45) -> subprocess.CompletedProcess:
    git = find_git()
    if not git:
        raise UpdateError("Git не найден в системе (ни в PATH, ни в GitHub Desktop).", code="no_git")
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_PAGER"] = "cat"
    return subprocess.run(
        [git, "-C", str(base_dir), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
    )


def _git_text(base_dir: Path, args: List[str], default: str = "") -> str:
    try:
        res = _run_git(base_dir, args, timeout=30)
        if res.returncode == 0:
            return (res.stdout or "").strip()
    except Exception:  # noqa: BLE001
        pass
    return default


def get_status(base_dir: Path, fetch: bool = False) -> Dict[str, Any]:
    base_dir = Path(base_dir)
    git = find_git()
    state: Dict[str, Any] = {
        "git_available": bool(git),
        "git_path": git,
        "is_repo": (base_dir / ".git").is_dir(),
        "branch": None,
        "head": None,
        "short_head": None,
        "subject": None,
        "date": None,
        "dirty": False,
        "behind": None,
        "ahead": None,
        "remote_head": None,
        "remote_subject": None,
        "requirements_changed": False,
        "fetch_error": None,
        "checked_at": time.time(),
        "pending_scheduled": _read_pending(base_dir) is not None,
    }
    if not state["is_repo"]:
        return state

    branch = _git_text(base_dir, ["rev-parse", "--abbrev-ref", "HEAD"], "main") or "main"
    state["branch"] = branch
    state["head"] = _git_text(base_dir, ["rev-parse", "HEAD"])
    state["short_head"] = _git_text(base_dir, ["rev-parse", "--short", "HEAD"])
    state["subject"] = _git_text(base_dir, ["log", "-1", "--format=%s"])
    state["date"] = _git_text(base_dir, ["log", "-1", "--format=%cI"])
    state["dirty"] = bool(_git_text(base_dir, ["status", "--porcelain", "--untracked-files=no"]))

    if fetch:
        try:
            res = _run_git(base_dir, ["fetch", "origin", branch], timeout=60)
            if res.returncode != 0:
                state["fetch_error"] = ((res.stderr or res.stdout) or "git fetch failed").strip()[-500:]
        except UpdateError as exc:
            state["fetch_error"] = str(exc)
        except Exception as exc:  # noqa: BLE001
            state["fetch_error"] = str(exc)

    remote_ref = f"origin/{branch}"
    remote_head = _git_text(base_dir, ["rev-parse", "--verify", remote_ref])
    if remote_head:
        state["remote_head"] = remote_head
        state["remote_subject"] = _git_text(base_dir, ["log", "-1", "--format=%s", remote_ref])
        try:
            behind_s = _git_text(base_dir, ["rev-list", "--count", f"HEAD..{remote_ref}"], "0")
            ahead_s = _git_text(base_dir, ["rev-list", "--count", f"{remote_ref}..HEAD"], "0")
            state["behind"] = int(behind_s or 0)
            state["ahead"] = int(ahead_s or 0)
        except ValueError:
            state["behind"] = 0
            state["ahead"] = 0
        changed = _git_text(base_dir, ["diff", "--name-only", f"HEAD..{remote_ref}"])
        state["requirements_changed"] = "requirements.txt" in [ln.strip() for ln in changed.splitlines()]
    return state


def apply_update(
    base_dir: Path,
    install_deps: bool = True,
    stash_local: bool = False,
    runner=None,
) -> Dict[str, Any]:
    """Выполняет git fetch + pull --ff-only и установку зависимостей при изменении requirements.txt.

    Параметр runner позволяет подменять вызов git/pip в тестах (runner(base_dir, kind, cmd_args, timeout)).
    Перезапуск сервером выполняется отдельно (schedule_restart), чтобы не оборвать HTTP-ответ.
    """
    base_dir = Path(base_dir)
    if not (base_dir / ".git").is_dir():
        raise UpdateError("Папка не является git-репозиторием (.git не найден). Обновление через git недоступно.", code="not_repo")
    if not find_git() and runner is None:
        raise UpdateError("Git не найден. Установите Git или GitHub Desktop.", code="no_git")

    def run(kind: str, args: List[str], timeout: int = 120):
        if runner is not None:
            return runner(base_dir, kind, args, timeout)
        if kind == "git":
            return _run_git(base_dir, args, timeout=timeout)
        env = dict(os.environ)
        env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
        return subprocess.run(
            [sys.executable, "-m", "pip", *args],
            cwd=str(base_dir), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, env=env,
        )

    if not _UPDATE_LOCK.acquire(blocking=False):
        raise UpdateError("Обновление уже выполняется — подождите немного.", code="busy")
    try:
        branch = _git_text(base_dir, ["rev-parse", "--abbrev-ref", "HEAD"], "main") or "main"
        if runner is not None:
            bres = run("git", ["rev-parse", "--abbrev-ref", "HEAD"], 30)
            if bres.returncode == 0 and (bres.stdout or "").strip():
                branch = bres.stdout.strip()

        fetch_res = run("git", ["fetch", "origin", branch], 90)
        if fetch_res.returncode != 0:
            raise UpdateError(f"Не удалось получить обновления с GitHub: {((fetch_res.stderr or '') or (fetch_res.stdout or '')).strip()[-400:]}", code="fetch_failed")

        st = get_status(base_dir, fetch=False) if runner is None else _status_with_runner(base_dir, branch, run)
        behind = st.get("behind")
        if behind == 0:
            return {"updated": False, "up_to_date": True, "message": "Уже установлена актуальная версия.", "status": st}

        stashed = False
        if st.get("dirty"):
            if not stash_local:
                raise UpdateError(
                    "В папке проекта есть локальные изменения файлов, которые могут мешать обновлению. "
                    "Сохраните их или отметьте «Сохранить локальные правки в git stash».",
                    code="dirty_tree",
                )
            sres = run("git", ["stash", "push", "-m", f"pixel-photos auto-stash before update {int(time.time())}"], 60)
            if sres.returncode != 0:
                raise UpdateError(f"Не удалось сохранить локальные правки в stash: {(sres.stderr or '').strip()[-300:]}", code="stash_failed")
            stashed = True

        old_head = st.get("head") or _git_text(base_dir, ["rev-parse", "HEAD"])
        pull_res = run("git", ["pull", "--ff-only", "origin", branch], 120)
        if pull_res.returncode != 0:
            raise UpdateError(
                f"git pull --ff-only не выполнен: {((pull_res.stderr or '') or (pull_res.stdout or '')).strip()[-400:]}",
                code="pull_failed",
            )

        new_head = run("git", ["rev-parse", "HEAD"], 30).stdout.strip()
        req_changed = False
        deps_installed = False
        deps_message = None
        if old_head and new_head:
            dres = run("git", ["diff", "--name-only", f"{old_head}..{new_head}"], 30)
            req_changed = "requirements.txt" in [ln.strip() for ln in (dres.stdout or "").splitlines()]

        if req_changed and install_deps:
            pres = run("pip", ["install", "-r", "requirements.txt"], 600)
            if pres.returncode != 0:
                deps_message = ((pres.stderr or "") + "\n" + (pres.stdout or ""))[-800:]
                logger.error("Ошибка установки зависимостей после обновления: %s", deps_message)
            else:
                deps_installed = True

        status_after = get_status(base_dir, fetch=False) if runner is None else {"short_head": new_head[:7], "head": new_head}
        return {
            "updated": new_head != old_head,
            "up_to_date": False,
            "old_head": old_head,
            "new_head": new_head,
            "stashed": stashed,
            "requirements_changed": req_changed,
            "deps_installed": deps_installed,
            "deps_error": deps_message if not deps_installed and req_changed and install_deps else None,
            "message": (pull_res.stdout or "").strip()[-600:],
            "status": status_after,
        }
    finally:
        _UPDATE_LOCK.release()


def _status_with_runner(base_dir: Path, branch: str, run) -> Dict[str, Any]:
    def text(args):
        r = run("git", args, 30)
        return (r.stdout or "").strip() if r.returncode == 0 else ""

    remote_ref = f"origin/{branch}"
    head = text(["rev-parse", "HEAD"])
    dirty = bool(text(["status", "--porcelain", "--untracked-files=no"]))
    try:
        behind = int(text(["rev-list", "--count", f"HEAD..{remote_ref}"]) or 0)
    except ValueError:
        behind = 0
    return {"branch": branch, "head": head, "dirty": dirty, "behind": behind}


# ---------------------------------------------------------------------------
# Отложенное обновление (после завершения активных загрузок) и перезапуск
# ---------------------------------------------------------------------------

def _pending_path(base_dir: Path) -> Path:
    return Path(base_dir) / "data" / _PENDING_PATH_NAME


def _read_pending(base_dir: Path) -> Optional[Dict[str, Any]]:
    path = _pending_path(base_dir)
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        pass
    return None


def set_pending(base_dir: Path, options: Dict[str, Any]) -> None:
    path = _pending_path(base_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({**options, "scheduled_at": time.time()}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def clear_pending(base_dir: Path) -> None:
    _pending_path(base_dir).unlink(missing_ok=True)


def is_supervised(base_dir: Path) -> bool:
    if os.environ.get("GP_SUPERVISED") == "1":
        return True
    marker = Path(base_dir) / "data" / "supervisor.json"
    try:
        if marker.exists() and time.time() - marker.stat().st_mtime < 20:
            data = json.loads(marker.read_text(encoding="utf-8"))
            pid = int(data.get("pid") or 0)
            if pid and pid != os.getpid():
                return _pid_alive(pid)
    except Exception:  # noqa: BLE001
        pass
    return False


def _pid_alive(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes
    kernel32 = ctypes.windll.kernel32
    # SYNCHRONIZE = 0x00100000
    handle = kernel32.OpenProcess(0x00100000, False, int(pid))
    if not handle:
        return False
    try:
        # WAIT_OBJECT_0 = 0 означает, что процесс уже завершён
        return kernel32.WaitForSingleObject(handle, 0) != 0
    finally:
        kernel32.CloseHandle(handle)


def schedule_restart(base_dir: Path, port: int = 5000, delay: float = 1.2) -> Dict[str, Any]:
    """Планирует перезапуск текущего процесса сервера после отправки HTTP-ответа."""
    base_dir = Path(base_dir)
    supervised = is_supervised(base_dir)
    old_pid = os.getpid()

    def _exit_soon():
        time.sleep(max(0.2, delay))
        # Для supervised — супервизор сразу поднимет новый процесс. Для обычного запуска
        # restart_helper уже ждёт смерти old_pid и сам запустит новый процесс.
        os._exit(0)

    threading.Thread(target=_exit_soon, name="restart-exit", daemon=True).start()

    if not supervised:
        python = Path(sys.executable)
        # Запускаем хелпер тем же python из venv без окна консоли
        script = Path(__file__).resolve().parent / "restart_helper.py"
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen(
            [str(python), str(script), "--pid", str(old_pid), "--base", str(base_dir), "--port", str(port), "--delay", str(max(0.2, delay + 0.3))],
            cwd=str(base_dir),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
    return {"restart_scheduled": True, "supervised": supervised, "delay": delay}
