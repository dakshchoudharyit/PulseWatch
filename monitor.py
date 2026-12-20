"""Bounded, allowlisted HTTP health checks; redirects are not followed."""
import http.client
import ipaddress
import os
import socket
import ssl
import time
from urllib.parse import urlsplit

DEFAULT_HOSTS = "example.com,httpbin.org,jsonplaceholder.typicode.com"

def validate_url(url):
    if len(url) > 2048 or any(ord(c) < 33 or ord(c) == 127 for c in url):
        raise ValueError("Enter a valid URL without whitespace.")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None or parts.password is not None or parts.fragment:
        raise ValueError("Use a public HTTP(S) URL without credentials or a fragment.")
    port = 443 if parts.scheme == "https" else 80
    if parts.port not in (None, port):
        raise ValueError("Only standard HTTP(S) ports are supported.")
    allowed = {s.strip().lower() for s in os.getenv("ALLOWED_HOSTS", DEFAULT_HOSTS).split(",")}
    if parts.hostname not in allowed:
        raise ValueError("This host is not in the server's ALLOWED_HOSTS list.")
    return parts

class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, ip, timeout):
        super().__init__(host, timeout=timeout, context=ssl.create_default_context())
        self.ip = ip

    def connect(self):
        sock = socket.create_connection((self.ip, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except Exception:
            sock.close()
            raise

def probe(url):
    start = time.monotonic()
    code, error, connection = None, None, None
    try:
        parts = validate_url(url)
        host = parts.hostname
        port = 443 if parts.scheme == "https" else 80
        ips = {item[4][0] for item in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
        if not ips or any(not ipaddress.ip_address(ip).is_global for ip in ips):
            raise ValueError("Host resolves to a non-public address.")
        ip = sorted(ips, key=lambda x: (":" in x, x))[0]
        if parts.scheme == "https":
            connection = PinnedHTTPS(host, ip, 8)
        else:
            connection = http.client.HTTPConnection(ip, port, timeout=8)
        path = (parts.path or "/") + ("?" + parts.query if parts.query else "")
        connection.request("GET", path, headers={"Host": host, "User-Agent": "PulseWatch/1.0", "Connection": "close"})
        response = connection.getresponse()
        code = response.status
        response.close()
        if not 200 <= code < 300:
            error = f"HTTP {code}"
    except (OSError, ValueError, http.client.HTTPException) as exc:
        error = type(exc).__name__ + ": " + str(exc)[:150]
    finally:
        if connection:
            connection.close()
    return {"ok": error is None, "status_code": code, "latency_ms": round((time.monotonic()-start)*1000), "error": error}
