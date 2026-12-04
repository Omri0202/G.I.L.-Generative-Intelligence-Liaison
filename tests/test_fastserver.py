"""
The local web servers must not ask the network for this computer's name (socket.getfqdn) when they start: on a Mac whose
lookup is slow that blocked the app's web server thread for half a minute (seen on the GitHub test Macs).
"""
import ast, json, os, sys, threading, unittest, urllib.request
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
ROOT = Path(__file__).resolve().parent.parent

import fastserver


class _Hello(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"hello")

    def log_message(self, *a):
        pass


class TestQuickServer(unittest.TestCase):
    def test_it_starts_and_answers_without_asking_for_the_computers_name(self):
        with patch("socket.getfqdn", side_effect=AssertionError("the name was asked for")):
            srv = fastserver.QuickHTTPServer(("127.0.0.1", 0), _Hello)
        try:
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            port = srv.server_address[1]
            self.assertEqual(srv.server_name, "127.0.0.1")
            self.assertEqual(srv.server_port, port)
            self.assertEqual(urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10).read(), b"hello")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_a_slow_name_lookup_cannot_hold_it_up(self):
        import time

        def slow(*a, **k):
            time.sleep(20)
            return "x"
        with patch("socket.getfqdn", slow):
            began = time.time()
            srv = fastserver.QuickHTTPServer(("127.0.0.1", 0), _Hello)
            took = time.time() - began
        srv.server_close()
        self.assertLess(took, 5)

    def test_the_servers_the_app_uses_are_all_quick_ones(self):
        import chat_web, gesture_hub, vigil_chat
        for mod in (gesture_hub, vigil_chat):
            self.assertTrue(issubclass(mod._Server, fastserver.QuickHTTPServer), mod.__name__)
        self.assertIs(chat_web.ThreadingHTTPServer, fastserver.QuickHTTPServer)
        for name in ("auth.py", "face_login.py"):
            self.assertIn("QuickHTTPServer", (ROOT / name).read_text(encoding="utf-8"), name)

    def test_no_plain_threading_server_is_built_anywhere_in_the_app(self):
        for path in sorted(ROOT.glob("*.py")):
            if path.name.startswith("_") or path.name == "fastserver.py":
                continue
            text = path.read_text(encoding="utf-8-sig")
            if "ThreadingHTTPServer" not in text:
                continue
            for line in text.splitlines():
                if "import" in line and "ThreadingHTTPServer" in line:
                    self.assertIn("QuickHTTPServer", line, f"{path.name}: {line.strip()}")


if __name__ == "__main__":
    unittest.main()
