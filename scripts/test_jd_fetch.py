"""抓招聘页正文：能抓，但只抓该抓的。

这是一个「用户让我去访问一个 URL」的入口，等于把服务器放进用户的请求里。
必须挡住的：内网、回环、链路本地（云元数据 169.254.169.254）、非 HTTP、
非常见端口、跳转绕过、超大响应、非 HTML。
"""
from __future__ import annotations

import http.server
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import jd_fetch  # noqa: E402


def _fake_dns(ip: str):
    def _gai(host, port, *a, **kw):
        return [(2, 1, 6, "", (ip, port or 80))]
    return _gai


class GuardTest(unittest.TestCase):
    def test_rejects_non_http_scheme(self):
        for url in ("ftp://example.com/x", "file:///etc/passwd", "javascript:alert(1)"):
            with self.assertRaises(jd_fetch.JDFetchError) as cm:
                jd_fetch.guard_url(url)
            self.assertEqual(cm.exception.code, "JD_URL_BAD")

    def test_rejects_empty_and_overlong(self):
        for url in ("", "http://" + "a" * 3000):
            with self.assertRaises(jd_fetch.JDFetchError):
                jd_fetch.guard_url(url)

    def test_rejects_private_ranges(self):
        for url in ("http://127.0.0.1/x", "http://10.0.0.5/x", "http://192.168.1.1/x",
                    "http://172.16.0.9/x", "http://169.254.169.254/latest/meta-data",
                    "http://[::1]/x"):
            with self.assertRaises(jd_fetch.JDFetchError) as cm:
                jd_fetch.guard_url(url)
            self.assertEqual(cm.exception.code, "JD_BLOCKED", url)

    def test_rejects_unusual_ports(self):
        with mock.patch("socket.getaddrinfo", _fake_dns("93.184.216.34")):
            with self.assertRaises(jd_fetch.JDFetchError) as cm:
                jd_fetch.guard_url("http://example.com:22/x")
        self.assertEqual(cm.exception.code, "JD_BLOCKED")

    def test_allows_public_host(self):
        with mock.patch("socket.getaddrinfo", _fake_dns("93.184.216.34")):
            self.assertEqual(jd_fetch.guard_url("https://example.com/jobs/1"),
                             "https://example.com/jobs/1")

    def test_hostname_resolving_to_private_is_blocked(self):
        # DNS 指向内网也要挡：只查字面量 IP 是不够的
        with mock.patch("socket.getaddrinfo", _fake_dns("10.1.2.3")):
            with self.assertRaises(jd_fetch.JDFetchError) as cm:
                jd_fetch.guard_url("http://evil.example.com/x")
        self.assertEqual(cm.exception.code, "JD_BLOCKED")


class StripHtmlTest(unittest.TestCase):
    def test_main_content_wins(self):
        html = """<html><body>
        <nav>导航 首页 登录</nav>
        <main><h1>AI 产品经理</h1><p>负责大模型应用的产品设计。</p>
        <ul><li>熟悉 Prompt</li><li>会 SQL</li></ul><script>var x=1</script></main>
        <footer>版权所有</footer></body></html>"""
        title, text = jd_fetch._strip_html(html)
        self.assertEqual(title, "AI 产品经理")
        self.assertIn("负责大模型应用", text)
        self.assertIn("· 熟悉 Prompt", text)
        self.assertNotIn("导航", text)
        self.assertNotIn("版权所有", text)
        self.assertNotIn("var x", text)

    def test_entities_and_breaks(self):
        title, text = jd_fetch._strip_html("<p>a &amp; b<br>c</p>")
        self.assertIn("a & b", text)
        self.assertIn("c", text)


class _Handler(http.server.BaseHTTPRequestHandler):
    mode = "ok"

    def do_GET(self):  # noqa: N802
        if self.path == "/big":
            body = b"<html><body>" + b"x" * (jd_fetch.MAX_BYTES + 1024) + b"</body></html>"
            ctype = "text/html; charset=utf-8"
        elif self.path == "/json":
            body = b'{"a":1}'
            ctype = "application/json"
        elif self.path == "/short":
            body = "<html><body>太短</body></html>".encode()
            ctype = "text/html; charset=utf-8"
        elif self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/ok")
            self.end_headers()
            return
        else:
            body = ("<html><head><title>岗位</title></head><body><main>"
                    + "负责大模型应用的产品设计与评测。" * 8
                    + "</main></body></html>").encode()
            ctype = "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *a):
        pass


class FetchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def fetch(self, path):
        # 只在这一层放开回环：guard_url 本身另有专门的测试盯着
        with mock.patch.object(jd_fetch, "guard_url", lambda u: u):
            return jd_fetch.fetch(f"http://127.0.0.1:{self.port}{path}")

    def test_ok_path_extracts_text(self):
        out = self.fetch("/ok")
        self.assertTrue(out["ok"])
        self.assertGreaterEqual(out["chars"], jd_fetch.MIN_CHARS)
        self.assertIn("大模型", out["text"])
        self.assertEqual(out["title"], "岗位")

    def test_redirect_is_followed(self):
        out = self.fetch("/redirect")
        self.assertTrue(out["ok"], out)
        self.assertIn("大模型", out["text"])

    def test_non_html_is_rejected(self):
        with self.assertRaises(jd_fetch.JDFetchError) as cm:
            self.fetch("/json")
        self.assertEqual(cm.exception.code, "JD_NOT_HTML")

    def test_too_big_is_rejected(self):
        with self.assertRaises(jd_fetch.JDFetchError) as cm:
            self.fetch("/big")
        self.assertEqual(cm.exception.code, "JD_TOO_BIG")

    def test_too_short_is_rejected(self):
        with self.assertRaises(jd_fetch.JDFetchError) as cm:
            self.fetch("/short")
        self.assertEqual(cm.exception.code, "JD_TOO_SHORT")

    def test_unreachable_is_a_clean_error(self):
        with mock.patch.object(jd_fetch, "guard_url", lambda u: u):
            with self.assertRaises(jd_fetch.JDFetchError) as cm:
                jd_fetch.fetch("http://127.0.0.1:1/x", timeout=1)
        self.assertEqual(cm.exception.code, "JD_FETCH_FAIL")


if __name__ == "__main__":
    unittest.main()
