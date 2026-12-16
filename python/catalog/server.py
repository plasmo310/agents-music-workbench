"""Loopback-only audition server and optional foreground Tailscale tunnel."""
from __future__ import annotations

import json
import mimetypes
import re
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit, quote

import settings
from catalog import build
from catalog.favorites import FavoriteStore, cue_index

MEDIA = {".wav", ".mp3", ".ogg", ".m4a", ".aac", ".flac", ".opus", ".mid", ".midi", ".png", ".jpg", ".jpeg", ".webp", ".gif"}
MAX_BODY = 32768


def strip_local_paths(value):
    """Drop absolute paths before sending data to another device."""
    if isinstance(value, dict):
        return {k: strip_local_paths(v) for k, v in value.items() if k not in {"abs", "folder_abs"}}
    if isinstance(value, list):
        return [strip_local_paths(v) for v in value]
    return value


def served_data():
    """Build fresh catalog data with media URLs served by this server."""
    content = build.data()
    for b in content["batches"]:
        for c in b["cues"]:
            for key in ("src", "midi_src"):
                if c.get(key):
                    c[key] = "/media/library/" + quote(c[key])
    for job in content["projects"]:
        for c in job["cues"]:
            for f in (c["midi"], *(v.get("wav") for v in c["versions"].values())):
                if f:
                    f["src"] = "/media/projects/" + quote(f["src"].removeprefix("../projects/"))
    return content


def make_server(port=6020, store=None, data_provider=served_data, remote_host=None):
    store = store or FavoriteStore()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def allowed(self, write=False):
            host = self.headers.get("Host", "").lower()
            if len(self.headers.get_all("Host", [])) != 1 or host not in self.server.allowed_hosts:
                self.error(403, "Host が許可されていません")
                return False
            if write:
                origin = self.headers.get("Origin", "")
                expected = ("https://" if remote_host and host == f"{remote_host}:8445" else "http://") + host
                if len(self.headers.get_all("Origin", [])) != 1 or origin != expected:
                    self.error(403, "Origin が一致しません")
                    return False
            return True

        def send_bytes(self, status, body=b"", mime="application/json; charset=utf-8", headers=None):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            if mime.startswith("text/html"):
                self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; media-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def json(self, value, status=200):
            self.send_bytes(status, json.dumps(value, ensure_ascii=False).encode())

        def error(self, status, message):
            self.close_connection = True
            self.drain()
            self.json({"error": message}, status)

        def drain(self):
            # 本文を読み残したまま閉じると、応答が届く前に接続が切れることがある（Windows）。
            length = self.headers.get("Content-Length", "")
            if self.command != "POST" or self.body_read or not length.isdecimal():
                return
            self.body_read = True
            try:
                self.connection.settimeout(1)
                self.rfile.read(min(int(length), MAX_BODY * 2))
            except OSError:
                pass

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            if not self.allowed():
                return
            path = unquote(urlsplit(self.path).path)
            try:
                if path == "/":
                    content = data_provider()
                    if self.headers["Host"].lower() == f"{remote_host}:8445":
                        content = strip_local_paths(content)
                    content = {**content, "server": True, "favorites": store.read(cue_index(content))}
                    self.send_bytes(200, build.render_html(content).encode(), "text/html; charset=utf-8")
                elif path == "/api/favorites":
                    self.json({"favorites": store.read(cue_index(data_provider()))})
                elif path == "/favicon.ico":
                    self.send_bytes(204, b"", "image/x-icon")
                elif path.startswith("/media/"):
                    parts = path.split("/")[2:]
                    if len(parts) < 2 or any(p in {"", ".", ".."} or "\\" in p or ":" in p or "\x00" in p for p in parts):
                        raise FileNotFoundError
                    roots = {"library": settings.LIBRARY, "projects": settings.PROJECTS}
                    if parts[0] not in roots:
                        raise FileNotFoundError
                    root = roots[parts[0]].resolve()
                    target = root.joinpath(*parts[1:]).resolve()
                    if not target.is_relative_to(root) or target.suffix.lower() not in MEDIA:
                        raise FileNotFoundError
                    self.media(target)
                else:
                    raise FileNotFoundError
            except (FileNotFoundError, IsADirectoryError, PermissionError):
                self.error(404, "ファイルがありません")
            except ValueError as e:
                self.error(400, str(e))

        def media(self, path):
            # Open before stat so a replacement cannot change the reported length.
            with path.open("rb") as f:
                import os
                size = os.fstat(f.fileno()).st_size
                start, end, status = 0, size - 1, 200
                value = self.headers.get("Range")
                if value:
                    match = re.fullmatch(r"bytes=(\d*)-(\d*)", value)
                    valid = bool(match and any(match.groups()))
                    if valid:
                        a, b = match.groups()
                        if a:
                            start, end = int(a), min(int(b), size - 1) if b else size - 1
                        else:
                            start, end = max(0, size - int(b)), size - 1
                            valid = int(b) > 0
                        valid = valid and 0 <= start <= end < size
                    if not valid:
                        self.send_bytes(416, b"", headers={"Content-Range": f"bytes */{size}", "Accept-Ranges": "bytes"})
                        return
                    status = 206
                count = max(0, end - start + 1)
                self.send_response(status)
                self.send_header("Content-Type", mimetypes.guess_type(str(path))[0] or "application/octet-stream")
                self.send_header("Content-Length", str(count))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("X-Content-Type-Options", "nosniff")
                if status == 206:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.end_headers()
                if self.command == "HEAD":
                    return
                f.seek(start)
                while count:
                    chunk = f.read(min(count, 65536))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    count -= len(chunk)

        def do_POST(self):
            self.body_read = False
            if not self.allowed(write=True):
                return
            try:
                if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1:
                    raise ValueError("Content-Length が必要です")
                length = int(self.headers.get("Content-Length", "-1"))
                if not 0 < length <= MAX_BODY:
                    self.error(413, "本文が大きすぎます")
                    return
                if self.headers.get_content_type() != "application/json":
                    self.error(415, "JSON が必要です")
                    return
                self.connection.settimeout(10)
                self.body_read = True
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise ValueError("本文が不完全です")
                body = json.loads(raw)
                content = data_provider()
                if self.path == "/api/favorite":
                    self.json({"favorites": store.set(body, cue_index(content))})
                elif self.path == "/api/project-list":
                    self.json(store.export(content, body))
                else:
                    self.error(404, "API がありません")
            except (ValueError, TypeError, UnicodeError) as e:
                self.error(400, str(e))
            except TimeoutError:
                self.error(408, "本文の受信がタイムアウトしました")

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    actual = server.server_port
    server.allowed_hosts = {f"127.0.0.1:{actual}", f"localhost:{actual}"}
    if remote_host:
        server.allowed_hosts.add(f"{remote_host}:8445")
    return server


