"""把一个公开招聘链接的正文抓下来，交给 JD 输入框。

这个功能天生是 SSRF 的入口：用户能让服务器去访问任意地址。所以防线不是
"检查一下字符串里有没有 localhost"，而是每一跳都解析域名、逐个 IP 判内网，
重定向也要重新判——只看第一跳等于没看。

明确的取舍：
- 只接受 80/443/8080/8443。招聘页不会跑在 22 端口上，放开端口只会多一条内网探测路。
- 响应体上限 512KB、超时 10 秒。抓的是 JD 正文，不是下载文件。
- 抓不到就让人手动粘贴，不重试、不猜。反爬页面伪装成 200 时，字数会露馅。
"""
from __future__ import annotations

import html
import ipaddress
import re
import socket
import urllib.error
import urllib.parse
import urllib.request

MAX_BYTES = 512 * 1024
MAX_CHARS = 8000
MIN_CHARS = 80
TIMEOUT = 10
ALLOWED_PORTS = {80, 443, 8080, 8443}
ALLOWED_SCHEMES = {"http", "https"}
UA = "resume-reviewer/2.9 (+jd-fetch)"
MAX_REDIRECTS = 3

_BLOCKED_HOSTS = {"localhost", "localhost.localdomain", "metadata.google.internal"}


class JDFetchError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _ip_is_internal(raw: str) -> bool:
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError:
        return True
    return (
        ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
        or ip.is_reserved or ip.is_unspecified
    )


def guard_url(url: str) -> str:
    """校验并归一化 URL；任何一条不满足就抛 JDFetchError。"""
    raw = (url or "").strip()
    if not raw:
        raise JDFetchError("JD_URL_BAD", "链接是空的。")
    if len(raw) > 2000:
        raise JDFetchError("JD_URL_BAD", "链接太长，确认是不是粘错了。")
    if not re.match(r"^https?://", raw, re.I):
        raise JDFetchError("JD_URL_BAD", "只支持 http/https 开头的链接。")
    parts = urllib.parse.urlsplit(raw)
    if parts.scheme.lower() not in ALLOWED_SCHEMES:
        raise JDFetchError("JD_URL_BAD", "只支持 http/https 链接。")
    host = (parts.hostname or "").strip()
    if not host:
        raise JDFetchError("JD_URL_BAD", "链接里没有域名。")
    if host.lower() in _BLOCKED_HOSTS:
        raise JDFetchError("JD_BLOCKED", "这个地址指向本机，不能抓。")
    try:
        port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
    except ValueError:
        raise JDFetchError("JD_URL_BAD", "端口写错了。") from None
    if port not in ALLOWED_PORTS:
        raise JDFetchError("JD_BLOCKED", f"只允许 80/443/8080/8443 端口，收到 {port}。")

    # 字面量 IP 也要过一遍：http://10.0.0.1/ 不会经过 DNS
    try:
        if _ip_is_internal(str(ipaddress.ip_address(host))):
            raise JDFetchError("JD_BLOCKED", "这个地址在内网，不能抓。")
    except ValueError:
        pass  # 不是 IP，继续走 DNS 解析

    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise JDFetchError("JD_FETCH_FAIL", f"解析不了域名 {host}。") from None
    if not infos:
        raise JDFetchError("JD_FETCH_FAIL", f"解析不了域名 {host}。")
    for info in infos:
        addr = info[4][0]
        if _ip_is_internal(addr):
            # 域名解析到内网（含 DNS rebinding 的第一跳）同样拦掉
            raise JDFetchError("JD_BLOCKED", "这个域名指向内网地址，不能抓。")
    return urllib.parse.urlunsplit((
        parts.scheme.lower(), parts.netloc, parts.path or "/", parts.query, "",
    ))


class _ValidatingRedirect(urllib.request.HTTPRedirectHandler):
    """每一跳都重新过 guard_url。只校验第一跳是这类实现最常见的洞。"""

    max_redirections = MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        target = urllib.parse.urljoin(req.full_url, newurl)
        guard_url(target)
        return super().redirect_request(req, fp, code, msg, headers, target)


