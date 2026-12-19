import json
import logging
import os
import sys
import atexit
import threading
from pathlib import Path

# 支持直接以脚本运行（python src/backend/main.py）
project_root = Path(__file__).parent.parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

import webview

from src.backend.aria2_client import aria2_client, Aria2Error
from src.backend.aria2_process import aria2_manager
from src.backend import browser_integration
from src.backend.config import config_manager, parse_limit
from src.backend.history import HistoryStore
from src.backend.models import AppConfig, DownloadTaskCreate, DownloadTask
from src.backend.torrent_parser import parse_torrent, TorrentParseError

from src import __version__ as APP_VERSION
APP_TITLE = "Aria2c 下载器"

logger = logging.getLogger("aria2c-ui")


class _Aria2StartState:
    """aria2 启动握手：让 init() 等到首次启动尝试结束，避免首帧误报"未连接\""""

    def __init__(self):
        self.done = threading.Event()
        self.error = None


aria2_start_state = _Aria2StartState()
closing = threading.Event()
close_lock = threading.Lock()
settings_lock = threading.Lock()
push_thread = None

# 任务历史：aria2 会话不保存已完成任务，用本地文件补齐跨重启可见性
history_store = HistoryStore(config_manager.data_dir / "history.json")


def collect_tasks():
    """合并 aria2 实时任务与本地历史（complete/error），并同步历史落盘"""
    tasks = aria2_client.get_all_tasks()

    # 用户已删除的任务（墓碑）：aria2 会话恢复出来的残留，静默清除且不再展示
    deleted = history_store.deleted_gids()
    if deleted:
        for t in [t for t in tasks if t.gid in deleted]:
            try:
                aria2_client.remove_task(t.gid)
            except Aria2Error:
                pass
        tasks = [t for t in tasks if t.gid not in deleted]

    history_store.record(tasks)
    live_gids = {t.gid for t in tasks}
    history_tasks = [
        DownloadTask(**d) for d in history_store.entries() if d.get("gid") not in live_gids
    ]
    return tasks + history_tasks


def setup_logging():
    """日志写入 %APPDATA%/Aria2cUI/logs/app.log，开发模式同时输出到控制台"""
    config_manager.log_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    root = logging.getLogger()
    root.setLevel(logging.INFO)

    file_handler = logging.FileHandler(config_manager.log_dir / "app.log", encoding="utf-8")
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)

    if sys.stdout is not None:
        console = logging.StreamHandler(sys.stdout)
        console.setFormatter(fmt)
        root.addHandler(console)


def safe_save_dir(path: str) -> str:
    """校验保存目录：必须是合法的本地绝对路径"""
    path = (path or "").strip()
    if not path:
        return config_manager.ensure_downloads_dir()
    if not os.path.isabs(path):
        raise ValueError("保存目录必须是绝对路径")
    if not os.path.isdir(path):
        os.makedirs(path, exist_ok=True)
    return path


