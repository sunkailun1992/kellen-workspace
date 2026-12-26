"""服务身份第二期：托管启动的健康与指标探测在 HTTP 模式不是 off 时改走 HTTPS，出示 dev-tools 证书。

- 建连后先核对对端证书的 SPIFFE 身份是不是本服务，不是就不发请求（运维令牌不交给冒名者）。
- strict 另探一次“不带客户端证书”：握手照常完成、应用回 403，才算通过。
- off 照旧明文。
真实 TLS 的两例用 openssl 现场生成的合成 CA 与证书，在本机回环起服务，不读任何真实凭据。
"""
import http.server
import importlib.util
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location("managed_mtls", ROOT / "scripts/manage-observed.py")
managed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(managed)

CLIENT = object()
NO_CERTIFICATE = object()


def openssl(*args, cwd):
    subprocess.run(["openssl", *args], cwd=cwd, check=True, capture_output=True)


def issue(directory, name, uri, usage):
    """合成 CA 签一张只带 URI SAN 的 EC 证书（OpenSSL 与 LibreSSL 都认的写法）。"""
    openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", f"{name}.key", cwd=directory)
    openssl("req", "-new", "-key", f"{name}.key", "-subj", f"/CN={name}", "-out", f"{name}.csr", cwd=directory)
    # Python 3.13 起缺省按 VERIFY_X509_STRICT 校验：非自签证书要带 AKI（OpenBao 签的证书都带）
    (directory / f"{name}.ext").write_text(
        "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
        "authorityKeyIdentifier=keyid\nsubjectKeyIdentifier=hash\n"
        f"extendedKeyUsage={usage}\nsubjectAltName=URI:{uri}\n")
    openssl("x509", "-req", "-in", f"{name}.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial",
            "-days", "1", "-extfile", f"{name}.ext", "-out", f"{name}.pem", cwd=directory)


def synthetic_pki(directory):
    openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", "ca.key", cwd=directory)
    (directory / "ca.cnf").write_text(
        "[req]\ndistinguished_name = dn\nprompt = no\n[dn]\nCN = synthetic-root\n"
        "[v3_ca]\nbasicConstraints = critical,CA:TRUE\nkeyUsage = critical,keyCertSign,cRLSign\n"
        "subjectKeyIdentifier = hash\n")
    openssl("req", "-new", "-x509", "-key", "ca.key", "-config", "ca.cnf", "-extensions", "v3_ca", "-days", "1",
            "-out", "ca.pem", cwd=directory)
    issue(directory, "user", "spiffe://github-dev/user", "serverAuth")
    issue(directory, "dev-tools", "spiffe://github-dev/dev-tools", "clientAuth")


