"""
Черновики загрузки из контекстного меню ПКМ («Загрузить через Pixel Photos»).

Черновик собирает дерево из:
- локальных путей сервера (файлы/папки без копирования + ZIP через общий механизм ZIP_WORKSPACES);
- файлов, загруженных клиентом во временный staging-черновик (когда сервер на другом ПК в локалке).

При старте загрузки формируется одно задание JobManager с item_flags и cleanup_dirs только на
серверные временные папки (никогда на пользовательские папки!).
"""

import os
import shutil
import tempfile
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional


def _safe_name(filename: str) -> str:
    name = os.path.basename(str(filename or "").replace("\\", "/")).replace("\x00", "").strip()
    if not name or name in (".", ".."):
        raise ValueError("Некорректное имя файла")
    return name[:200]


class ContextDraftManager:
    def __init__(
        self,
        jobs,
        tree_node_fn: Callable[[str], Optional[Dict[str, Any]]],
        is_media_fn: Callable[[str], bool],
        zip_prepare_fn: Callable[[str], Dict[str, Any]],
        take_workspaces_fn: Callable[[List[str]], List[str]],
        cleanup_workspaces_fn: Callable[[List[str]], None],
        ttl_seconds: int = 2 * 3600,
    ):
        self.jobs = jobs
        self.tree_node_fn = tree_node_fn
        self.is_media_fn = is_media_fn
        self.zip_prepare_fn = zip_prepare_fn
        # take_workspaces_fn(wids) -> удаляет из реестра ZIP_WORKSPACES и возвращает их extract_dir пути
        self.take_workspaces_fn = take_workspaces_fn
        # cleanup_workspaces_fn(wids) -> удаляет папки и записи сразу (для отмены/очистки)
        self.cleanup_workspaces_fn = cleanup_workspaces_fn
        self.ttl_seconds = int(ttl_seconds)
        self._drafts: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.RLock()

    def create(self, paths: List[str]) -> Dict[str, Any]:
        if not paths:
            raise ValueError("Список путей пуст")
        did = uuid.uuid4().hex[:12]
        sources = []
        workspace_ids = []
        missing = []

        for raw in paths[:5000]:
            p = os.path.abspath(str(raw or "").strip().strip('"'))
            if os.path.isdir(p):
                node = self.tree_node_fn(p)
                if node and node.get("file_count", 0) > 0:
                    sources.append({"kind": "dir", "path": p, "node": node})
                elif not missing and not os.path.isdir(p):
                    missing.append(raw)
            elif os.path.isfile(p):
                if p.lower().endswith(".zip"):
                    try:
                        zr = self.zip_prepare_fn(p)
                        sources.append({"kind": "zip", "path": p, "node": zr["root"]})
                        workspace_ids.append(zr["workspace_id"])
                    except Exception:  # noqa: BLE001
                        sources.append({"kind": "file", "path": p, "node": self.tree_node_fn(p)})
                else:
                    node = self.tree_node_fn(p)
                    if node:
                        sources.append({"kind": "file", "path": p, "node": node})
            else:
                missing.append(p)

        with self._lock:
            self._gc_locked()
            draft = {
                "id": did,
                "created_at": time.time(),
                "updated_at": time.time(),
                "sources": sources,
                "workspace_ids": workspace_ids,
                "staging_dir": None,
                "uploaded_items": [],
                "staging_open": bool(missing),
                "expected_upload": 0,
                "received_upload": 0,
                "processed_upload": 0,
                "errors": [],
                "closed": False,
            }
            self._drafts[did] = draft
            return {
                "draft_id": did,
                "ready": not missing,
                "missing_paths": missing,
                "draft": self._public_locked(draft),
            }

    def _get(self, did: str) -> Dict[str, Any]:
        draft = self._drafts.get(did)
        if not draft or draft["closed"]:
            raise KeyError(f"Черновик не найден или уже использован: {did}")
        return draft

    def _ensure_staging(self, draft: Dict[str, Any]) -> str:
        if not draft["staging_dir"]:
            draft["staging_dir"] = tempfile.mkdtemp(prefix=f"gp_draft_{draft['id']}_")
        return draft["staging_dir"]

    def expect_upload(self, did: str, count: int) -> None:
        with self._lock:
            draft = self._get(did)
            draft["expected_upload"] = max(draft["expected_upload"], int(count or 0))
            draft["staging_open"] = True
            self._ensure_staging(draft)
            draft["updated_at"] = time.time()

    def add_uploaded_file(self, did: str, file_storage, rel_dir: str = "", last_modified: Optional[float] = None) -> None:
        with self._lock:
            draft = self._get(did)
            st_dir = self._ensure_staging(draft)
            name = _safe_name(file_storage.filename)
            if not self.is_media_fn(name):
                raise ValueError(f"Неподдерживаемый тип файла: {name}")
            counter = draft["received_upload"] + len(draft["errors"]) + 1
            fdir = os.path.join(st_dir, f"u_{counter:07d}")
            os.makedirs(fdir, exist_ok=True)
            target = os.path.join(fdir, name)
            file_storage.save(target)
            size = os.path.getsize(target)
            mtime = time.time()
            if last_modified:
                try:
                    ts = float(last_modified)
                    if ts > 10_000_000_000:
                        ts = ts / 1000.0
                    if ts > 0:
                        os.utime(target, (ts, ts))
                        mtime = ts
                except (TypeError, ValueError, OSError):
                    pass
            clean_rel = (rel_dir or "").strip().strip("\\/").replace("\\", "/")
            album_hint = clean_rel.split("/")[-1] if clean_rel else ""
            draft["uploaded_items"].append({
                "path": target, "rel_dir": clean_rel, "name": name,
                "size": size, "created": mtime, "mtime": mtime, "albumHint": album_hint,
            })
            draft["received_upload"] += 1
            draft["processed_upload"] += 1
            draft["updated_at"] = time.time()

    def add_uploaded_zip(self, did: str, file_storage) -> None:
        with self._lock:
            draft = self._get(did)
            st_dir = self._ensure_staging(draft)
            orig = _safe_name(file_storage.filename)
            if not orig.lower().endswith(".zip"):
                raise ValueError("Файл должен быть .zip")
            ztmp_dir = tempfile.mkdtemp(prefix="gp_draft_zip_in_")
            try:
                zpath = os.path.join(ztmp_dir, orig)
                file_storage.save(zpath)
                zr = self.zip_prepare_fn(zpath)
            finally:
                shutil.rmtree(ztmp_dir, ignore_errors=True)
            draft["sources"].append({"kind": "zip", "path": orig, "node": zr["root"]})
            draft["workspace_ids"].append(zr["workspace_id"])
            draft["received_upload"] += 1
            draft["processed_upload"] += 1
            draft["updated_at"] = time.time()

    def record_upload_error(self, did: str, name: str) -> None:
        with self._lock:
            draft = self._get(did)
            draft["errors"].append(str(name or "")[:120])
            draft["processed_upload"] += 1
            draft["updated_at"] = time.time()

    def finalize_upload(self, did: str) -> None:
        with self._lock:
            draft = self._get(did)
            draft["staging_open"] = False
            draft["updated_at"] = time.time()

    def _collect_known_files(self, draft: Dict[str, Any]) -> Dict[str, str]:
        """abspath -> albumHint по умолчанию для каждого файла, принадлежащего черновику."""
        known: Dict[str, str] = {}

        def walk(node: Dict[str, Any], parent_name: str) -> None:
            if node.get("type") == "file":
                p = node.get("path") or ""
                if p:
                    known[os.path.abspath(p)] = parent_name
                return
            for ch in node.get("children") or []:
                walk(ch, node.get("name") or parent_name)

        for src in draft["sources"]:
            node = src["node"]
            if node.get("type") == "file":
                p = node.get("path") or ""
                if p:
                    base = os.path.basename(os.path.dirname(os.path.abspath(p)))
                    known[os.path.abspath(p)] = base
            else:
                walk(node, node.get("name") or "")

        for it in draft["uploaded_items"]:
            known[os.path.abspath(it["path"])] = it.get("albumHint") or ""
        return known

    def _public_locked(self, draft: Dict[str, Any]) -> Dict[str, Any]:
        # Внимание: s["node"] принадлежат черновику и не мутируются при опросах!
        top_children = [s["node"] for s in draft["sources"]]

        def make_vdir(name: str) -> Dict[str, Any]:
            return {"type": "dir", "name": name, "path": "", "size": 0, "file_count": 0, "created": 0, "mtime": 0, "children": [], "_map": {}}

        def add_into(vdir: Dict[str, Any], parts: List[str], file_node: Dict[str, Any]) -> None:
            if parts:
                seg = parts[0]
                child_dir = vdir["_map"].get(seg)
                if child_dir is None:
                    child_dir = make_vdir(seg)
                    vdir["_map"][seg] = child_dir
                    vdir["children"].append(child_dir)
                add_into(child_dir, parts[1:], file_node)
            else:
                vdir["children"].append(file_node)

        uploaded_root = make_vdir("uploaded")
        for it in draft["uploaded_items"]:
            rel = it.get("rel_dir") or ""
            parts = [p for p in rel.replace("\\", "/").split("/") if p]
            file_node = {
                "type": "file", "name": it["name"], "path": it["path"],
                "size": it["size"], "file_count": 1, "created": it["created"],
                "mtime": it["mtime"], "albumHint": it.get("albumHint") or "", "children": [],
            }
            add_into(uploaded_root, parts, file_node)

        def finalize_vdir(vdir: Dict[str, Any]) -> Dict[str, Any]:
            children = [finalize_vdir(c) if c["type"] == "dir" else c for c in vdir["children"]]
            return {
                "type": "dir", "name": vdir["name"], "path": "", "children": children,
                "size": sum(int(c.get("size") or 0) for c in children),
                "file_count": sum(int(c.get("file_count") or 0) for c in children),
                "created": 0, "mtime": 0,
            }

        # Верхний уровень сгруппированных папок и файлов без rel_dir (без лишней обёртки «uploaded»)
        for top_node in uploaded_root["children"]:
            top_children.append(finalize_vdir(top_node) if top_node["type"] == "dir" else top_node)

        file_count = sum(int(c.get("file_count") or 0) for c in top_children)
        size = sum(int(c.get("size") or 0) for c in top_children)
        return {
            "id": draft["id"],
            "root": {"type": "dir", "name": "Выбранное из проводника", "path": "", "size": size, "file_count": file_count, "children": top_children},
            "file_count": file_count,
            "staging_open": draft["staging_open"],
            "expected_upload": draft["expected_upload"],
            "received_upload": draft["received_upload"],
            "processed_upload": draft["processed_upload"],
            "errors": list(draft["errors"][-20:]),
        }

    def get_draft(self, did: str) -> Dict[str, Any]:
        with self._lock:
            return self._public_locked(self._get(did))

    def start_job(self, did: str, data: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            draft = self._get(did)
            known = self._collect_known_files(draft)
            album_mode = data.get("album_mode") or "per_folder"
            if album_mode not in ("per_folder", "single", "none"):
                album_mode = "per_folder"
            single_name = (data.get("album_name") or "Files").strip() or "Files"

            paths: List[str] = []
            item_flags: Dict[str, Dict[str, Any]] = {}
            selected_staged = False
            st_dir = os.path.abspath(draft["staging_dir"]) if draft["staging_dir"] else None

            for entry in (data.get("items") or [])[:100000]:
                if not isinstance(entry, dict):
                    continue
                p = os.path.abspath(str(entry.get("path") or ""))
                if p not in known or not os.path.isfile(p):
                    continue
                paths.append(p)
                if st_dir and os.path.commonpath([p, st_dir]) == st_dir:
                    selected_staged = True
                if album_mode == "single":
                    alb = single_name
                elif album_mode == "none":
                    alb = ""
                else:
                    alb = (entry.get("album_name") or "").strip() or known[p]
                item_flags[p] = {
                    "archive": bool(entry.get("archive")),
                    "favorite": bool(entry.get("favorite")),
                    "album_name": alb,
                }

            if not paths:
                raise ValueError("В дереве не отмечено ни одного доступного файла для загрузки")

            try:
                workers = max(1, min(8, int(data.get("workers") or 3)))
            except (TypeError, ValueError):
                workers = 3
            skip_uploaded = bool(data.get("skip_uploaded", True))
            archive_def = bool(data.get("archive", False))
            favorite_def = bool(data.get("favorite", False))

            cleanup_dirs = []
            if draft["staging_dir"]:
                cleanup_dirs.append(draft["staging_dir"])
            # Забираем ZIP-workspaces у реестра и передаём их в cleanup_dirs задания
            wids = list(draft["workspace_ids"])
            draft["workspace_ids"] = []
            zip_dirs = self.take_workspaces_fn(wids) if wids else []
            cleanup_dirs.extend(d for d in zip_dirs if d and d not in cleanup_dirs)

            dirs = [os.path.dirname(p) for p in paths]
            root_dir = os.path.commonpath(dirs)
            root_name = draft["sources"][0]["node"]["name"] if draft["sources"] else single_name

            job = self.jobs.start_job(
                paths,
                folder_name="Pictures",
                skip_uploaded=skip_uploaded,
                workers=workers,
                album_mode=album_mode,
                album_name=single_name if album_mode == "single" else (single_name or root_name),
                root_dir=root_dir,
                root_name=root_name,
                archive=archive_def,
                favorite=favorite_def,
                item_flags=item_flags,
                cleanup_dirs=cleanup_dirs,
            )
            draft["closed"] = True
            draft["staging_open"] = False
            self._drafts.pop(did, None)
            return job

    def cancel(self, did: str) -> None:
        with self._lock:
            draft = self._drafts.pop(did, None)
        if not draft:
            return
        draft["closed"] = True
        if draft.get("staging_dir"):
            shutil.rmtree(draft["staging_dir"], ignore_errors=True)
        if draft.get("workspace_ids"):
            self.cleanup_workspaces_fn(draft["workspace_ids"])

    def _gc_locked(self) -> None:
        now = time.time()
        stale = [did for did, d in self._drafts.items() if now - d["updated_at"] > self.ttl_seconds]
        for did in stale:
            draft = self._drafts.pop(did, None)
            if draft and not draft.get("closed"):
                if draft.get("staging_dir"):
                    shutil.rmtree(draft["staging_dir"], ignore_errors=True)
                if draft.get("workspace_ids"):
                    try:
                        self.cleanup_workspaces_fn(draft["workspace_ids"])
                    except Exception:  # noqa: BLE001
                        pass
