import re
import secrets
import json
import time
import base64
import threading
from typing import List, Optional, Dict, Any
from urllib.parse import urlsplit, parse_qs, unquote

import requests

from .config import config_manager, parse_limit
from .models import DownloadTask, DownloadTaskCreate, TaskStatus, GlobalStats

# 单次 RPC 超时（本地进程，不需要长超时）
RPC_TIMEOUT = 5.0
# tellWaiting / tellStopped 单页大小，分页拉取避免超过 100 条被截断
PAGE_SIZE = 500
MAX_PAGES = 4


class Aria2Error(Exception):
    """aria2 RPC 调用失败（携带可展示给用户的信息）"""

    def __init__(self, message: str, code: Optional[int] = None):
        super().__init__(message)
        self.code = code


class Aria2Unavailable(Aria2Error):
    """aria2c RPC 不可达"""


class Aria2Client:
    """aria2 JSON-RPC 客户端（同步版，供 pywebview API 线程与推送线程使用）"""

    def __init__(self):
        self._session: Optional[requests.Session] = None
        self._request_id = 0
        self.creation_lock = threading.RLock()
        self._pending = {}
        self._lock = threading.Lock()
        # 磁力任务名称提示：tellStatus 在元数据获取完成前没有文件名，
        # 用创建时的 magnet dn 参数兜底显示（内存态，足够覆盖下载周期）
        self._name_hints: Dict[str, str] = {}

    def _get_session(self) -> requests.Session:
        if self._session is None:
            self._session = requests.Session()
            self._session.trust_env = False
        return self._session

    def close(self):
        if self._session is not None:
            self._session.close()
            self._session = None

    # ---------- RPC 基础 ----------

    def call(self, method: str, params: Optional[List[Any]] = None,
             retries: int = 1, timeout: float = RPC_TIMEOUT) -> Any:
        """调用 aria2 RPC 方法，失败抛出 Aria2Error"""
        rpc_params: List[Any] = []
        secret = config_manager.config.aria2_rpc_secret
        if secret:
            rpc_params.append(f"token:{secret}")
        if params:
            rpc_params.extend(params)

        with self._lock:
            self._request_id += 1
            request_id = self._request_id

        payload = {
            "jsonrpc": "2.0",
            "id": str(request_id),
            "method": method,
            "params": rpc_params,
        }

        # 写操作响应丢失时可能已成功，只有只读操作可自动重放。
        if not method.startswith(("aria2.get", "aria2.tell")):
            retries = 0
        for attempt in range(retries + 1):
            try:
                response = self._get_session().post(
                    config_manager.get_rpc_url(), json=payload, timeout=timeout
                )
            except requests.RequestException as e:
                if attempt < retries:
                    time.sleep(0.3)
                    continue
                raise Aria2Unavailable(f"无法连接 aria2c（{method}）") from e

            # 注意：aria2 对应用级错误也返回非 200（如 400），但 body 带 JSON-RPC 错误信息，
            # 必须先解析 body，不能先 raise_for_status
            try:
                result = response.json()
            except ValueError as e:
                raise Aria2Error(
                    f"RPC 响应异常（{method}）: HTTP {response.status_code}"
                ) from e

            if "error" in result:
                err = result["error"]
                raise Aria2Error(err.get("message", "未知 RPC 错误"), code=err.get("code"))
            return result.get("result")

        raise Aria2Unavailable(f"无法连接 aria2c（{method}）")

    def ping(self) -> bool:
        """轻量探活"""
        try:
            self.call("aria2.getVersion", retries=0, timeout=2.0)
            return True
        except Aria2Error:
            return False

    def get_version(self) -> dict:
        result = self.call("aria2.getVersion")
        return {
            "version": result.get("version", "unknown"),
            "enabled_features": result.get("enabledFeatures", []),
        }

    def change_global_option(self, options: Dict[str, str]) -> None:
        """修改 aria2 全局选项（立即生效）"""
        self.call("aria2.changeGlobalOption", [options])

    def get_task_status(self, gid: str, keys: Optional[List[str]] = None) -> Dict[str, Any]:
        """获取单个任务详情（tellStatus，可按 keys 过滤）"""
        params: List[Any] = [gid]
        if keys:
            params.append(keys)
        return self.call("aria2.tellStatus", params) or {}

    def change_option(self, gid: str, options: Dict[str, str]) -> None:
        """修改任务选项。

        注意 aria2 限制：select-file 等选项仅对非活动（等待/已暂停）任务生效，
        活动任务需先暂停再修改。
        """
        self.call("aria2.changeOption", [gid, options])

    def get_bt_infohashes(self) -> set:
        """获取当前活动/等待 BT 任务的 infoHash 集合（小写）。

        不含已停止任务：已完成/已停止的种子允许重新添加下载。
        aria2 对重复 infohash 的 BT 任务会在启动时报 duplicate download，
        因此创建前需要用该集合做预检。
        """
        hashes: set = set()
        for item in self.call("aria2.tellActive", [["infoHash"]]) or []:
            if item.get("infoHash"):
                hashes.add(item["infoHash"].lower())
        offset = 0
        for _ in range(MAX_PAGES):
            batch = self.call("aria2.tellWaiting", [offset, PAGE_SIZE, ["infoHash"]]) or []
            for item in batch:
                if item.get("infoHash"):
                    hashes.add(item["infoHash"].lower())
            if len(batch) < PAGE_SIZE:
                break
            offset += PAGE_SIZE
        return hashes

    # ---------- 任务操作 ----------

    def add_task(self, task_create: DownloadTaskCreate) -> List[str]:
        gids, failed = self.add_batch(task_create)
        if failed:
            raise Aria2Error(f"已创建 {len(gids)} 个任务，{failed[0]['error']}")
        return gids

    def _create(self, method, params):
        # 对结果不明的请求保留原 GID。用户重试相同输入时先核对，避免再建一份。
        key = (method, params[0][0] if method.endswith("Uri") else hash(params[0]),
               json.dumps(params[-1], sort_keys=True))
        with self.creation_lock:
            gid = self._pending.get(key)
            if gid:
                try:
                    existing = self.get_task_status(gid, ["gid"])
                except Aria2Error as exc:
                    if not self._benign(str(exc), "is not found"):
                        raise
                else:
                    if existing.get("gid") == gid:
                        del self._pending[key]
                        return gid
            else:
                gid = secrets.token_hex(8)
            params[-1]["gid"] = gid
            try:
                result = self.call(method, params)
            except Aria2Unavailable as exc:
                if len(self._pending) >= 256:
                    self._pending.pop(next(iter(self._pending)))
                self._pending[key] = gid
                try:
                    result = self.get_task_status(gid, ["gid"]).get("gid")
                except Aria2Error:
                    raise Aria2Unavailable(f"无法确认创建结果，请核对任务 {gid} 后再试") from exc
            if not result:
                raise Aria2Error("引擎没有返回任务编号")
            self._pending.pop(key, None)
            return result

    def add_batch(self, task_create: DownloadTaskCreate):
        """逐条添加，返回已创建和未成功的任务。"""
        cfg = config_manager.config
        save_dir = task_create.save_dir or cfg.default_download_dir
        # 未显式指定时使用全局配置（设置修改后对新建任务立即生效，无需重启）
        connections = task_create.connections if task_create.connections is not None else cfg.default_connections
        splits = task_create.splits if task_create.splits is not None else cfg.default_splits

        base_options = {
            "dir": save_dir,
            "max-connection-per-server": str(connections),
            "split": str(splits),
            "min-split-size": "10M",
        }
        if task_create.max_speed:
            base_options["max-download-limit"] = parse_limit(task_create.max_speed)

        gids: List[str] = []
        failed = []
        for i, url in enumerate(task_create.urls):
            options = dict(base_options)
            is_magnet = url.strip().lower().startswith("magnet:")
            # BT 任务不支持 out 参数（多文件），且磁力链接不能指定文件名
            if task_create.filename and len(task_create.urls) == 1 and not is_magnet:
                options["out"] = task_create.filename
            try:
                gid = self._create("aria2.addUri", [[url], options])
            except Aria2Error as exc:
                failed.append({"index": i, "error": str(exc),
                               "uncertain": isinstance(exc, Aria2Unavailable)})
                continue
            if gid:
                gids.append(gid)
                if is_magnet:
                    self._name_hints[gid] = self._magnet_display_name(url)

        return gids, failed

    @staticmethod
    def _magnet_display_name(url: str) -> str:
        """从磁力链接提取展示名：dn 参数 > btih 哈希前缀"""
        try:
            query = parse_qs(urlsplit(url).query)
            dn = query.get("dn", [None])[0]
            if dn:
                return unquote(dn)
        except ValueError:
            pass
        match = re.search(r"urn:btih:([0-9A-Za-z]+)", url)
        if match:
            return f"BT 磁力任务 ({match.group(1)[:12]})"
        return "BT 磁力任务"

    def add_torrent(self, torrent_path: str, save_dir: Optional[str] = None,
                    select_file: Optional[List[int]] = None) -> str:
        """添加 .torrent 种子文件任务，返回 gid。

        种子内即使包含多个文件，aria2 也按一个任务处理（文件保存在
        save_dir/<种子名>/ 下）。BT 任务不支持 out 参数重命名。
        select_file：仅下载的文件索引列表（1 起始，与种子内文件顺序一致）；
        None 下载全部文件。
        """
        cfg = config_manager.config
        with open(torrent_path, "rb") as f:
            torrent_b64 = base64.b64encode(f.read()).decode("ascii")
        # addTorrent 参数顺序：torrent, uris(文件 Web 种子，留空), options
        options = {"dir": save_dir or cfg.default_download_dir}
        if select_file:
            options["select-file"] = ",".join(str(i) for i in sorted(set(select_file)))
        limit = int(self.call("aria2.getGlobalOption").get("rpc-max-request-size", 0))
        if limit and len(torrent_b64) + len(json.dumps(options)) + 512 > limit:
            raise Aria2Error("种子编码后超过当前引擎的 RPC 请求上限")
        return self._create("aria2.addTorrent", [torrent_b64, [], options])

    @staticmethod
    def _benign(message: str, *keywords: str) -> bool:
        """判断 RPC 错误是否为无害情况（任务已暂停/已完成/已不存在等）"""
        lowered = message.lower()
        return any(k in lowered for k in keywords)

    def pause_task(self, gid: str) -> None:
        try:
            self.call("aria2.pause", [gid])
        except Aria2Error as e:
            msg = str(e)
            if self._benign(msg, "cannot be paused now"):
                # aria2 拒绝优雅暂停（如任务已在停止过程中），确认结果即可
                self._ensure_paused(gid)
                return
            raise
        # BT 任务的优雅暂停需等待 tracker 停止通告，实测可达数秒才生效：
        # 短暂确认仍未暂停则 forcePause 立即生效，避免界面长期停留在"下载中"
        self._ensure_paused(gid)

    def pause_all(self) -> None:
        self.call("aria2.pauseAll")
        # 同 pause_task：优雅暂停对 BT 任务可能延迟数秒，确认后强制剩余活动任务
        deadline = time.time() + 0.8
        while time.time() < deadline:
            if not self._active_gids():
                return
            time.sleep(0.2)
        for gid in self._active_gids():
            self._force_pause_quiet(gid)

    def _status_of(self, gid: str) -> Optional[str]:
        return self.get_task_status(gid, ["status"]).get("status")

    def _active_gids(self) -> List[str]:
        items = self.call("aria2.tellActive", [["gid"]]) or []
        return [item["gid"] for item in items if item.get("gid")]

    def _force_pause_quiet(self, gid: str) -> None:
        """强制暂停；任务已在停止过程中等无害错误静默处理"""
        try:
            self.call("aria2.forcePause", [gid])
        except Aria2Error as e:
            if self._benign(str(e), "cannot be paused now", "is not found"):
                return
            raise

    def _ensure_paused(self, gid: str) -> None:
        for attempt in range(20):
            status = self._status_of(gid)
            if status == "paused":
                return
            if status not in ("active", "waiting"):
                raise Aria2Error("任务状态已变化，请刷新后重试")
            if attempt == 8:
                self._force_pause_quiet(gid)
            time.sleep(0.1)
        raise Aria2Error("尚未确认任务暂停")

    def resume_task(self, gid: str) -> str:
        status = self._status_of(gid)
        if status == "paused":
            self.call("aria2.unpause", [gid])
            status = self._status_of(gid)
        if status not in ("active", "waiting", "complete"):
            raise Aria2Error("未能继续，请检查任务状态")
        return status

    def resume_all(self) -> None:
        self.call("aria2.unpauseAll")

    def remove_task(self, gid: str) -> None:
        """删除任务：先移除下载，再清除停止列表中的残留结果。

        优雅 remove 对 BT 任务要等待 tracker 停止通告（实测可达数秒），
        期间任务一直留在活动列表，removeDownloadResult 会报
        "Could not remove download result"。因此删除以立即生效优先：
        直接 forceRemove（不等待 tracker 优雅退出），失败再回退 remove。

        removeDownloadResult 可能短暂查不到刚移除的任务，失败时带短重试。
        """
        try:
            self.call("aria2.forceRemove", [gid])
        except Aria2Error:
            # 已停止/已完成的任务 forceRemove 会报错，回退普通 remove（同样可失败）
            try:
                self.call("aria2.remove", [gid])
            except Aria2Error:
                pass
        last_err: Optional[Aria2Error] = None
        for _ in range(5):
            try:
                self.call("aria2.removeDownloadResult", [gid])
                return
            except Aria2Error as e:
                if self._benign(str(e), "is not found"):
                    return
                last_err = e
                time.sleep(0.3)
        if last_err:
            raise last_err

    def shutdown(self) -> bool:
        """优雅关闭 aria2c（触发会话保存）"""
        try:
            self.call("aria2.shutdown", retries=0, timeout=3.0)
            return True
        except Aria2Error:
            return False

    # ---------- 任务查询 ----------

    def _tell_all(self, method: str) -> List[dict]:
        """分页拉取 waiting/stopped 列表"""
        items: List[dict] = []
        offset = 0
        for _ in range(MAX_PAGES):
            result = self.call(method, [offset, PAGE_SIZE])
            batch = result or []
            items.extend(batch)
            if len(batch) < PAGE_SIZE:
                break
            offset += PAGE_SIZE
        return items

    def get_all_tasks(self) -> List[DownloadTask]:
        """获取全部任务"""
        active = self.call("aria2.tellActive") or []
        waiting = self._tell_all("aria2.tellWaiting")
        stopped = self._tell_all("aria2.tellStopped")
        # 在三次查询之间任务可能迁移队列。隐藏已派生实际下载的磁力元数据项。
        unique = {t["gid"]: t for t in [*active, *waiting, *stopped]
                  if t.get("gid") and not t.get("followedBy") and t.get("status") != "removed"}
        return [self._parse_task(t) for t in unique.values()]

    def get_global_stats(self) -> GlobalStats:
        result = self.call("aria2.getGlobalStat")
        return GlobalStats(
            download_speed=int(result.get("downloadSpeed", 0)),
            upload_speed=int(result.get("uploadSpeed", 0)),
            num_active=int(result.get("numActive", 0)),
            num_waiting=int(result.get("numWaiting", 0)),
            num_stopped=int(result.get("numStopped", 0)),
        )

    # ---------- 解析 ----------

    def _parse_task(self, data: Dict[str, Any]) -> DownloadTask:
        status_map = {
            "active": TaskStatus.ACTIVE,
            "waiting": TaskStatus.WAITING,
            "paused": TaskStatus.PAUSED,
            "error": TaskStatus.ERROR,
            "complete": TaskStatus.COMPLETE,
            "removed": TaskStatus.REMOVED,
        }
        status = status_map.get(data.get("status", ""), TaskStatus.ERROR)

        total_length = int(data.get("totalLength", 0))
        completed_length = int(data.get("completedLength", 0))
        progress = (completed_length / total_length * 100) if total_length > 0 else 0.0

        files = data.get("files", [])
        urls: List[str] = []
        filename: Optional[str] = None
        if files:
            uris = files[0].get("uris", [])
            urls = [u.get("uri", "") for u in uris if u.get("uri")]
            path = files[0].get("path", "")
            if path:
                filename = path.replace("\\", "/").split("/")[-1]

        # BT 任务名：元数据获取完成前 aria2 用 "[METADATA]<hash>" 占位，
        # 此时用创建时的磁力名称提示兜底；完成后用 bittorrent.info.name
        bittorrent = data.get("bittorrent") or {}
        bt_name = bittorrent.get("info", {}).get("name")
        # 磁力任务在元数据获取完成前没有 path/uris，用创建时的名称提示兜底
        gid = data.get("gid", "")
        if not urls and gid in self._name_hints:
            urls = [self._name_hints[gid]]

        def _is_metadata(name: Optional[str]) -> bool:
            return bool(name) and name.startswith("[METADATA]")

        display_name = bt_name if not _is_metadata(bt_name) else None
        if not display_name and filename and not _is_metadata(filename):
            display_name = filename
        if not display_name:
            display_name = self._name_hints.get(gid)

        # aria2 顶层 connections = 实际连接数（仅下载中的 HTTP 任务有值，
        # 停止任务与 BT 任务无意义；tellStatus 的 options 不回传 split 配置）
        actual_connections = int(data.get("connections", 0)) or None

        # BT 专属字段：做种人数 / 文件数 / 上传速度 / 已做种时长
        num_seeders = int(data.get("numSeeders", 0)) or None
        seeding_time = int(data.get("seedingTime", 0)) or None
        upload_speed = int(data.get("uploadSpeed", 0))

        return DownloadTask(
            gid=data.get("gid", ""),
            urls=urls,
            save_dir=data.get("dir", ""),
            filename=display_name,
            status=status,
            total_length=total_length,
            completed_length=completed_length,
            download_speed=int(data.get("downloadSpeed", 0)),
            connections=actual_connections,
            progress=round(progress, 2),
            is_bittorrent=bool(bittorrent),
            error_message=data.get("errorMessage") if status == TaskStatus.ERROR else None,
            num_seeders=num_seeders,
            num_files=len(files) if bittorrent and files else None,
            upload_length=int(data['uploadLength']) if 'uploadLength' in data else None,
            upload_speed=upload_speed,
            seeding_time=seeding_time,
        )


aria2_client = Aria2Client()
