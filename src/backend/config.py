import os
import json
import re
import threading
import shutil
from decimal import Decimal
from urllib.parse import urlsplit
from .storage import atomic_json
from pathlib import Path
from typing import Optional
from .models import AppConfig


def parse_limit(value: str) -> str:
    value = value.strip().upper()
    if not re.fullmatch(r"[0-9]{1,15}(?:\.[0-9]{1,6})?[KMG]?", value):
        raise ValueError("限速格式错误，请使用 500K、2M 或每秒字节数")
    multiplier = {"K": 1024, "M": 1024**2, "G": 1024**3}.get(value[-1], 1)
    size = int(Decimal(value.rstrip("KMG")) * multiplier)
    if size > 2**63 - 1:
        raise ValueError("限速值过大")
    return str(size)


def _parse_windows_proxy(server: str) -> Optional[str]:
    """解析 Windows ProxyServer 值，返回形如 http://host:port 的代理地址

    支持两种格式：
    - "127.0.0.1:7890"（对所有协议生效）
    - "http=127.0.0.1:7890;https=127.0.0.1:7890"（按协议区分，优先取 https/http）
    """
    server = (server or "").strip()
    if not server:
        return None
    if "=" not in server and ";" not in server:
        candidate = server if "://" in server else f"http://{server}"
        return candidate
    per_proto = {}
    for part in server.split(";"):
        if "=" in part:
            proto, addr = part.split("=", 1)
            proto, addr = proto.strip().lower(), addr.strip()
            if proto and addr:
                per_proto[proto] = addr
    addr = per_proto.get("https") or per_proto.get("http")
    if not addr:
        return None
    return addr if "://" in addr else f"http://{addr}"


