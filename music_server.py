#!/usr/bin/env python3
from __future__ import annotations

import argparse
import functools
import ipaddress
import mimetypes
import os
import re
import socket
import subprocess
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import List, Optional, Tuple
from urllib.parse import quote

AUDIO_EXTS = {".flac", ".wav", ".mp3", ".m4a"}
CHUNK_SIZE = 64 * 1024
RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")
CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")  # Tailscale / CGNAT
VPN_IFACE_PREFIXES = ("tailscale", "wg", "tun", "tap", "zt", "utun", "ppp")

mimetypes.add_type("audio/flac", ".flac")
mimetypes.add_type("audio/wav", ".wav")
mimetypes.add_type("audio/mpeg", ".mp3")
mimetypes.add_type("audio/mp4", ".m4a")
mimetypes.add_type("application/vnd.apple.mpegurl", ".m3u8")


def _list_ipv4_interfaces() -> List[Tuple[str, str]]:
    results: List[Tuple[str, str]] = []
    # Linux: ip -4 -o addr show
    try:
        out = subprocess.check_output(
            ["ip", "-4", "-o", "addr", "show"], universal_newlines=True, stderr=subprocess.DEVNULL
        )
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 4 and parts[2] == "inet":
                results.append((parts[1], parts[3].split("/")[0]))
        if results:
            return results
    except (OSError, subprocess.SubprocessError):
        pass

    # macOS / BSD fallback: ifconfig
    try:
        out = subprocess.check_output(["ifconfig"], universal_newlines=True, stderr=subprocess.DEVNULL)
        iface = ""
        for line in out.splitlines():
            if line and not line[0].isspace():
                iface = line.split(":", 1)[0]
            else:
                m = re.search(r"\binet\s+(\d+\.\d+\.\d+\.\d+)\b", line)
                if m and iface:
                    results.append((iface, m.group(1)))
    except (OSError, subprocess.SubprocessError):
        pass
    return results


def detect_vpn_ip() -> Tuple[Optional[str], Optional[str]]:
    ifaces = _list_ipv4_interfaces()
    # 1. Prioritize Tailscale / CGNAT (100.64.0.0/10)
    for iface, ip in ifaces:
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if addr.is_loopback:
            continue
        if iface.lower().startswith("tailscale") or addr in CGNAT_NET:
            return ip, iface

    # 2. Other VPN interfaces (WireGuard / OpenVPN / ZeroTier / etc.)
    for iface, ip in ifaces:
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if addr.is_loopback:
            continue
        if iface.lower().startswith(VPN_IFACE_PREFIXES):
            return ip, iface
    return None, None