class Api:
    """暴露给前端 window.pywebview.api 的唯一通信通道"""

    # ---- 状态 ----

    def init(self):
        return self._snapshot(with_version=True)

    def refresh(self):
        return self._snapshot(with_version=False)

    def _snapshot(self, with_version: bool) -> dict:
        # 等待首次启动尝试结束（最多 3 秒），避免启动窗口期误报"未连接"
        aria2_start_state.done.wait(3)

        payload = {
            "config": config_manager.public_config(),
            "history_warning": history_store.warning,
            "stats": {
                "download_speed": 0, "upload_speed": 0,
                "num_active": 0, "num_waiting": 0, "num_stopped": 0,
            },
            "aria2": {
                "ok": False,
                "error": aria2_start_state.error,
                "starting": not aria2_start_state.done.is_set(),
            },
        }
        if with_version:
            payload["app_version"] = APP_VERSION
        try:
            payload["tasks"] = [t.model_dump() for t in collect_tasks()]
            payload["stats"] = aria2_client.get_global_stats().model_dump()
            payload["aria2"] = {"ok": True, "error": None, "starting": False}
        except Aria2Error as e:
            payload["aria2"]["error"] = aria2_start_state.error or str(e)
            payload.setdefault("tasks", history_store.entries())
        return payload

    # ---- 任务操作 ----

    def create_task(self, payload: dict):
        task = DownloadTaskCreate(**payload)
        save_dir = safe_save_dir(task.save_dir)
        if save_dir != task.save_dir:
            task.save_dir = save_dir
        gids, failed = aria2_client.add_batch(task)
        return {"gids": gids, "count": len(gids), "failed": failed}

    def pause_task(self, gid: str):
        aria2_client.pause_task(gid)
        return {"message": "任务已暂停"}

    def resume_task(self, gid: str):
        status = aria2_client.resume_task(gid)
        return {"status": status, "message": {"waiting": "已进入队列", "complete": "任务已完成",
                                               "active": "任务已继续"}[status]}

    def remove_task(self, gid: str):
        aria2_client.remove_task(gid)
        if not history_store.remove(gid):
            raise ValueError("引擎已删除任务，但历史记录保存失败")
        return {"message": "任务已删除"}

    def pause_all(self):
        aria2_client.pause_all()
        return {"message": "所有任务已暂停"}

    def resume_all(self):
        aria2_client.resume_all()
        return {"message": "所有任务已继续"}

    # ---- BT / 种子文件 ----

    def select_torrent_file(self):
        """打开原生文件选择框选取 .torrent 种子文件"""
        result = webview.windows[0].create_file_dialog(
            webview.OPEN_DIALOG,
            allow_multiple=False,
            file_types=("种子文件 (*.torrent)", "所有文件 (*.*)"),
        )
        if result and len(result) > 0:
            return result[0]
        return None

    @staticmethod
    def _validated_torrent_path(path: str) -> Path:
        """种子文件基础校验：存在、后缀、合理大小"""
        path = (path or "").strip()
        if not path:
            raise ValueError("未选择种子文件")
        torrent_path = Path(path)
        if torrent_path.suffix.lower() != ".torrent":
            raise ValueError("请选择 .torrent 种子文件")
        if not torrent_path.is_file():
            raise ValueError(f"文件不存在: {path}")
        # 合理大小限制（种子文件通常 < 10MB），防止误选大文件
        if torrent_path.stat().st_size > 10 * 1024 * 1024:
            raise ValueError("种子文件超过 10MB，疑似选择错误")
        return torrent_path

    def parse_torrent_file(self, payload: dict):
        """解析种子文件返回文件列表（供新建任务时选择要下载的文件）"""
        torrent_path = self._validated_torrent_path((payload or {}).get("path"))
        try:
            return parse_torrent(str(torrent_path))
        except TorrentParseError as e:
            raise ValueError(str(e))

    def create_torrent_task(self, payload: dict):
        with aria2_client.creation_lock:
            return self._create_torrent(payload)

    def _create_torrent(self, payload):
        torrent_path = self._validated_torrent_path(payload.get("path"))
        try:
            meta = parse_torrent(str(torrent_path))
        except TorrentParseError as e:
            raise ValueError(str(e))

        # aria2 对重复 infohash 的 BT 任务会在启动时报 duplicate download
        #（表现为新任务立刻变成"出错"，提示 InfoHash-...），
        # 创建前先查活动/等待任务的 infohash，重复则给出可操作的提示
        info_hash = meta.get("info_hash")
        if info_hash:
            existing = aria2_client.get_bt_infohashes()
            if info_hash in existing:
                raise ValueError(
                    "该种子已存在下载任务（同一种子不能同时下载两次）。"
                    "请在任务列表中找到它，点「选择文件」修改要下载的文件"
                )

        # 可选：仅下载勾选的文件（索引与种子内文件顺序一致，1 起始）
        select_file = payload.get("files")
        if select_file is not None:
            try:
                select_file = [int(i) for i in select_file]
            except (TypeError, ValueError):
                raise ValueError("文件选择参数无效")
            if (not select_file or any(i < 1 or i > len(meta["files"]) for i in select_file)
                    or len(set(select_file)) != len(select_file)):
                raise ValueError("请至少选择一个有效文件")

        save_dir = safe_save_dir(payload.get("save_dir"))
        try:
            gid = aria2_client.add_torrent(str(torrent_path), save_dir, select_file=select_file)
        except Aria2Error as e:
            # 兜底：预检与添加之间极小概率产生的重复
            if "duplicate download" in str(e) or "InfoHash-" in str(e):
                raise ValueError(
                    "该种子已存在下载任务（同一种子不能同时下载两次），"
                    "请在任务列表中点该任务的「选择文件」修改要下载的文件"
                )
            raise
        return {"gids": [gid], "count": 1, "message": "BT 任务已创建"}

    def get_task_files(self, gid: str):
        """获取 BT 任务的文件列表与选中状态（用于查看/修改下载哪些文件）"""
        data = aria2_client.get_task_status(
            gid, ["bittorrent", "files", "dir", "status", "totalLength"]
        )
        bittorrent = data.get("bittorrent") or {}
        if not bittorrent:
            raise ValueError("仅 BT 任务支持文件选择")

        # 元数据获取中（磁力任务刚创建）：无真实文件列表
        bt_name = (bittorrent.get("info") or {}).get("name") or ""
        raw_files = data.get("files") or []
        if not raw_files or bt_name.startswith("[METADATA]") or any(
            "[METADATA]" in f.get("path", "") for f in raw_files
        ):
            raise ValueError("任务元数据尚未获取完成，请稍后再试")

        # 相对路径展示：去掉保存目录前缀，统一 / 分隔
        dir_norm = (data.get("dir") or "").replace("\\", "/").rstrip("/")
        files = []
        for i, f in enumerate(raw_files, start=1):
            rel = f.get("path", "").replace("\\", "/")
            if dir_norm and rel.lower().startswith(dir_norm.lower() + "/"):
                rel = rel[len(dir_norm) + 1:]
            files.append({
                "index": i,
                "path": rel,
                "length": int(f.get("length", 0)),
                "selected": f.get("selected", "false") == "true",
            })
        return {
            "name": bt_name,
            "status": data.get("status", ""),
            "files": files,
        }

    def set_task_files(self, gid: str, selected: list):
        """修改 BT 任务要下载的文件（select-file）。

        aria2 限制：changeOption 的 select-file 仅对非活动任务生效，
        因此活动任务会自动「暂停 → 修改 → 继续」。
        """
        if not isinstance(selected, list) or not selected:
            raise ValueError("请至少选择一个文件")
        try:
            indices = sorted({int(i) for i in selected})
        except (TypeError, ValueError):
            raise ValueError("文件选择参数无效")
        if any(i < 1 for i in indices):
            raise ValueError("文件选择参数无效")

        detail = self.get_task_files(gid)
        if indices[-1] > len(detail["files"]):
            raise ValueError("文件索引超出范围")
        status = detail.get("status")
        if status not in ("active", "waiting", "paused"):
            raise ValueError("当前任务状态不支持修改文件选择")

        # 活动任务先暂停；修改失败也要恢复原状
        was_active = status == "active"
        if was_active:
            aria2_client.pause_task(gid)
        try:
            aria2_client.change_option(
                gid, {"select-file": ",".join(str(i) for i in indices)}
            )
            actual = self.get_task_files(gid)["files"]
            if [f["index"] for f in actual if f["selected"]] != indices:
                raise ValueError("引擎未应用文件选择，请重试")
        finally:
            if was_active:
                try:
                    aria2_client.resume_task(gid)
                except Aria2Error as exc:
                    raise ValueError("未能恢复下载，请检查文件选择并手动继续") from exc
        return {"message": "文件选择已更新"}

    # ---- 配置 ----

    def save_config(self, payload: dict):
        with settings_lock:
            return self._save_config(payload)

    def _save_config(self, payload):
        current = config_manager.config
        data = current.model_dump()

        # 只接受前端允许修改的字段，端口/密钥等敏感项不可通过前端篡改
        allowed = {
            "language",
            "default_download_dir", "default_connections", "default_splits",
            "max_concurrent_downloads", "max_overall_download_limit",
            "proxy_mode", "proxy_url",
            "bt_seed_ratio", "bt_seed_time", "bt_listen_port",
            "bt_enable_dht", "bt_trackers",
        }
        for key in allowed & set(payload.keys()):
            data[key] = payload[key]

        updated = AppConfig(**data)
        config_manager.validate(updated)
        safe_save_dir(updated.default_download_dir)
        if not config_manager.save_config(updated):
            raise ValueError("配置写入失败，请检查 %APPDATA%/Aria2cUI 目录权限")

        result = {"config": config_manager.public_config(), "message": "配置已保存"}
        if not aria2_manager.is_running() and not aria2_manager.external:
            try:
                aria2_manager.start()
                aria2_start_state.error = None
            except Exception as exc:
                aria2_start_state.error = str(exc)
                return {**result, "warning": str(exc)}
        if not aria2_manager.is_running():
            return {**result, "warning": "下载引擎不可用，请重新启动"}
        if aria2_manager.external:
            return {**result, "warning": "已保存。复用外部引擎时不修改其全局设置"}

        options = {
            "dir": updated.default_download_dir,
            "split": str(updated.default_splits),
            "max-connection-per-server": str(updated.default_connections),
            "max-concurrent-downloads": str(updated.max_concurrent_downloads),
            "max-overall-download-limit": parse_limit(updated.max_overall_download_limit or "0"),
            "seed-ratio": str(updated.bt_seed_ratio),
            "bt-tracker": ",".join(t.strip() for t in (updated.bt_trackers or "").splitlines() if t.strip()),
            "all-proxy": config_manager.resolve_proxy() or "",
        }
        if updated.bt_seed_time:
            options["seed-time"] = str(max(0, updated.bt_seed_time))
        try:
            aria2_client.change_global_option(options)
            applied = aria2_client.call("aria2.getGlobalOption")
            if any(applied.get(k, "") != options[k] for k in
                   ("max-overall-download-limit", "bt-tracker", "max-concurrent-downloads")):
                result["warning"] = "部分设置未生效，请重试或重启"
            if (aria2_manager.started_bt != (updated.bt_listen_port, updated.bt_enable_dht)
                    or (not updated.bt_seed_time and "seed-time" in applied)):
                result["restart"] = True
        except Aria2Error as exc:
            result["warning"] = f"配置已保存，但同步到 aria2 失败，请修正后重试。{exc}"
        return result

    # ---- 原生对话框 / 系统集成 ----

    def select_directory(self, kind: str = "new_task"):
        default = config_manager.config.default_download_dir
        result = webview.windows[0].create_file_dialog(
            webview.FOLDER_DIALOG, directory=default or str(config_manager.downloads_dir)
        )
        if result and len(result) > 0:
            return result[0]
        return None

    def open_folder(self, path: str):
        if not os.path.isdir(path):
            raise ValueError(f"目录不存在: {path}")
        os.startfile(path)  # noqa 仅 Windows
        return {"message": "已打开目录"}

    def get_app_version(self):
        return {"app_version": APP_VERSION}

    # ---- 浏览器扩展集成 ----

    def get_browser_integration_status(self) -> dict:
        return browser_integration.status()

    def install_browser_integration(self) -> dict:
        """安装/修复 Chrome、Edge 的 Native Messaging 注册与扩展目录"""
        try:
            return browser_integration.install()
        except Exception as e:  # noqa: BLE001 - 转成可读错误给前端
            logger.exception("浏览器集成安装失败")
            raise RuntimeError(f"浏览器集成安装失败: {e}") from e


