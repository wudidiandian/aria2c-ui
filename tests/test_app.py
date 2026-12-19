import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch, Mock

import requests

# Import without loading or repairing the user's real history.
with tempfile.TemporaryDirectory() as sandbox, patch.dict(os.environ, APPDATA=sandbox):
    from src.backend import main, config, aria2_client, aria2_process, browser_integration
    from src.backend.models import AppConfig, DownloadTaskCreate
    from src.backend.history import HistoryStore
    from src.native_host import native_host

ROOT = Path(__file__).resolve().parents[1]


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Isolated(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.replace(patch.dict(os.environ, APPDATA=tmp.name))
        self.config = config.ConfigManager()
        self.client = aria2_client.Aria2Client()
        self.addCleanup(self.client.close)
        self.manager = aria2_process.Aria2ProcessManager()
        for mod in (main, aria2_client, aria2_process, browser_integration):
            self.replace(patch.object(mod, "config_manager", self.config))
        for mod in (main, aria2_process):
            self.replace(patch.object(mod, "aria2_client", self.client))
        self.replace(patch.object(main, "aria2_manager", self.manager))
        self.replace(patch.object(main, "history_store", HistoryStore(self.root / "history.json")))
        self.replace(patch.object(main, "aria2_start_state", main._Aria2StartState()))
        self.api = main.Api()
        self.cfg = AppConfig(default_download_dir=str(self.root / "自定义"),
                             aria2_rpc_port=free_port(), bt_enable_dht=False,
                             bt_listen_port=str(free_port()), aria2_rpc_secret=secrets.token_hex(16))
        self.assertTrue(self.config.save_config(self.cfg))

    def replace(self, obj):
        self.addCleanup(obj.stop)
        return obj.start()


class Unit(Isolated):
    def test_bad_settings_do_not_overwrite(self):
        before = self.config.config_file.read_bytes()
        for payload in [{"proxy_mode": "manual", "proxy_url": "socks5://localhost:7890"},
                        {"bt_listen_port": "65536"}, {"bt_listen_port": "100-99"},
                        {"max_overall_download_limit": "bad"}]:
            with self.assertRaises(ValueError):
                self.api.save_config(payload)
        self.assertEqual(before, self.config.config_file.read_bytes())
        self.assertEqual(config.parse_limit("1.5M"), "1572864")
        self.assertNotIn("aria2_rpc_secret", self.config.public_config())

    def test_corrupt_history(self):
        p = self.root / "bad.json"
        p.write_text(json.dumps([{"gid": "bad"}, {"gid": "good", "save_dir": "",
                                                    "urls": [], "status": "complete"}]))
        h = HistoryStore(p)
        self.assertEqual(["good"], [i["gid"] for i in h.entries()])
        self.assertTrue(p.with_suffix(".bad.json").exists())
        self.assertTrue(h.remove("good"))
        self.assertIn("good", HistoryStore(p).deleted_gids())

    def test_atomic_failure(self):
        before = self.config.config_file.read_bytes()
        with patch("src.backend.storage.os.replace", side_effect=OSError()):
            self.assertFalse(self.config.save_config(self.cfg.model_copy(update={"default_splits": 8})))
        self.assertEqual(before, self.config.config_file.read_bytes())

    def test_write_timeout_reconciled(self):
        with patch.object(self.client._get_session(), "post") as post:
            def rpc(*args, **kwargs):
                body = kwargs["json"]
                if body["method"] == "aria2.addUri":
                    self.gid = body["params"][-1]["gid"]
                    raise requests.ReadTimeout()
                self.assertEqual(body["method"], "aria2.tellStatus")
                self.assertEqual(body["params"][1], self.gid)
                return Mock(json=lambda: {"result": {"gid": self.gid}})
            post.side_effect = rpc
            ids = self.client.add_task(DownloadTaskCreate(urls=["http://example.test/file"]))
            self.assertEqual(ids, [self.gid])
            self.assertEqual(post.call_count, 2)

    def test_uncertain_retry_checks_previous_gid(self):
        with patch.object(self.client, "call") as rpc:
            def respond(method, params):
                if method == "aria2.addUri":
                    self.sent_gid = params[-1]["gid"]
                    raise aria2_client.Aria2Unavailable("offline")
                if rpc.call_count == 2:
                    raise aria2_client.Aria2Unavailable("offline")
                return {"gid": self.sent_gid}
            rpc.side_effect = respond
            payload = {"urls": ["http://example.test/one"]}
            self.assertTrue(self.api.create_task(payload)["failed"][0]["uncertain"])
            self.assertEqual(self.api.create_task(payload)["gids"], [self.sent_gid])
            self.assertEqual([entry.args[0] for entry in rpc.call_args_list],
                             ["aria2.addUri", "aria2.tellStatus", "aria2.tellStatus"])

    def test_legacy_proxy_defaults(self):
        old = self.cfg.model_dump()
        del old["proxy_mode"]
        self.config.config_file.write_text(json.dumps(old))
        with patch.dict(os.environ, HTTPS_PROXY="http://localhost:1111"), \
                patch.object(config.ConfigManager, "_system_proxy", return_value="http://localhost:1111"):
            self.assertEqual(config.ConfigManager().config.proxy_mode, "system")
            self.assertNotIn("HTTPS_PROXY", self.manager.download_environment())

    def test_batch_failure(self):
        with patch.object(self.client, "_create", side_effect=["a", aria2_client.Aria2Error("bad"), "c"]):
            result = self.api.create_task({"urls": ["a", "b", "c"]})
        self.assertEqual(result["gids"], ["a", "c"])
        self.assertEqual(result["failed"][0]["index"], 1)

    def test_seeding_options(self):
        for value, expected in [(-1, ["--seed-time=0"]), (0, []), (1, ["--seed-time=1"])]:
            self.cfg.bt_seed_time = value
            cmd = self.manager._build_command(Path("aria2c.exe"))
            self.assertEqual([x for x in cmd if x.startswith("--seed-time=")], expected)

    def test_legacy_invalid_config(self):
        self.config.config_file.write_text("{")
        other = config.ConfigManager()
        self.assertTrue(other.config)
        self.assertTrue(other.load_error)
        self.assertEqual(self.config.config_file.read_text(), "{")

    def test_close_once(self):
        with patch.object(main, "closing", threading.Event()), patch.object(self.manager, "stop") as stop:
            main.on_closed()
            main.on_closed()
            stop.assert_called_once()

    def test_host_ping_needs_engine(self):
        with patch.object(native_host, "aria2_call", side_effect=OSError()):
            with self.assertRaises(OSError):
                native_host.handle_message({"type": "ping"})

    def test_extension_id_and_mask(self):
        path = r"C:\Users\Example\extension"
        expected = hashlib.sha256(path.encode("utf-16-le")).hexdigest()[:32]
        expected = "".join(chr(97 + int(v, 16)) for v in expected)
        self.assertEqual(browser_integration._id_from_path_str(path), expected)
        self.assertNotIn("private", str(aria2_process.mask_secret(["--all-proxy=http://private@proxy"])))


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        data = b"z" * (4 * 1024 * 1024 if self.path.endswith("big") else 1024)
        start = int(self.headers.get("Range", "bytes=0-").split("=")[1].split("-")[0])
        self.send_response(206 if start else 200)
        if start:
            self.send_header("Content-Range", f"bytes {start}-{len(data)-1}/{len(data)}")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(len(data) - start))
        self.end_headers()
        try:
            self.wfile.write(data[start:])
        except OSError:
            pass

    def log_message(self, *args):
        pass