def detect_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def build_base_url(scheme: str, host: str, port: int) -> str:
    default_port = (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    return f"{scheme}://{host}" if default_port else f"{scheme}://{host}:{port}"


def generate_playlist(music_dir: Path, base_url: str) -> Tuple[Path, int]:
    tracks: List[Path] = []
    for root, dirs, files in os.walk(music_dir):
        dirs.sort()
        for name in sorted(files):
            p = Path(root) / name
            if p.suffix.lower() in AUDIO_EXTS:
                tracks.append(p)

    playlist_path = music_dir / "playlist.m3u8"
    lines = ["#EXTM3U"]
    for track in tracks:
        rel_posix = track.relative_to(music_dir).as_posix()
        url = f"{base_url}/{quote(rel_posix, safe='/')}"
        lines.append(f"#EXTINF:-1,{track.stem}")
        lines.append(url)

    playlist_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return playlist_path, len(tracks)


class VPNThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class RangeHTTPRequestHandler(SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30

    def setup(self) -> None:
        super().setup()
        try:
            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass

    def _parse_range(self, range_header: str, file_size: int) -> Optional[Tuple[int, int]]:
        m = RANGE_RE.fullmatch(range_header.strip())
        if not m:
            return None
        start_s, end_s = m.groups()
        if not start_s and not end_s:
            return None
        if not start_s:
            suffix = int(end_s)
            if suffix <= 0:
                return None
            start = max(0, file_size - suffix)
            end = file_size - 1
        else:
            start = int(start_s)
            end = int(end_s) if end_s else file_size - 1
            if start >= file_size:
                return None
            end = min(end, file_size - 1)
        return (start, end) if start <= end else None

    def _serve_file(self, send_body: bool) -> None:
        path = self.translate_path(self.path)
        if not os.path.isfile(path):
            if send_body:
                super().do_GET()
            else:
                super().do_HEAD()
            return

        file_size = os.path.getsize(path)
        ctype = self.guess_type(path)
        if path.lower().endswith(".m3u8"):
            ctype = "application/vnd.apple.mpegurl; charset=utf-8"

        range_header = self.headers.get("Range")
        if range_header:
            parsed = self._parse_range(range_header, file_size)
            if parsed is None:
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", f"bytes */{file_size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            start, end = parsed
            length = end - start + 1
            self.send_response(HTTPStatus.PARTIAL_CONTENT)
            self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
        else:
            start, end, length = 0, file_size - 1, file_size
            self.send_response(HTTPStatus.OK)

        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        self.send_header("Last-Modified", self.date_time_string(os.path.getmtime(path)))
        self.end_headers()

        if not send_body or length == 0:
            return

        try:
            with open(path, "rb") as f:
                f.seek(start)
                remaining = length
                while remaining > 0:
                    data = f.read(min(CHUNK_SIZE, remaining))
                    if not data:
                        break
                    self.wfile.write(data)
                    remaining -= len(data)
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            pass

    def do_GET(self) -> None:
        self._serve_file(send_body=True)

    def do_HEAD(self) -> None:
        self._serve_file(send_body=False)


def main() -> None:
    parser = argparse.ArgumentParser(description="Minimal VPN HTTP music server with Range & M3U8 support")
    parser.add_argument("-d", "--dir", default=os.environ.get("MUSIC_DIR", "."), help="Music directory")
    parser.add_argument("-b", "--bind", default=os.environ.get("BIND_HOST", "0.0.0.0"), help="Bind address")
    parser.add_argument("-p", "--port", type=int, default=int(os.environ.get("PORT", "8080")), help="Port")
    parser.add_argument(
        "--ip",
        default=os.environ.get("VPN_IP") or os.environ.get("SERVER_IP", ""),
        help="VPN IP or hostname (e.g. 100.x.y.z / 10.8.0.1 / nas.ts.net)",
    )
    parser.add_argument("--scheme", choices=("http", "https"), default=os.environ.get("SCHEME", "http"))
    parser.add_argument(
        "--vpn-only",
        action="store_true",
        default=os.environ.get("VPN_ONLY", "").lower() in {"1", "true", "yes"},
        help="Bind exclusively to the VPN IP (block non-VPN access)",
    )
    args = parser.parse_args()

    music_dir = Path(args.dir).expanduser().resolve()
    if not music_dir.is_dir():
        raise SystemExit(f"Directory not found: {music_dir}")

    manual_ip = args.ip.strip()
    if manual_ip:
        server_host, ip_source = manual_ip, "manual"
    else:
        vpn_ip, vpn_iface = detect_vpn_ip()
        if vpn_ip:
            server_host, ip_source = vpn_ip, f"VPN ({vpn_iface})"
        else:
            server_host, ip_source = detect_lan_ip(), "LAN fallback (router VPN)"

    bind_host = args.bind
    if args.vpn_only:
        try:
            ipaddress.ip_address(server_host)
        except ValueError:
            raise SystemExit(f"--vpn-only requires an IP address, got hostname: {server_host}")
        bind_host = server_host

    base_url = build_base_url(args.scheme, server_host, args.port)
    playlist_path, count = generate_playlist(music_dir, base_url)

    handler = functools.partial(RangeHTTPRequestHandler, directory=str(music_dir))
    server = VPNThreadingHTTPServer((bind_host, args.port), handler)
    print(f"Dir      : {music_dir}", flush=True)
    print(f"Bind     : {bind_host}:{args.port}", flush=True)
    print(f"Address  : {server_host} [{ip_source}]", flush=True)
    print(f"Tracks   : {count} -> {playlist_path.name}", flush=True)
    print(f"Playlist : {base_url}/playlist.m3u8", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