class TlsServer:
    """本机回环上的 HTTPS 服务：要客户端证书但不强制，记下每个请求的路径与对端身份。"""

    def __init__(self, directory, identity):
        server = self
        self.requests = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                peer = self.connection.getpeercert() or {}
                uris = [value for key, value in peer.get("subjectAltName", ()) if key == "URI"]
                server.requests.append((self.path, uris, self.headers.get("actuatorReq")))
                self.send_response(200 if uris else 403)
                self.send_header("content-length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(directory / f"{identity}.pem", directory / f"{identity}.key")
        context.load_verify_locations(directory / "ca.pem")
        context.verify_mode = ssl.CERT_OPTIONAL
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.socket = context.wrap_socket(self.httpd.socket, server_side=True)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


def identity_directory(pki):
    """按私有目录的布局摆放合成证书：<目录>/github-dev/bundle.pem 与 dev-tools/{cert,key}.pem（0600）。"""
    base = pki / "identity" / "github-dev"
    (base / "dev-tools").mkdir(parents=True)
    for source, target in (("ca.pem", "bundle.pem"), ("dev-tools.pem", "dev-tools/cert.pem"),
                           ("dev-tools.key", "dev-tools/key.pem")):
        (base / target).write_bytes((pki / source).read_bytes())
        (base / target).chmod(0o600)
    return pki / "identity"


class ManagedMtlsProbeTest(unittest.TestCase):
    def start(self, mode, statuses):
        """用户服务（业务与管理同端口）走完整的启动核对；http_status 按 statuses 回状态，记下每次调用。"""
        calls = []

        def http_status(url, token=None, tls=None, identity=None):
            calls.append(SimpleNamespace(url=url, token=token, tls=tls, identity=identity))
            return statuses(url, token, tls)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = root / "state"
            (state / "logs").mkdir(parents=True)
            (state / "logs/user.json").write_text("{}\n")
            args = SimpleNamespace(service="user", replace_pid=101, timeout=5, http_mode=mode)
            environment = {"GITHUB_ACTUATOR_TOKEN": "synthetic", "GITHUB_NACOS_NAMESPACE": "github-dev"}
            child = SimpleNamespace(pid=456, poll=lambda: None)
            with patch.object(managed, "ROOT", root), \
                    patch.object(managed, "validate_private_bootstrap"), \
                    patch.object(managed.subprocess, "run", return_value=SimpleNamespace(returncode=0)), \
                    patch.object(managed.subprocess, "Popen", return_value=child), \
                    patch.object(managed, "launch_preflight"), \
                    patch.object(managed, "stop_owned"), \
                    patch.object(managed, "owned_service", return_value=True), \
                    patch.object(managed, "listener", return_value=[101]), \
                    patch.object(managed, "dev_tools_context", return_value=CLIENT), \
                    patch.object(managed, "no_client_certificate_context", return_value=NO_CERTIFICATE), \
                    patch.object(managed, "http_status", side_effect=http_status), \
                    patch.object(managed.time, "sleep"):
                try:
                    managed.service_start(args, environment, state)
                    outcome = None
                except Exception as error:  # noqa: BLE001 - 断言里看具体类型
                    outcome = error
                record = (state / "user.json").read_text()
        return calls, outcome, record

    @staticmethod
    def healthy(url, token, tls):
        if tls is NO_CERTIFICATE:
            return 403
        return 200 if url.endswith("/health") or token == "synthetic" else 401

    def test_manage_observed_uses_https_with_the_dev_tools_identity_when_mtls_is_on(self):
        calls, outcome, record = self.start("permissive", self.healthy)
        self.assertIsNone(outcome)
        self.assertIn('"status": "verified"', record)
        self.assertTrue(calls)
        for call in calls:
            self.assertTrue(call.url.startswith("https://"), call.url)
            self.assertIs(call.tls, CLIENT)
            self.assertEqual(call.identity, "user")
        self.assertNotIn("no_client_certificate_http", record, "permissive 不探无证书")

    def test_missing_certificate_is_expected_to_be_403_in_strict(self):
        calls, outcome, record = self.start("strict", self.healthy)
        self.assertIsNone(outcome)
        self.assertIn('"no_client_certificate_http": 403', record)
        bare = [call for call in calls if call.tls is NO_CERTIFICATE]
        self.assertEqual(len(bare), 1)
        self.assertTrue(bare[0].url.startswith("https://"))

    def test_strict_fails_when_a_caller_without_certificate_gets_through(self):
        def lenient(url, token, tls):
            return 200 if tls is NO_CERTIFICATE else self.healthy(url, token, tls)

        _, outcome, record = self.start("strict", lenient)
        self.assertIsInstance(outcome, ValueError)
        self.assertNotIn('"status": "verified"', record)

    def test_off_stays_plain_http_without_client_certificates(self):
        calls, outcome, _ = self.start("off", self.healthy)
        self.assertIsNone(outcome)
        for call in calls:
            self.assertTrue(call.url.startswith("http://"), call.url)
            self.assertIsNone(call.tls)


@unittest.skipUnless(subprocess.run(["openssl", "version"], capture_output=True).returncode == 0, "需要 openssl")
class HttpsProbeTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.pki = Path(self.temporary.name)
        synthetic_pki(self.pki)
        self.identity = identity_directory(self.pki)

    def tearDown(self):
        self.temporary.cleanup()

    def test_probe_presents_dev_tools_and_checks_the_service_identity(self):
        context = managed.dev_tools_context(self.identity)
        with TlsServer(self.pki, "user") as server:
            status = managed.http_status(f"https://127.0.0.1:{server.port}/actuator/health", "synthetic",
                                         tls=context, identity="user")
        self.assertEqual(status, 200)
        self.assertEqual(server.requests, [("/actuator/health", ["spiffe://github-dev/dev-tools"], "synthetic")])

    def test_probe_refuses_another_identity_before_sending_the_token(self):
        context = managed.dev_tools_context(self.identity)
        with TlsServer(self.pki, "user") as server:
            with self.assertRaises(ValueError):
                managed.http_status(f"https://127.0.0.1:{server.port}/actuator/prometheus", "synthetic",
                                    tls=context, identity="ai")
        self.assertEqual(server.requests, [], "身份不符时不发请求，运维令牌不出本机")

    def test_probe_without_client_certificate_reaches_the_application(self):
        context = managed.no_client_certificate_context(self.identity)
        with TlsServer(self.pki, "user") as server:
            status = managed.http_status(f"https://127.0.0.1:{server.port}/actuator/health", tls=context,
                                         identity="user")
        self.assertEqual(status, 403)

    def test_expiring_dev_tools_certificate_is_refused(self):
        """合成证书只签 1 天：把“剩余不足”的门槛提到 2 天，它就该被拒，提示先跑 dev_tools_cert.py。"""
        with patch.object(managed, "DEV_TOOLS_MINIMUM_SECONDS", 2 * 86400):
            with self.assertRaisesRegex(ValueError, "dev_tools_cert"):
                managed.dev_tools_context(self.identity)
        self.assertIsNotNone(managed.dev_tools_context(self.identity), "缺省门槛一小时，1 天的证书可用")


if __name__ == "__main__":
    unittest.main()
