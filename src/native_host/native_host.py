"""Aria2cUI Native Messaging Host（Chrome / Edge）

浏览器扩展通过 Native Messaging（stdio 长度前缀 JSON 协议）与本 host 通信，
host 读取 %APPDATA%/Aria2cUI/config.json 获取 aria2 RPC 端口/密钥/默认下载目录，
直接调用 aria2.addUri 添加任务。任务会随桌面应用的状态轮询自动出现在界面中。

协议：每条消息 = 4 字节小端长度 + UTF-8 JSON。
支持的消息：
    {"type": "ping"}                     -> {"ok": true, "version": "..."}
    {"type": "addUrls", "urls": [...]} -> {"ok": true, "added": n, "failed": [...]}
本 host 处理完一条消息后即退出（与 sendNativeMessage 一次性调用模型匹配）。
"""
from __future__ import annotations

import json
import struct
import os
import re
import urllib.error
import urllib.request
import sys
from pathlib import Path

HOST_VERSION = "1.0.0"

def app_data_dir() -> Path:
    return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "Aria2cUI"


def load_rpc_config() -> dict:
    """读取桌面应用配置，返回 aria2 RPC 连接信息与默认下载目录"""
    cfg_path = app_data_dir() / "config.json"
    cfg = {}
    if cfg_path.exists():
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    else:
        raise RuntimeError("请先启动 Aria2cUI 并保存设置")
    return {
        "connections": str(cfg.get("default_connections", 16)),
        "splits": str(cfg.get("default_splits", 16)),
        "port": int(cfg.get("aria2_rpc_port") or 16800),
        "secret": cfg.get("aria2_rpc_secret"),
        "dir": cfg.get("default_download_dir") or str(app_data_dir() / "downloads"),
    }


def aria2_call(port: int, secret, method: str, params: list) -> dict:
    """调用 aria2 JSON-RPC（HTTP 短连接）"""

    payload = json.dumps({
        "jsonrpc": "2.0",
        "id": "aria2cui-host",
        "method": method,
        "params": ([f"token:{secret}"] if secret else []) + params,
    }).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/jsonrpc",
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=3) as resp:
            body = json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        body = json.loads(exc.read())
    if "error" in body:
        raise RuntimeError(body["error"].get("message", str(body["error"])))
    return body.get("result", {})


def handle_message(msg: dict) -> dict:
    mtype = msg.get("type")

    cfg = load_rpc_config()

    def rpc(method, *args):
        return aria2_call(cfg["port"], cfg["secret"], "aria2." + method, list(args))

    if mtype == "ping":
        version = rpc("getVersion")
        return {"ok": True, "version": HOST_VERSION, "engine": version["version"]}

    options = {"dir": cfg["dir"], "max-connection-per-server": cfg["connections"],
               "split": cfg["splits"]}
    if mtype in ("prepare", "activate", "check"):
        gid = msg.get("gid", "")
        if not re.fullmatch("[0-9a-f]{16}", gid):
            raise ValueError("无效的任务编号")
        if mtype == "prepare":
            url = msg.get("url", "")
            if not url.lower().startswith(("http://", "https://")):
                raise ValueError("仅支持 HTTP(S) 下载")
            result = rpc("addUri", [url], {**options, "pause": "true", "gid": gid})
            return {"ok": result == gid, "gid": result}
        if mtype == "activate":
            rpc("unpause", gid)
        try:
            status = rpc("tellStatus", gid, ["status", "errorMessage"])
        except RuntimeError as exc:
            if "is not found" in str(exc):
                return {"ok": False, "status": "missing"}
            raise
        state = status["status"]
        return {"ok": state in ("waiting", "active", "complete"), "gid": gid,
                "status": state, "error": status.get("errorMessage")}

    if mtype == "addUrls":
        urls = [u.strip() for u in msg.get("urls", []) if isinstance(u, str) and u.strip()]
        if not urls:
            return {"ok": False, "error": "没有可下载的链接"}
        added, failed = 0, []
        for url in urls:
            try:
                rpc("addUri", [url], options)
                added += 1
            except Exception as exc:
                failed.append({"error": str(exc)[:200]})
        if added:
            bring_app_to_front()
        return {"ok": added > 0, "added": added, "failed": failed,
                "error": failed[0]["error"] if failed else None}
    raise ValueError("未知请求")


def bring_app_to_front() -> None:
    """把桌面应用窗口带到前台（浏览器任务到达时用户通常还在看浏览器）"""
    try:
        import ctypes

        user32 = ctypes.windll.user32
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        found = []

        def _cb(hwnd, _lparam):
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                if "Aria2c" in buf.value:
                    found.append(hwnd)
            return True

        user32.EnumWindows(EnumWindowsProc(_cb), None)
        if not found:
            return
        hwnd = found[0]
        user32.ShowWindow(hwnd, 9 if user32.IsIconic(hwnd) else 5)  # SW_RESTORE / SW_SHOW
        # 先置顶再取消置顶，绕过 SetForegroundWindow 的前台锁限制
        user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0003)   # HWND_TOPMOST, SWP_NOMOVE|SWP_NOSIZE
        user32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, 0x0003)   # HWND_NOTOPMOST
        user32.SetForegroundWindow(hwnd)
    except Exception:  # noqa: BLE001 - 前台化失败不影响任务
        pass


def read_message() -> dict | None:
    raw = sys.stdin.buffer
    header = raw.read(4)
    if not header or len(header) < 4:
        return None
    (length,) = struct.unpack("<I", header)
    if length <= 0 or length > 1024 * 1024:
        return None
    data = raw.read(length)
    if len(data) < length:
        return None
    try:
        return json.loads(data.decode("utf-8"))
    except json.JSONDecodeError:
        return {}


def write_message(obj: dict) -> None:
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    sys.stdout.buffer.write(struct.pack("<I", len(data)))
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def main() -> None:
    if sys.stdin is None or sys.stdout is None:
        return
    msg = read_message()
    if not msg:
        return
    try:
        resp = handle_message(msg)
    except Exception as e:  # noqa: BLE001 - 顶层兜底，错误回传浏览器
        resp = {"ok": False, "error": str(e)[:300]}
    write_message(resp)


if __name__ == "__main__":
    main()