def tailscale():
    exe = shutil.which("tailscale")
    if not exe:
        candidate = Path(r"C:\Program Files\Tailscale\tailscale.exe")
        exe = str(candidate) if candidate.is_file() else None
    if not exe:
        raise RuntimeError("Tailscale が見つかりません")
    def query(*args):
        return json.loads(subprocess.check_output([exe, *args], encoding="utf-8", timeout=15))
    status = query("status", "--json")
    host = status.get("Self", {}).get("DNSName", "").rstrip(".").lower()
    if status.get("BackendState") != "Running" or not host or not re.fullmatch(r"[a-z0-9.-]+", host):
        raise RuntimeError("Tailscale の接続と MagicDNS 名を確認してください")
    config = query("serve", "status", "--json")
    def occupied(value):
        if isinstance(value, dict):
            return any(str(k) == "8445" or str(k).endswith(":8445") or occupied(v) for k, v in value.items())
        if isinstance(value, list):
            return any(occupied(v) for v in value)
        return False
    if occupied(config):
        raise RuntimeError("Tailscale の 8445 は既に設定されています。既存設定は変更しません")
    return exe, host


def serve(port=6020, remote=False):
    exe, host = tailscale() if remote else (None, None)
    server = make_server(port, remote_host=host)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    child = None
    owned = False
    try:
        thread.start()
        print(f"試聴カタログ: http://127.0.0.1:{server.server_port}/", flush=True)
        if remote:
            child = subprocess.Popen([exe, "serve", "--https=8445", f"http://127.0.0.1:{server.server_port}"])
            owned = True
            print(f"リモート試聴: https://{host}:8445/", flush=True)
        while thread.is_alive():
            thread.join(0.5)
            if child and child.poll() is not None:
                raise RuntimeError("Tailscale Serve が終了しました")
    except KeyboardInterrupt:
        pass
    finally:
        try:
            if child and child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
            if owned:
                subprocess.run([exe, "serve", "--https=8445", "off"], timeout=15, check=False)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