def push_loop(window):
    """后端推送线程：轮询 aria2 并将变化推给前端（含 aria2 启动）"""
    global push_thread
    push_thread = threading.current_thread()
    # 启动 aria2c（GUI 已显示，失败也继续运行，前端会显示离线状态）
    try:
        aria2_manager.start()
    except Exception as e:
        logger.error("aria2c 启动失败: %s", e)
        aria2_start_state.error = str(e)
    finally:
        aria2_start_state.done.set()

    last_signature = None
    while not closing.is_set():
        payload = {
            "history_warning": history_store.warning,
            "stats": {
                "download_speed": 0, "upload_speed": 0,
                "num_active": 0, "num_waiting": 0, "num_stopped": 0,
            },
            "aria2": {"ok": False, "error": None, "starting": False},
        }
        try:
            tasks = collect_tasks()
            stats = aria2_client.get_global_stats()
            payload["tasks"] = [t.model_dump() for t in tasks]
            payload["stats"] = stats.model_dump()
            payload["aria2"] = {"ok": True, "error": None, "starting": False}
            interval = 1 if stats.num_active else 2
        except Exception as e:
            payload["aria2"] = {"ok": False, "error": aria2_start_state.error or str(e), "starting": False}
            interval = 2

        # 内容无变化则跳过推送，降低 evaluate_js 开销
        signature = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
        if signature != last_signature and not closing.is_set():
            try:
                window.evaluate_js(
                    f"window.__push && window.__push({json.dumps(payload, ensure_ascii=False, default=str)})"
                )
            except Exception as e:
                logger.debug("推送失败（窗口可能已关闭）: %s", e)
            else:
                last_signature = signature

        closing.wait(interval)