@unittest.skipUnless(sys.platform == "win32", "uses the bundled Windows engine")
class Integration(Isolated):
    def wait_for(self, gid, status):
        for _ in range(120):
            detail = self.client.get_task_status(gid)
            if detail["status"] == status:
                return detail
            time.sleep(.1)
        self.fail(str(detail))

    def test_engine(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}/"
        self.addCleanup(self.manager.stop)
        self.manager.start()
        self.assertTrue(self.manager._owns_rpc())
        other = aria2_process.Aria2ProcessManager()
        other.start()
        self.assertTrue(other.external)
        other.stop()
        self.assertTrue(self.client.ping())

        for limit, tracker, expected in [("2M", url, "2097152"), (None, None, "0")]:
            response = self.api.save_config({"max_overall_download_limit": limit,
                                             "bt_trackers": tracker, "default_connections": 4,
                                             "default_splits": 4, "max_concurrent_downloads": 1})
            self.assertNotIn("warning", response, response)
            opts = self.client.call("aria2.getGlobalOption")
            self.assertEqual(opts["max-overall-download-limit"], expected)
            self.assertEqual(opts.get("bt-tracker", ""), tracker or "")
            self.assertEqual(response["config"]["default_connections"], 4)
        self.check_host(url)
        gids = self.api.create_task({"urls": [url + "one", url + "two"]})["gids"]
        self.assertEqual(len(gids), 2)
        for gid in gids:
            self.wait_for(gid, "complete")
        main.collect_tasks()
        self.assertEqual((Path(self.cfg.default_download_dir) / "one").stat().st_size, 1024)
        self.api.remove_task(gids[0])
        self.assertIn(gids[0], HistoryStore(self.root / "history.json").deleted_gids())
        self.api.save_config({"max_overall_download_limit": "256K"})
        g1, g2 = self.api.create_task({"urls": [url + "big", url + "queued"]})["gids"]
        self.wait_for(g1, "active")
        self.assertEqual(self.api.resume_task(g2)["status"], "waiting")
        self.api.pause_task(g2)
        time.sleep(1.2)
        self.api.pause_task(g1)
        self.wait_for(g1, "paused")
        self.manager.stop()
        self.assertTrue(self.config.session_file.exists())
        new = aria2_process.Aria2ProcessManager()
        self.addCleanup(new.stop)
        self.replace(patch.object(main, "aria2_manager", new))
        new.start()
        self.assertNotIn(gids[0], {t.gid for t in main.collect_tasks()})
        self.assertIn(gids[1], {t.gid for t in main.collect_tasks()})
        self.api.save_config({"max_overall_download_limit": None})
        self.api.resume_task(g1)
        self.wait_for(g1, "complete")
        self.assertEqual((Path(self.cfg.default_download_dir) / "big").read_bytes(), b"z" * 4194304)
        self.check_torrent()
        self.assertEqual(new._restart_count, 0)
        self.assertTrue(new._owns_rpc())

    def check_host(self, url):
        commands = [[sys.executable, "-B", "src/native_host/native_host.py"]]
        exe = ROOT / "build/host-dist/Aria2cUINativeHost/Aria2cUINativeHost.exe"
        if exe.exists():
            commands.append([str(exe)])
        for i, command in enumerate(commands):
            def call(payload):
                body = json.dumps(payload).encode()
                response = subprocess.check_output(command, input=struct.pack("<I", len(body))+body,
                                                   cwd=ROOT, timeout=10)
                self.assertEqual(struct.unpack("<I", response[:4])[0], len(response)-4)
                return json.loads(response[4:])
            self.assertIn("engine", call({"type": "ping"}))
            gid = secrets.token_hex(8)
            self.assertTrue(call({"type": "prepare", "url": url + "host" + str(i), "gid": gid})["ok"])
            self.wait_for(gid, "paused")
            self.assertTrue(call({"type": "activate", "gid": gid})["ok"])
            self.wait_for(gid, "complete")

    def check_torrent(self):
        target = self.root / "big.torrent"
        target.write_bytes(b"d7:comment1600000:" + b"x"*1600000 +
                           b"4:infod5:filesld6:lengthi1e4:pathl1:aeed6:lengthi1e4:pathl1:beee"
                           b"4:name3:abc12:piece lengthi16384e6:pieces20:" + b"a"*20 + b"ee")
        with self.assertRaises(ValueError):
            self.api.create_torrent_task({"path": str(target), "files": [3]})
        gid, = self.api.create_torrent_task({"path": str(target), "files": [1]})["gids"]
        self.wait_for(gid, "active")
        with self.assertRaises(ValueError):
            self.api.set_task_files(gid, [3])
        self.api.set_task_files(gid, [2])
        self.assertEqual([f["selected"] for f in self.api.get_task_files(gid)["files"]], [False, True])
        self.api.remove_task(gid)
        target.write_bytes(b"x" * (10 * 1024 * 1024 + 1))
        with self.assertRaises(ValueError):
            self.api.parse_torrent_file({"path": str(target)})
