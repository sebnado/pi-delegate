"""Authenticated inference-only gateway for the Linux Strata host."""

import argparse
import errno
import time
import hashlib
import hmac
import http.client
import http.server
import json
import secrets
import ssl
import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path

import server

CONFIG = Path.home() / ".config/pi-delegate"
CERT = CONFIG / "gateway.pem"
KEY = CONFIG / "gateway.key"
TOKEN = CONFIG / "token"
MODELS = ("iq4", "q5", "flash")
mutex = threading.Lock()
active = []


def initialize():
    CONFIG.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not CERT.exists() and not KEY.exists():
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "ec",
                "-pkeyopt",
                "ec_paramgen_curve:prime256v1",
                "-nodes",
                "-days",
                "730",
                "-subj",
                "/CN=pi-delegate",
                "-keyout",
                KEY,
                "-out",
                CERT,
            ],
            check=True,
        )
    if not TOKEN.exists():
        TOKEN.write_text(secrets.token_urlsafe(32))
    print(
        "Certificate SHA256",
        hashlib.sha256(ssl.PEM_cert_to_DER_cert(CERT.read_text())).hexdigest(),
        flush=True,
    )


@contextmanager
def acquire(model):
    with mutex:
        if active and active[0] != model:
            raise ValueError("GPU busy with another model")
        target = server.ensure_profile(model)
        active.append(model)
    try:
        yield target
    finally:
        with mutex:
            active.remove(model)


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def setup(self):
        self.request.settimeout(15)
        self.request = self.server.tls.wrap_socket(self.request, server_side=True)
        super().setup()

    def authorized(self):
        actual = self.headers.get("Authorization", "").encode()
        if not hmac.compare_digest(actual, self.server.auth):
            self.send_error(401)
            return False
        return True

    def do_GET(self):
        if not self.authorized():
            return
        if self.path != "/health":
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(
            json.dumps(
                dict(service="pi-delegate", models=MODELS, active=active[:])
            ).encode()
        )

    def do_POST(self):
        if not self.authorized():
            return
        if self.path != "/v1/chat/completions":
            return self.send_error(404)
        try:
            n = int(self.headers.get("Content-Length", 0))
            if not 0 < n <= 32 * 1024**2:
                return self.send_error(413)
            request = json.loads(self.rfile.read(n))
            model = request.get("model")
            if model not in MODELS:
                raise ValueError()
        except (ValueError, AttributeError):
            return self.send_error(400)
        sent = False
        try:
            with acquire(model) as (mid, port, key):
                request["model"] = mid
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3600)
                try:
                    conn.request(
                        "POST",
                        self.path,
                        json.dumps(request).encode(),
                        {
                            "Authorization": "Bearer " + key,
                            "Content-Type": "application/json",
                        },
                    )
                    r = conn.getresponse()
                    self.send_response(r.status)
                    self.send_header(
                        "Content-Type", r.getheader("Content-Type", "application/json")
                    )
                    self.end_headers()
                    sent = True
                    self.connection.settimeout(120)
                    while chunk := r.read1(65536):
                        self.wfile.write(chunk)
                finally:
                    conn.close()
        except ValueError:
            if not sent:
                self.send_error(409, "Profile busy or unavailable")
        except (OSError, subprocess.SubprocessError, http.client.HTTPException):
            if not sent:
                self.send_error(502, "Strata unavailable")


class Listener(http.server.ThreadingHTTPServer):
    def handle_error(self, request, address):
        pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bind", action="append", required=True)
    parser.add_argument(
        "--pair",
        action="store_true",
        help="Print private setup code for the specified routes",
    )
    parser.add_argument("--port", type=int, default=8090)
    args = parser.parse_args()
    if args.pair:
        import base64

        pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(CERT.read_text())).hexdigest()
        data = dict(
            pin=pin,
            token=TOKEN.read_text().strip(),
            endpoints=[f"https://{a}:{args.port}" for a in args.bind],
        )
        print(base64.urlsafe_b64encode(json.dumps(data).encode()).decode())
        return
    initialize()
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(CERT, KEY)
    auth = ("Bearer " + TOKEN.read_text().strip()).encode()
    pending = set(args.bind)
    while pending:
        for addr in list(pending):
            try:
                srv = Listener((addr, args.port), Handler)
            except OSError as exc:
                if exc.errno == errno.EADDRNOTAVAIL:
                    continue
                raise
            srv.tls = tls
            srv.auth = auth
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            pending.remove(addr)
            print("Listening", addr, args.port, flush=True)
        if pending:
            time.sleep(15)
    threading.Event().wait()


if __name__ == "__main__":
    main()
