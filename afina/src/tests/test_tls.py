"""R-12: опциональный TLS/mTLS для Platform API (stdlib ssl)."""
import http.client
import os
import shutil
import ssl
import subprocess
import tempfile
import threading
import time
import unittest

from afina.server.app import create_server


def _openssl(*args):
    subprocess.run(["openssl", *args], check=True, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)


@unittest.skipUnless(shutil.which("openssl"), "openssl недоступен")
class TLSOptional(unittest.TestCase):
    def test_tls_mtls_and_hsts(self):
        td = tempfile.TemporaryDirectory()
        d = td.name
        try:
            ca_key, ca_crt = os.path.join(d, "ca.key"), os.path.join(d, "ca.crt")
            srv_key, srv_csr, srv_crt = (os.path.join(d, "srv.key"),
                                         os.path.join(d, "srv.csr"),
                                         os.path.join(d, "srv.crt"))
            cli_key, cli_csr, cli_crt = (os.path.join(d, "cli.key"),
                                         os.path.join(d, "cli.csr"),
                                         os.path.join(d, "cli.crt"))
            _openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                     "-subj", "/CN=AfinaTestCA", "-keyout", ca_key, "-out", ca_crt)
            _openssl("req", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=localhost",
                     "-keyout", srv_key, "-out", srv_csr)
            _openssl("x509", "-req", "-in", srv_csr, "-CA", ca_crt, "-CAkey", ca_key,
                     "-CAcreateserial", "-days", "1", "-out", srv_crt)
            _openssl("req", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=client",
                     "-keyout", cli_key, "-out", cli_csr)
            _openssl("x509", "-req", "-in", cli_csr, "-CA", ca_crt, "-CAkey", ca_key,
                     "-CAcreateserial", "-days", "1", "-out", cli_crt)

            httpd, app = create_server(db_path=os.path.join(d, "tls.db"), host="127.0.0.1",
                                       port=0, tls_cert=srv_crt, tls_key=srv_key,
                                       tls_ca=ca_crt, tls_require_client=True)
            self.assertTrue(app.tls_enabled)
            th = threading.Thread(target=httpd.serve_forever, daemon=True)
            th.start()
            time.sleep(0.2)
            try:
                ctx = ssl._create_unverified_context()  # проверяем mTLS и HSTS, не цепочку теста
                ctx.load_cert_chain(cli_crt, cli_key)
                conn = http.client.HTTPSConnection("127.0.0.1", httpd.server_address[1],
                                                   context=ctx, timeout=5)
                conn.request("GET", "/healthz")
                r = conn.getresponse()
                body = r.read()
                conn.close()
                self.assertEqual(r.status, 200, body[:200])
                self.assertIn("Strict-Transport-Security", r.headers)
                self.assertIn(b'"status"', body)
            finally:
                httpd.shutdown()
                httpd.server_close()
        finally:
            td.cleanup()
