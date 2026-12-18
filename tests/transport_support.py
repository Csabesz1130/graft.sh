"""Loopback-only HTTPS fixture with an ephemeral private issuer, provider and policy keys."""

from __future__ import annotations

import ipaddress
import json
import os
import ssl
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest.mock import patch

from graft import bridge, signing
from graft.guard import canonical
from graft.transport import LocalServer
from tests.firewall_support import Fixture


@contextmanager
def serve(server):
    with server:
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        worker.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            worker.join(timeout=5)
            if worker.is_alive():
                raise RuntimeError("local server failed to stop")


def certificate(root):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "synthetic-loopback")])
    current = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(current - timedelta(minutes=5))
        .not_valid_after(current + timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = root / "test-ca.crt", root / "test-https.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(cert_path, key_path)
    return server, cert_path


@contextmanager
def provider(root, *, delay=0, status=200):
    called = []

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            tx = data["transaction"]
            if self.path != "/apply" or self.headers.get("Idempotency-Key") != tx:
                self.send_error(403)
                return
            called.append(tx)
            if delay:
                time.sleep(delay)
            body = canonical({"transaction": tx, "amount": data["arguments"]["amount"],
                              "outcome": "confirmed", "reference": "record-" + tx})
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    tls, public = certificate(root)
    server = LocalServer(Provider)
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    with serve(server) as port:
        yield {"endpoint": f"https://127.0.0.1:{port}/apply", "ca_file": str(public), "timeout": 1}, called


@contextmanager
def service(root, route, mode):
    """The service JSON contains references only. Secret values never travel in a CLI argument."""
    root = Path(root)
    root.mkdir(exist_ok=True)
    fixture = Fixture(root / "transactions.sqlite", clock=lambda: int(time.time()))
    fixture.provision()
    private = signing._crypto()[0].Ed25519PrivateKey.generate()
    publisher = root / "publisher.pub"
    publisher.write_text(signing.public_line(private.public_key().public_bytes_raw()))
    config = {
        "format": "graft-service/1", "database": str(fixture.ledger.db.target), "audience": "desk",
        "policy": fixture.spec, "grants": [g.signed(private) for g in fixture.grants],
        "credentials": {}, "provider": route,
    }
    environment = {}
    for kid, (p, secret) in fixture.credentials.items():
        name = "GRAFT_TEST_" + kid.upper()
        environment[name] = secret.hex()
        row = {**asdict(p), "scopes": sorted(p.scopes), "accounts": sorted(p.accounts)}
        config["credentials"][kid] = {"principal": row, "secret_env": name}
    path = root / "service.json"
    path.write_bytes(canonical(config))
    options = {"publisher": publisher}
    cli = ["--enterprise", str(path), "--mode", mode, "--publisher-key", str(publisher)]
    if mode == "enforce+receipt":
        for param in ("key", "execution_key"):
            secret_file = root / (param + ".pem")
            signing.keygen(secret_file)
            secret_file.chmod(0o600)
            cli.extend(["--" + param.replace("_", "-"), str(secret_file)])
            options[param] = secret_file
    with patch.dict(os.environ, environment), bridge.configured(path, mode, **options) as gateway:
        fixture.gateway = gateway
        if mode == "approval-required":
            fixture.approve()
        yield fixture, cli
