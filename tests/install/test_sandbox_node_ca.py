"""Regression test for the sandbox's Node/npm CA trust (installer SSLEOF bug).

``scripts/sandbox/proxy.py`` MITMs every HTTPS connection made inside the dev
sandbox, terminating TLS with a certificate it mints from the sandbox's own
throwaway CA (``certs/ca.pem`` — see ``proxy.cert_for``). curl/Python/git are
told to trust that CA via ``CURL_CA_BUNDLE`` / ``SSL_CERT_FILE`` /
``GIT_SSL_CAINFO``. Node instead got ``NODE_EXTRA_CA_CERTS`` pointed at
``certs/real-ca.pem`` — the copied *host* trust store, which never signed
anything the proxy presents — so every ``npm install`` inside the sandbox
failed the TLS handshake against the proxy (surfacing upstream as
``SSLEOF``/``Recv failure``), while curl and Python succeeded.

This test does not run bubblewrap. It exercises the two pieces of source that
actually decide the outcome:

* ``scripts/sandbox/proxy.py``'s real ``cert_for()`` mints the leaf the
  sandbox proxy would present, from a locally-built sandbox CA (same
  ``openssl req -x509 ... -extensions sandbox_ca_ext`` invocation
  ``dev-sandbox.sh`` uses).
* ``scripts/sandbox/stage2-run.sh``'s actual ``--setenv NODE_EXTRA_CA_CERTS``
  line is parsed (not re-typed) to learn which cert file production points
  Node at, so the test fails if that line regresses to the wrong file again.

A real Node process then TLS-handshakes against a local TCP listener serving
that minted leaf, with ``NODE_EXTRA_CA_CERTS`` set exactly as stage2-run.sh
configures it (as an ADDITION via env, never disabling ``rejectUnauthorized``
or replacing Node's default roots). ``npm ping`` against a synthetic local
registry fixture behind the same listener exercises the real npm CA-loading
path when npm is available.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SANDBOX_DIR = REPO_ROOT / "scripts" / "sandbox"
STAGE2_SCRIPT = SANDBOX_DIR / "stage2-run.sh"
PROXY_SCRIPT = SANDBOX_DIR / "proxy.py"
OPENSSL_CNF = SANDBOX_DIR / "openssl.cnf"

OPENSSL = shutil.which("openssl")
NODE = shutil.which("node")
NPM = shutil.which("npm")

TIMEOUT_SECONDS = 15

# The tool binaries live wherever nvm/nix/homebrew put them, not necessarily
# under /usr/bin or /bin. npm's shebang is `#!/usr/bin/env node`, so PATH
# must include node's directory even when npm is invoked by absolute path.
_TOOL_DIRS = {str(Path(p).parent) for p in (OPENSSL, NODE, NPM) if p}
_BASE_PATH = os.pathsep.join([*_TOOL_DIRS, "/usr/local/bin", "/usr/bin", "/bin"])

# Node/OpenSSL error codes that unambiguously mean "the certificate chain
# didn't validate", as opposed to a network hiccup or a protocol mismatch
# with the fixture registry. Negative tests must see one of these, never a
# bare nonzero exit code or the word "error".
_CERT_ERROR_MARKERS = (
    "unable_to_verify_leaf_signature",
    "unable to verify the first certificate",
    "unable_to_get_issuer_cert_locally",
    "self_signed_cert_in_chain",
    "depth_zero_self_signed_cert",
    "self signed certificate",
    "cert_has_expired",
    "unable_to_verify_leaf",
)

pytestmark = pytest.mark.skipif(
    OPENSSL is None or NODE is None, reason="requires openssl and node on PATH"
)


def _assert_cert_rejected(result: subprocess.CompletedProcess) -> None:
    combined = (result.stdout + result.stderr).decode("utf-8", "replace").lower()
    assert result.returncode != 0, combined
    assert any(marker in combined for marker in _CERT_ERROR_MARKERS), combined


def _run_openssl(args: list[str], env: dict[str, str]) -> None:
    done = subprocess.run(
        [OPENSSL, *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        timeout=TIMEOUT_SECONDS,
    )
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")


def _make_ca(tmp_path: Path, name: str, subject: str, env: dict[str, str]) -> tuple[Path, Path]:
    """Build a self-signed CA the same way dev-sandbox.sh builds ca.pem."""
    key = tmp_path / f"{name}.key"
    cert = tmp_path / f"{name}.pem"
    _run_openssl(
        [
            "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
            "-subj", subject,
            "-extensions", "sandbox_ca_ext",
            "-keyout", str(key), "-out", str(cert),
        ],
        env,
    )
    return cert, key


def _load_proxy_module(monkeypatch, root: Path, certs_dir: Path, real_ca: Path):
    """Import the real proxy.py, satisfying its ``sys.argv``-parsed globals.

    ``proxy.py`` is a script, not a library: it reads
    ``ROOT, CERTS, REAL_CA = sys.argv[1:]`` at module scope. ``sys.argv`` is
    patched only for the duration of the import so the module executes with
    the fixture's paths, then restored.
    """
    with monkeypatch.context() as m:
        m.setattr(sys, "argv", [str(PROXY_SCRIPT), str(root), str(certs_dir), str(real_ca)])
        spec = importlib.util.spec_from_file_location("_sandbox_proxy_under_test", PROXY_SCRIPT)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
    return module


def _extract_node_extra_ca_basename() -> str:
    """Pull the file NODE_EXTRA_CA_CERTS points at, straight from stage2-run.sh.

    Regression guard: if stage2-run.sh is ever edited back to point Node at
    real-ca.pem (or anything other than the file the proxy actually signs
    with), this test starts exercising that regressed config instead of a
    hardcoded "good" one.
    """
    text = STAGE2_SCRIPT.read_text()
    match = re.search(r"--setenv NODE_EXTRA_CA_CERTS (\S+)\s*\\", text)
    assert match, "stage2-run.sh no longer sets NODE_EXTRA_CA_CERTS"
    path = match.group(1)
    assert path.startswith("/work/certs/"), f"unexpected NODE_EXTRA_CA_CERTS path: {path}"
    return path.rsplit("/", 1)[-1]


class _PingHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):  # silence
        pass

    def do_GET(self):
        self.server.hits.append(self.path)
        body = json.dumps({"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _TlsFixtureServer:
    """A bounded-lifetime HTTPS listener presenting a given cert/key pair."""

    def __init__(self, cert: Path, key: Path):
        self._httpd = HTTPServer(("127.0.0.1", 0), _PingHandler)
        self._httpd.hits = []
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(cert), str(key))
        self._httpd.socket = context.wrap_socket(self._httpd.socket, server_side=True)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    @property
    def hits(self) -> list[str]:
        return self._httpd.hits

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_exc):
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=TIMEOUT_SECONDS)


# `node -e SCRIPT arg0 arg1 ...` has no script-file slot to occupy argv[0]'s
# usual place, so process.argv is [node, arg0, arg1, ...]: host lands at
# argv[1], port at argv[2], not argv[2]/argv[3].
_NODE_PROBE = """
const https = require('https');
const host = process.argv[1];
const port = Number(process.argv[2]);
const req = https.request(
  { host: '127.0.0.1', port, servername: host, path: '/', method: 'GET', timeout: 5000 },
  (res) => {
    res.on('data', () => {});
    res.on('end', () => process.exit(0));
  },
);
req.on('timeout', () => { req.destroy(new Error('timeout')); });
req.on('error', (err) => { console.error(err.code || String(err)); process.exit(1); });
req.end();
"""


def _node_probe(host: str, port: int, node_extra_ca_certs: Path | None) -> subprocess.CompletedProcess:
    env = {"PATH": _BASE_PATH}
    if node_extra_ca_certs is not None:
        env["NODE_EXTRA_CA_CERTS"] = str(node_extra_ca_certs)
    return subprocess.run(
        [NODE, "-e", _NODE_PROBE, host, str(port)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        timeout=TIMEOUT_SECONDS,
    )


@pytest.fixture()
def sandbox_and_real_ca(tmp_path, monkeypatch):
    """Mint a sandbox proxy CA + leaf and an unrelated 'real' CA.

    Mirrors production exactly for the sandbox CA: same openssl invocation as
    dev-sandbox.sh, same openssl.cnf, and the leaf is minted by importing and
    calling the actual scripts/sandbox/proxy.py cert_for() rather than
    reimplementing its logic.
    """
    openssl_env = {"PATH": _BASE_PATH, "OPENSSL_CONF": str(OPENSSL_CNF)}
    fixture_root = tmp_path / "root"
    fixture_root.mkdir()
    certs_dir = tmp_path / "certs"
    certs_dir.mkdir()

    ca_cert, ca_key = _make_ca(certs_dir, "ca", "/CN=Hermes dev sandbox CA", openssl_env)
    real_ca_cert, _real_ca_key = _make_ca(
        tmp_path, "real-ca", "/CN=Unrelated host trust root", openssl_env
    )
    other_ca_cert, _other_ca_key = _make_ca(
        tmp_path, "other-ca", "/CN=Some unrelated third-party CA", openssl_env
    )

    host = "registry.example.test"
    proxy = _load_proxy_module(monkeypatch, fixture_root, certs_dir, real_ca_cert)
    monkeypatch.setenv("OPENSSL_CONF", str(OPENSSL_CNF))
    leaf_cert, leaf_key = proxy.cert_for(host)

    return {
        "host": host,
        "leaf_cert": leaf_cert,
        "leaf_key": leaf_key,
        "sandbox_ca": ca_cert,
        "sandbox_ca_key": ca_key,
        "real_ca": real_ca_cert,
        "other_ca": other_ca_cert,
        "openssl_env": openssl_env,
    }


def _mint_ip_leaf(ca_cert: Path, ca_key: Path, ip: str, out_dir: Path, env: dict[str, str]) -> tuple[Path, Path]:
    """Mint a leaf for an IP literal, signed by the given CA.

    proxy.py's real cert_for() only ever signs DNS hostnames (the CONNECT
    target is always a hostname in practice), so IP-SAN certs are minted
    separately here purely so the npm test can dial 127.0.0.1 directly
    without touching /etc/hosts. Signed by the SAME sandbox CA key, so this
    still exercises real npm/Node trust of that CA.
    """
    key = out_dir / "npm-leaf.key"
    csr = out_dir / "npm-leaf.csr"
    cert = out_dir / "npm-leaf.pem"
    _run_openssl(
        [
            "req", "-newkey", "rsa:2048", "-nodes",
            "-subj", f"/CN={ip}",
            "-addext", f"subjectAltName=IP:{ip}",
            "-keyout", str(key), "-out", str(csr),
        ],
        env,
    )
    _run_openssl(
        [
            "x509", "-req", "-days", "2", "-in", str(csr),
            "-CA", str(ca_cert), "-CAkey", str(ca_key), "-CAcreateserial",
            "-copy_extensions", "copy", "-out", str(cert),
        ],
        env,
    )
    return cert, key


def test_node_trusts_the_stage2_configured_ca(sandbox_and_real_ca):
    """Node must trust whatever cert stage2-run.sh actually points it at.

    This is the config production ships. If it regresses to real-ca.pem (or
    anything other than the proxy's own signing CA) this assertion fails.
    """
    basename = _extract_node_extra_ca_basename()
    configured_ca = sandbox_and_real_ca["sandbox_ca"].parent / basename
    assert configured_ca == sandbox_and_real_ca["sandbox_ca"], (
        f"stage2-run.sh points NODE_EXTRA_CA_CERTS at {basename!r}, which is "
        "not the CA scripts/sandbox/proxy.py signs its MITM leaf certs with "
        "(certs/ca.pem) -- Node's npm install would fail the TLS handshake "
        "against the sandbox proxy exactly as in the reported failures."
    )

    with _TlsFixtureServer(
        sandbox_and_real_ca["leaf_cert"], sandbox_and_real_ca["leaf_key"]
    ) as server:
        result = _node_probe(
            sandbox_and_real_ca["host"], server.port, configured_ca
        )
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")


def test_node_rejects_the_old_real_ca_only_config(sandbox_and_real_ca):
    """Reproduces the actual bug: trusting only real-ca.pem must fail.

    This is the exact previous (broken) stage2-run.sh configuration.
    """
    with _TlsFixtureServer(
        sandbox_and_real_ca["leaf_cert"], sandbox_and_real_ca["leaf_key"]
    ) as server:
        result = _node_probe(
            sandbox_and_real_ca["host"], server.port, sandbox_and_real_ca["real_ca"]
        )
    _assert_cert_rejected(result)


def test_node_rejects_an_unrelated_ca(sandbox_and_real_ca):
    """Guards against a trivially-"fixed" version that trusts any CA at all."""
    with _TlsFixtureServer(
        sandbox_and_real_ca["leaf_cert"], sandbox_and_real_ca["leaf_key"]
    ) as server:
        result = _node_probe(
            sandbox_and_real_ca["host"], server.port, sandbox_and_real_ca["other_ca"]
        )
    _assert_cert_rejected(result)


def test_node_extra_ca_certs_adds_rather_than_replaces_default_roots():
    """stage2-run.sh must never disable Node's default trust store.

    NODE_EXTRA_CA_CERTS is additive by Node's own design; the only way to lose
    the public roots is to also pass --use-openssl-ca via NODE_OPTIONS (or
    similar), which stage2-run.sh must not do.
    """
    text = STAGE2_SCRIPT.read_text()
    assert "NODE_OPTIONS" not in text
    assert "--use-openssl-ca" not in text
    assert "--use-bundled-ca" not in text


def _npm_env(home: Path, cwd: Path, node_extra_ca_certs: Path) -> dict[str, str]:
    return {
        "PATH": _BASE_PATH,
        "HOME": str(home),
        "USERPROFILE": str(home),
        "NODE_EXTRA_CA_CERTS": str(node_extra_ca_certs),
        "npm_config_strict_ssl": "true",
        "npm_config_userconfig": str(home / ".npmrc"),
        "npm_config_globalconfig": str(home / ".npmrc-global"),
    }


def _npm_ping(registry: str, cache: Path, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            NPM, "ping",
            "--registry", registry,
            "--cache", str(cache),
            "--fetch-retries", "0",
            "--fetch-timeout", "5000",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        cwd=str(cwd),
        timeout=TIMEOUT_SECONDS,
    )


@pytest.mark.skipif(NPM is None, reason="requires npm on PATH")
def test_npm_ping_trusts_the_stage2_configured_ca(tmp_path, sandbox_and_real_ca):
    """Real npm CA-loading path against a synthetic local registry fixture.

    Requires a real, successful ``npm ping`` (exit 0) and a request that
    actually landed on the fixture registry -- not merely the absence of a
    certificate-error string in the output.
    """
    basename = _extract_node_extra_ca_basename()
    configured_ca = sandbox_and_real_ca["sandbox_ca"].parent / basename

    home = tmp_path / "npm-home"
    cache = tmp_path / "npm-cache"
    project = tmp_path / "npm-project"
    home.mkdir()
    cache.mkdir()
    project.mkdir()

    env = _npm_env(home, project, configured_ca)

    ip_leaf_cert, ip_leaf_key = _mint_ip_leaf(
        sandbox_and_real_ca["sandbox_ca"],
        sandbox_and_real_ca["sandbox_ca_key"],
        "127.0.0.1",
        tmp_path,
        sandbox_and_real_ca["openssl_env"],
    )

    with _TlsFixtureServer(ip_leaf_cert, ip_leaf_key) as server:
        registry = f"https://127.0.0.1:{server.port}/"
        result = _npm_ping(registry, cache, project, env)
        hits = list(server.hits)

    combined = (result.stdout + result.stderr).decode("utf-8", "replace")
    assert result.returncode == 0, combined
    assert hits, "npm ping never reached the fixture registry"


@pytest.mark.skipif(NPM is None, reason="requires npm on PATH")
@pytest.mark.parametrize("wrong_ca_key", ["real_ca", "other_ca"])
def test_npm_ping_rejects_wrong_ca(tmp_path, sandbox_and_real_ca, wrong_ca_key):
    """npm must reject the sandbox proxy's leaf when it isn't given the right CA.

    Mirrors the Node-level negative tests through the real npm CLI: trusting
    only an unrelated CA must fail the handshake with a certificate-specific
    error, not merely a nonzero exit code.
    """
    wrong_ca = sandbox_and_real_ca[wrong_ca_key]

    home = tmp_path / "npm-home"
    cache = tmp_path / "npm-cache"
    project = tmp_path / "npm-project"
    home.mkdir()
    cache.mkdir()
    project.mkdir()

    env = _npm_env(home, project, wrong_ca)

    ip_leaf_cert, ip_leaf_key = _mint_ip_leaf(
        sandbox_and_real_ca["sandbox_ca"],
        sandbox_and_real_ca["sandbox_ca_key"],
        "127.0.0.1",
        tmp_path,
        sandbox_and_real_ca["openssl_env"],
    )

    with _TlsFixtureServer(ip_leaf_cert, ip_leaf_key) as server:
        registry = f"https://127.0.0.1:{server.port}/"
        result = _npm_ping(registry, cache, project, env)
        hits = list(server.hits)

    combined = (result.stdout + result.stderr).decode("utf-8", "replace").lower()
    assert result.returncode != 0, combined
    assert any(marker in combined for marker in _CERT_ERROR_MARKERS), combined
    assert not hits, "npm should never have completed a TLS handshake with the wrong CA"