class ConfigManager:
    """配置管理器

    用户数据（配置/会话/日志/默认下载目录）统一放在 %APPDATA%/Aria2cUI，
    与程序目录解耦，避免打包后写入 _internal 或 Program Files 失败。
    程序资源（前端文件、aria2c.exe）仍按 __file__ 相对定位。
    """

    def __init__(self):
        # 程序资源根目录：源码运行 = 项目根；PyInstaller 运行 = _internal
        self.app_dir = Path(__file__).parent.parent.parent
        self.frontend_dir = Path(__file__).parent.parent / "frontend"

        # 用户数据目录
        appdata = os.getenv("APPDATA")
        self.data_dir = (Path(appdata) / "Aria2cUI") if appdata else self.app_dir / "data"
        self.config_file = self.data_dir / "config.json"
        self.session_file = self.data_dir / "aria2.session"
        self.log_dir = self.data_dir / "logs"
        self.downloads_dir = self.data_dir / "downloads"

        self.aria2c_dir = self.app_dir / "aria2c"
        self._config: Optional[AppConfig] = None
        self._lock = threading.RLock()
        self.load_error = None

    # ---------- 配置读写 ----------

    @property
    def config(self) -> AppConfig:
        with self._lock:
            if self._config is None:
                self._config = self._load_config()
            return self._config

    def _load_config(self) -> AppConfig:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        data = self._read_config_file(self.config_file)

        # 兼容旧版本：首次升级时从程序目录导入旧 config.json
        if data is None:
            legacy = self.app_dir / "config.json"
            if legacy.exists() and legacy.resolve() != self.config_file.resolve():
                data = self._read_config_file(legacy)

        if data is not None:
            try:
                # 忽略未知字段，缺失字段用默认值，避免旧配置导致崩溃
                config = AppConfig.model_validate(data)
                # 旧版未选择代理模式时沿用原环境中与系统一致的代理。
                if "proxy_mode" not in data:
                    env_proxy = os.getenv("HTTPS_PROXY") or os.getenv("HTTP_PROXY")
                    if env_proxy and env_proxy.rstrip("/") == (self._system_proxy() or "").rstrip("/"):
                        config.proxy_mode = "system"
            except ValueError:
                self.load_error = "配置损坏，原文件已保留，请检查并重新保存设置"
                config = self._default_config()
        else:
            config = self._default_config()

        if not self.config_file.exists() and not self.load_error:
            if not self.save_config(config):
                self.load_error = "配置写入失败，请检查目录权限"
        return config

    def _read_config_file(self, path: Path) -> Optional[dict]:
        if not path.exists():
            return None
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (ValueError, OSError):
            self.load_error = "无法读取配置，请检查后重新保存设置"
            return None

    def _default_config(self) -> AppConfig:
        return AppConfig(
            default_download_dir=str(self.downloads_dir),
            default_connections=16,
            default_splits=16,
            max_concurrent_downloads=5,
            aria2_rpc_port=16800,
        )

    def save_config(self, config: AppConfig) -> bool:
        with self._lock:
            try:
                if self.config_file.is_file():
                    shutil.copy2(self.config_file, self.config_file.with_suffix(".bak"))
                atomic_json(self.config_file, config.model_dump())
                self._config = config
                self.load_error = None
                return True
            except OSError:
                return False

    def validate(self, config: AppConfig):
        if not os.path.isabs(config.default_download_dir):
            raise ValueError("默认下载目录必须为绝对路径")
        if config.max_overall_download_limit:
            parse_limit(config.max_overall_download_limit)
        if not re.fullmatch(r"[0-9]{1,5}(-[0-9]{1,5})?", config.bt_listen_port):
            raise ValueError("BT 端口格式错误")
        ports = list(map(int, config.bt_listen_port.split("-")))
        if not 1 <= ports[0] <= ports[-1] <= 65535:
            raise ValueError("BT 端口范围应为 1–65535")
        self.resolve_proxy(config)

    # ---------- 代理 ----------

    def resolve_proxy(self, config=None) -> Optional[str]:
        c = config or self.config
        if c.proxy_mode == "none":
            return None
        if c.proxy_mode == "manual":
            url = (c.proxy_url or "").strip()
            if not url:
                raise ValueError("请填写 HTTP 代理地址")
        elif c.proxy_mode == "system":
            url = self._system_proxy()
            if not url:
                return None
        else:
            raise ValueError("未知代理模式")
        if "://" not in url:
            url = "http://" + url
        try:
            parts = urlsplit(url)
            if (parts.scheme != "http" or not parts.hostname or parts.port == 0
                    or parts.path not in ("", "/") or parts.query or parts.fragment
                    or any(ch.isspace() for ch in url)):
                raise ValueError
        except ValueError:
            raise ValueError("内置 aria2 仅支持 HTTP 代理，请检查地址与端口") from None
        return url.rstrip("/")

    @staticmethod
    def _system_proxy() -> Optional[str]:
        """读取 Windows 系统代理（IE/系统设置），未启用返回 None"""
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
            ) as key:
                enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
                if not enabled:
                    return None
                server, _ = winreg.QueryValueEx(key, "ProxyServer")
                return _parse_windows_proxy(server)
        except (OSError, ImportError):
            return None

    def public_config(self) -> dict:
        """返回可下发给前端的安全配置（不含 RPC 密钥）"""
        c = self.config
        return {
            "language": c.language,
            "default_download_dir": c.default_download_dir,
            "default_connections": c.default_connections,
            "default_splits": c.default_splits,
            "max_concurrent_downloads": c.max_concurrent_downloads,
            "max_overall_download_limit": c.max_overall_download_limit,
            "proxy_mode": c.proxy_mode,
            "proxy_url": c.proxy_url,
            "bt_seed_ratio": c.bt_seed_ratio,
            "bt_seed_time": c.bt_seed_time,
            "bt_listen_port": c.bt_listen_port,
            "bt_enable_dht": c.bt_enable_dht,
            "bt_trackers": c.bt_trackers,
        }

    # ---------- 路径 ----------

    def get_aria2c_path(self) -> str:
        aria2c_exe = self.aria2c_dir / "aria2c.exe"
        if aria2c_exe.exists():
            return str(aria2c_exe)
        return "aria2c"

    def ensure_downloads_dir(self) -> str:
        path = Path(self.config.default_download_dir or self.downloads_dir)
        path.mkdir(parents=True, exist_ok=True)
        return str(path)

    def get_rpc_url(self) -> str:
        return f"http://127.0.0.1:{self.config.aria2_rpc_port}/jsonrpc"


config_manager = ConfigManager()