def _strip_html(raw: str) -> tuple[str, str]:
    title = ""
    m = re.search(r"<title[^>]*>(.*?)</title>", raw, re.S | re.I)
    if m:
        title = html.unescape(re.sub(r"\s+", " ", m.group(1))).strip()[:120]
    if not title:
        # 不少招聘页 <title> 是空的或只剩站点名，页内 h1 才是岗位名
        m = re.search(r"<h1[^>]*>(.*?)</h1>", raw, re.S | re.I)
        if m:
            title = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", m.group(1)))).strip()[:120]

    body = raw
    m = re.search(r"<(main|article)\b[^>]*>(.*?)</\1>", raw, re.S | re.I)
    if m:
        body = m.group(2)
    else:
        m = re.search(r"<body\b[^>]*>(.*?)</body>", raw, re.S | re.I)
        if m:
            body = m.group(1)

    body = re.sub(r"<(script|style|noscript|svg|nav|footer|header|aside)\b[^>]*>.*?</\1>",
                  " ", body, flags=re.S | re.I)
    body = re.sub(r"<!--.*?-->", " ", body, flags=re.S)
    body = re.sub(r"<br\s*/?>", "\n", body, flags=re.I)
    body = re.sub(r"</(p|div|li|tr|h[1-6])>", "\n", body, flags=re.I)
    body = re.sub(r"<li\b[^>]*>", "\n· ", body, flags=re.I)
    body = re.sub(r"<[^>]+>", " ", body)
    body = html.unescape(body)
    body = body.replace("\u00a0", " ").replace("\u3000", " ")
    lines = []
    for line in body.splitlines():
        line = re.sub(r"[ \t\f\v]+", " ", line).strip()
        if line:
            lines.append(line)
    return title, "\n".join(lines)


def fetch(url: str, timeout: float = TIMEOUT) -> dict:
    """抓取并抽正文。失败抛 JDFetchError；成功返回 {ok, title, text, chars, final_url}。"""
    safe = guard_url(url)
    opener = urllib.request.build_opener(_ValidatingRedirect())
    req = urllib.request.Request(safe, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
    })
    try:
        with opener.open(req, timeout=timeout) as resp:
            ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype and not (ctype.startswith("text/html") or ctype.startswith("text/plain")):
                raise JDFetchError("JD_NOT_HTML", f"这个地址返回的是 {ctype}，不是网页正文。")
            payload = resp.read(MAX_BYTES + 1)
            final_url = resp.geturl()
            charset = resp.headers.get_content_charset() or "utf-8"
    except JDFetchError:
        raise
    except urllib.error.HTTPError as exc:
        raise JDFetchError("JD_FETCH_FAIL", f"对方返回 {exc.code}，抓不到正文。") from None
    except (urllib.error.URLError, socket.timeout, TimeoutError):
        raise JDFetchError("JD_FETCH_FAIL", "连接超时或对方拒绝访问。") from None
    except OSError:
        raise JDFetchError("JD_FETCH_FAIL", "网络错误，没抓到。") from None

    if len(payload) > MAX_BYTES:
        raise JDFetchError("JD_TOO_BIG", "页面超过 512KB，多半不是招聘详情页。")
    try:
        raw = payload.decode(charset, "replace")
    except LookupError:
        raw = payload.decode("utf-8", "replace")

    title, text = _strip_html(raw)
    text = text[:MAX_CHARS].strip()
    if len(text) < MIN_CHARS:
        raise JDFetchError(
            "JD_TOO_SHORT",
            f"只抓到 {len(text)} 字，多半是登录页或反爬页面。请把 JD 正文复制粘贴过来。",
        )
    return {
        "ok": True,
        "title": title,
        "text": text,
        "chars": len(text),
        "final_url": final_url,
    }
