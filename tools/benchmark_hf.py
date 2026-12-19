"""Opt-in Hugging Face download benchmark. Uses a private aria2 process and temp files."""
import argparse
import hashlib
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

URL = ("https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/"
       "resolve/1110a243fdf4706b3f48f1d95db1a4f5529b4d41/model.safetensors")
DIGEST = "53aa51172d142c89d9012cce15ae4d6cc0ca6895895114379cacb4fab128d9db"
SIZE = 90868376
QWEN = ("https://huggingface.co/Qwen/Qwen2.5-0.5B/resolve/"
        "060db6499f32faf8b98477b0a26969ef7d8b9987/model.safetensors",
        "88c142557820ccad55bb59756bfcfcf891de9cc6202816bd346445188a0ed342", 988097824)
MIB = 1024 ** 2


def measure(client, root, count, timeout, model):
    url, expected, length = model
    from src.backend.models import DownloadTaskCreate
    target = root / f"model-{count}.safetensors"
    started = time.monotonic()
    gid, = client.add_task(DownloadTaskCreate(urls=[url], save_dir=str(root),
                                              connections=count, splits=count, filename=target.name))
    last, previous = started, 0
    print(f"connections={count}, seconds, MiB, interval MiB/s, connections", flush=True)
    while True:
        time.sleep(0.5)
        item = client.get_task_status(gid, ["status", "completedLength", "connections", "errorCode"])
        now = time.monotonic()
        elapsed = now - started
        size = int(item["completedLength"])
        if now - last >= 1 or item["status"] in ("complete", "error"):
            speed = (size - previous) / (now - last) / MIB
            print(f"{elapsed:.2f}, {size/MIB:.2f}, {speed:.2f}, {item.get('connections', 0)}", flush=True)
            last, previous = now, size
        if item["status"] == "complete":
            digest = hashlib.sha256()
            with target.open("rb") as stream:
                for chunk in iter(lambda: stream.read(MIB), b""):
                    digest.update(chunk)
            if size != length or digest.hexdigest() != expected:
                raise ValueError("model size or SHA256 mismatch")
            print(f"verified {count}x: {size/MIB/elapsed:.2f} MiB/s including setup", flush=True)
            return
        if elapsed > timeout or item["status"] == "error":
            print("incomplete", item.get("errorCode"), flush=True)
            client.remove_task(gid)
            return


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("counts", type=int, nargs="+", choices=range(1, 17))
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--qwen", action="store_true", help="Use a 988 MB model per run")
    args = parser.parse_args()
    if len(set(args.counts)) != len(args.counts):
        parser.error("Use distinct connection counts")
    with tempfile.TemporaryDirectory(prefix="aria2-hf-") as folder:
        os.environ["APPDATA"] = folder
        os.environ["NO_PROXY"] = "localhost,127.0.0.1"
        from src.backend.aria2_client import aria2_client as client
        from src.backend.aria2_process import aria2_manager as manager
        from src.backend.config import config_manager as config
        from src.backend.models import AppConfig
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        settings = AppConfig(default_download_dir=folder, bt_enable_dht=False, proxy_mode="system",
                             aria2_rpc_secret=secrets.token_hex(16), aria2_rpc_port=port)
        if not config.save_config(settings):
            raise RuntimeError("temporary config failed")
        print("system proxy:", bool(config.resolve_proxy()), flush=True)
        cmd = manager._build_command(Path(config.get_aria2c_path()))
        cmd += ["--enable-dht6=false", "--follow-torrent=false"]
        proc = subprocess.Popen(cmd, cwd=folder, env=manager.download_environment(), stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            for _ in range(60):
                if proc.poll() is not None:
                    raise RuntimeError("private engine exited")
                if client.ping():
                    break
                time.sleep(0.1)
            else:
                raise RuntimeError("private RPC failed")
            for count in args.counts:
                measure(client, Path(folder), count, args.timeout, QWEN if args.qwen else (URL, DIGEST, SIZE))
        finally:
            if proc.poll() is None:
                client.shutdown()
                try:
                    proc.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    proc.wait(5)
            client.close()


if __name__ == "__main__":
    main()