def on_closed():
    """窗口关闭后的清理：优雅停止 aria2c（保存会话）"""
    with close_lock:
        if closing.is_set():
            return
        closing.set()
        logger.info("应用关闭，正在停止 aria2c...")
        aria2_manager.stop()
        if push_thread and push_thread is not threading.current_thread():
            push_thread.join(timeout=3)
        aria2_client.close()


def main():
    setup_logging()

    # 兜底清理：无论何种退出路径（正常关闭 / Ctrl+C / 异常），都尝试优雅停止 aria2c。
    # 极端情况（进程被硬杀）由 aria2c 所在的 Job Object 兜底回收。
    atexit.register(on_closed)

    frontend_index = config_manager.frontend_dir / "index.html"
    if not frontend_index.exists():
        raise FileNotFoundError(f"前端文件不存在: {frontend_index}")

    window = webview.create_window(
        title=APP_TITLE,
        url=str(frontend_index),
        width=1200,
        height=800,
        min_size=(860, 560),
        js_api=Api(),
        text_select=True,
        confirm_close=True,
    )
    window.events.closed += on_closed

    try:
        webview.start(
            func=push_loop,
            args=(window,),
            debug=False,
            http_server=True,   # 由 pywebview 内置服务器托管前端（本地静态资源）
            gui="edgechromium",
        )
    finally:
        on_closed()


if __name__ == "__main__":
    main()
