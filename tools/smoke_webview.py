"""Run in a standalone Windows process with an isolated profile, without installing extensions."""
from pathlib import Path
import os
import secrets
import socket
import sys
import tempfile
import threading
import time
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def run(folder):
    os.environ["APPDATA"] = folder
    from src.backend import main as app

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    cfg = app.AppConfig(default_download_dir=folder, aria2_rpc_port=port, bt_enable_dht=False,
                        aria2_rpc_secret=secrets.token_hex(16))
    assert app.config_manager.save_config(cfg)
    window = app.webview.create_window("Aria2cUI smoke", str(app.config_manager.frontend_dir / "index.html"),
                                       js_api=app.Api(), hidden=True, focus=False)
    window.events.closed += app.on_closed
    errors = []

    def check():
        threading.Thread(target=app.push_loop, args=(window,), daemon=True).start()
        try:
            for _ in range(80):
                if window.evaluate_js("!!document.querySelector('#connDot.ok') && !!document.querySelector('#appVersion').textContent"):
                    break
                time.sleep(0.25)
            else:
                raise RuntimeError(window.evaluate_js("document.body.innerText"))
            assert window.evaluate_js("""(() => {
                document.getElementById('btnSettings').click();
                document.getElementById('cfgLanguage').value='en';
                document.getElementById('cfgConnections').value='4';
                document.getElementById('btnSaveConfig').click();
                return true;
            })()""")
            for _ in range(60):
                if window.evaluate_js("document.getElementById('settingsModal').classList.contains('hidden')"):
                    break
                time.sleep(0.2)
            actual = window.evaluate_js("""(() => {
                document.getElementById('btnNewTask').click();
                const input=document.getElementById('taskUrls');
                input.value='https://huggingface.co/example/file';
                input.dispatchEvent(new Event('input'));
                return [document.getElementById('connText').textContent,
                        !!document.querySelector('#btnNewTask svg'),
                        document.getElementById('taskConnections').value,
                        document.getElementById('hfOptions').hidden];
            })()""")
            print("WebView2:", actual, flush=True)
            assert actual == ["Connected", True, "4", False]
        except Exception:
            errors.append(traceback.format_exc())
        finally:
            window.destroy()

    try:
        app.webview.start(check, gui="edgechromium", http_server=True, private_mode=True)
    finally:
        app.on_closed()
    if errors:
        raise RuntimeError(errors[0])
    assert not app.push_thread.is_alive()
    print("Window closed, polling stopped", flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        run(profile)
