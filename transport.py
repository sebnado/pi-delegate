"""Use an ordered list of pinned HTTPS routes. Never retry a dispatched POST."""

import hashlib
import hmac
import http.client
import http.server
import json
import secrets
import ssl
import threading
import urllib.parse
from contextlib import contextmanager


def connect(cfg):
    for endpoint in cfg["endpoints"]:
        u = urllib.parse.urlsplit(endpoint)
        if (
            u.scheme != "https"
            or not u.hostname
            or u.username
            or u.path not in ("", "/")
            or u.query
            or u.fragment
        ):
            raise ValueError("Use https://host:port")
        # The configured certificate SHA-256 is the trust anchor across multiple IP addresses.
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        c = http.client.HTTPSConnection(
            u.hostname, u.port or 443, timeout=3, context=ctx
        )
        try:
            c.connect()
            fingerprint = hashlib.sha256(
                c.sock.getpeercert(binary_form=True)
            ).hexdigest()
            if hmac.compare_digest(fingerprint, cfg["pin"]):
                c.sock.settimeout(3600)
                return c, endpoint
        except OSError:
            pass
        c.close()
    raise ConnectionError(
        "No reachable endpoint matched the configured certificate fingerprint"
    )


def probe(cfg):
    c, endpoint = connect(cfg)
    try:
        c.sock.settimeout(8)
        c.request("GET", "/health", headers={"Authorization": "Bearer " + cfg["token"]})
        r = c.getresponse()
        if r.status != 200:
            raise RuntimeError("Gateway authentication failed (HTTP %d)" % r.status)
        result = json.load(r)
        if result.get("service") != "pi-delegate":
            raise ValueError("Unexpected server")
        return dict(endpoint=endpoint, **result)
    finally:
        c.close()


class Forward(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != "/v1/chat/completions" or not hmac.compare_digest(
            self.headers.get("Authorization", "").encode(), self.server.auth
        ):
            return self.send_error(403)
        n = int(self.headers.get("Content-Length", 0))
        if not 0 < n <= 32 * 1024**2:
            return self.send_error(413)
        data = self.rfile.read(n)
        cfg = self.server.cfg
        sent = False
        c = None
        try:
            c, endpoint = connect(cfg)
            self.server.route(endpoint)
            c.request(
                "POST",
                self.path,
                data,
                {
                    "Content-Type": "application/json",
                    "Authorization": "Bearer " + cfg["token"],
                },
            )
            r = c.getresponse()
            self.send_response(r.status)
            self.send_header(
                "Content-Type", r.getheader("Content-Type", "application/json")
            )
            self.end_headers()
            sent = True
            while chunk := r.read1(65536):
                self.wfile.write(chunk)
        except (OSError, http.client.HTTPException):
            if not sent:
                self.send_error(502, "Gateway unreachable or fingerprint mismatch")
        finally:
            if c:
                c.close()


@contextmanager
def proxy(cfg, route):
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Forward) as srv:
        key = secrets.token_urlsafe(32)
        srv.cfg = cfg
        srv.route = route
        srv.auth = ("Bearer " + key).encode()
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            yield f"http://127.0.0.1:{srv.server_port}/v1", key
        finally:
            srv.shutdown()
