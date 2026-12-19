"""浏览器集成（Chrome / Edge Native Messaging）安装与状态管理

职责：
1. 复制扩展目录 src/extension -> %APPDATA%/Aria2cUI/extension
   （固定路径保证「加载已解压的扩展程序」的扩展 ID 稳定）
2. 准备 native host 启动器（打包版复制 exe / 开发模式生成 host.bat）
   到 %APPDATA%/Aria2cUI/native/
3. 生成 native messaging manifest（com.aria2cui.host.json）
4. 写 HKCU 注册表（免管理员）：Chrome 与 Edge 的 NativeMessagingHosts 键

扩展链路：扩展 sendNativeMessage -> 浏览器按注册表拉起 host ->
host 读 config.json -> 调 aria2 RPC addUri -> 桌面应用轮询自动展示任务。
"""
from __future__ import annotations

import hashlib
import json
import logging
import shutil
import sys
from pathlib import Path

from src.backend.config import config_manager

logger = logging.getLogger(__name__)

HOST_NAME = "com.aria2cui.host"
CHROME_REG_KEY = rf"Software\Google\Chrome\NativeMessagingHosts\{HOST_NAME}"
EDGE_REG_KEY = rf"Software\Microsoft\Edge\NativeMessagingHosts\{HOST_NAME}"

NATIVE_HOST_EXE = "Aria2cUINativeHost.exe"


# ---------- 路径 ----------

def _data_dir() -> Path:
    return config_manager.data_dir


def extension_dest() -> Path:
    """扩展稳定安装目录（unpacked 扩展 ID 由该绝对路径决定）"""
    return _data_dir() / "extension"


def native_dir() -> Path:
    return _data_dir() / "native"


def manifest_file() -> Path:
    return native_dir() / f"{HOST_NAME}.json"


def _extension_source() -> Path:
    """定位随应用分发的扩展源目录（打包资源 / 源码树）"""
    candidates = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "src" / "extension")
        candidates.append(Path(sys.executable).parent / "src" / "extension")
    # 源码运行：src/backend/browser_integration.py -> src/extension
    candidates.append(Path(__file__).resolve().parent.parent / "extension")
    for c in candidates:
        if (c / "manifest.json").exists():
            return c
    raise FileNotFoundError(f"未找到浏览器扩展源目录，已尝试: {[str(c) for c in candidates]}")


def _host_launcher() -> str:
    """返回 native host 可执行入口的绝对路径（注册表 manifest.path 指向它）

    - 打包版：把随包分发的 Aria2cUINativeHost.exe 复制到 %APPDATA%/Aria2cUI/native/
      （不能直接指向主程序目录：onefile 更新换目录会导致注册表失效）
    - 开发版：生成 host.bat，用 python 运行 src/native_host/native_host.py
    """
    native_path = native_dir()
    native_path.mkdir(parents=True, exist_ok=True)

    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        source = base / "native_host"
        host = source / NATIVE_HOST_EXE
        if not host.is_file() or not (source / "_internal").is_dir():
            raise FileNotFoundError("发行包缺少浏览器通信组件，请重新安装完整版本")
        shutil.copytree(source, native_path, dirs_exist_ok=True)
        return str(native_path / NATIVE_HOST_EXE)

    # Native Messaging 需要真正的标准输入输出管道。
    python_cmd = Path(sys.executable).with_name("python.exe")
    script = Path(__file__).resolve().parent.parent / "native_host" / "native_host.py"
    bat = native_path / "host.bat"
    bat.write_text(
        "@echo off\nchcp 65001 >nul\n"
        f'"{python_cmd}" "{script}"\n',
        encoding="utf-8",
    )
    logger.info("浏览器集成：开发模式 native host %s (python=%s)", bat, python_cmd)
    return str(bat)


# ---------- 扩展 ID ----------

def _id_from_path_str(path_str: str) -> str:
    """Chrome 扩展 ID 算法：SHA256(路径字符串) hex，0-9a-f 映射为 a-p，取前 32 位"""
    # Chromium GenerateIdForPath 使用 Windows FilePath 的宽字符内存表示。
    if len(path_str) >= 2 and path_str[1] == ":":
        path_str = path_str[0].upper() + path_str[1:]
    digest = hashlib.sha256(path_str.encode("utf-16-le")).hexdigest()
    return "".join(chr(ord("a") + int(ch, 16)) for ch in digest[:32])


def extension_id(ext_dir: Path) -> str:
    """计算「加载已解压的扩展程序」的扩展 ID（标准形式路径）"""
    return _id_from_path_str(str(ext_dir.resolve()))


def _candidate_ids(ext_dir: Path) -> list[str]:
    forms = {str(ext_dir.resolve()), str(ext_dir)}
    ids = []
    for f in forms:
        eid = _id_from_path_str(f)
        if eid not in ids:
            ids.append(eid)
    return ids


# ---------- 安装与状态 ----------

def install() -> dict:
    """安装/修复浏览器集成，返回状态 dict（与 status() 同构）"""
    import winreg

    # 1. 复制扩展目录（固定路径 -> 扩展 ID 稳定）
    src = _extension_source()
    dest = extension_dest()
    shutil.copytree(src, dest, dirs_exist_ok=True)
    logger.info("浏览器集成：扩展已复制到 %s", dest)

    # 2. host 启动器
    host_path = _host_launcher()

    # 3. native messaging manifest
    manifest = {
        "name": HOST_NAME,
        "description": "Aria2cUI Native Messaging Host",
        "path": host_path,
        "type": "stdio",
        "allowed_origins": [f"chrome-extension://{eid}/" for eid in _candidate_ids(dest)],
    }
    native_path = native_dir()
    native_path.mkdir(parents=True, exist_ok=True)
    mfile = manifest_file()
    mfile.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    # 4. 写 HKCU 注册表（Chrome + Edge，免管理员）
    for key_path in (CHROME_REG_KEY, EDGE_REG_KEY):
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, None, 0, winreg.REG_SZ, str(mfile))
        logger.info("浏览器集成：已注册 HKCU\\%s", key_path)

    return status()


def status() -> dict:
    """返回 {chrome, edge, extension_dir}；注册表与 manifest 均存在才算已注册"""
    import winreg

    mfile = manifest_file()
    result = {"chrome": False, "edge": False, "extension_dir": str(extension_dest())}
    try:
        manifest = json.loads(mfile.read_text(encoding="utf-8"))
        if not Path(manifest["path"]).is_file() or not (extension_dest() / "manifest.json").is_file():
            return result
        if f"chrome-extension://{extension_id(extension_dest())}/" not in manifest["allowed_origins"]:
            return result
    except (OSError, ValueError, TypeError, KeyError):
        return result
    for browser, key_path in (("chrome", CHROME_REG_KEY), ("edge", EDGE_REG_KEY)):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                value, _ = winreg.QueryValueEx(key, None)
            result[browser] = bool(value) and mfile.exists() and str(value) == str(mfile)
        except OSError:
            result[browser] = False
    return result
