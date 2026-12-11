"""A site the monitor checks: its pages, ccs-back's checkout, and the backend."""

import ast
import hashlib
import json
import shutil
import ssl
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from fake_server import FakeServer
from fetching import Fetcher
from harness import DEPLOY, EXAMPLE, replaced, run
from signing import ADDRESS_LIST, ETC, Keys, make_etc, publish, write_list
from web import A, B, as_pushed

VALUES = Path("/var/lib/ccs-backend/values")
# monitor.py reads its unit's environment on import, so its ALWAYS is read from source
ALWAYS = next(
    ast.literal_eval(node.value)
    for node in ast.parse((DEPLOY / "backend/monitor.py").read_text()).body
    if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "ALWAYS"
)


def certificate(path: Path, days: int) -> Path:
    """Write a certificate for 127.0.0.1, valid for days, with its key, into path."""
    subject = ["-subj", "/CN=site", "-addext", "subjectAltName=IP:127.0.0.1"]
    files = ["-days", str(days), "-nodes", "-keyout", path, "-out", path]
    run("openssl", "req", "-x509", "-newkey", "ed25519", *subject, *files)
    return path


class SiteServer:
    """Serve a folder as the live site, and note the path of each request."""

    def __init__(self, certificate: Path | None = None):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), SiteHandler)
        self.httpd.site, self.certificate = self, certificate
        scheme = "http"
        if certificate:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(certificate)
            self.httpd.socket = context.wrap_socket(self.httpd.socket, server_side=True)
            scheme = "https"
        self.url = f"{scheme}://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def serve(self, root: Path) -> None:
        self.root, self.requested, self.headers = root, [], {}

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


class SiteHandler(SimpleHTTPRequestHandler):
    def __init__(self, request, address, server):
        super().__init__(request, address, server, directory=server.site.root)

    def log_request(self, *args):
        path = unquote(urlsplit(self.path).path)[1:]
        self.server.site.requested.append(path)
        self.server.site.headers[path] = self.headers


class Monitored:
    """A served site, ccs-back's checkout, and the monitor's state, under root.

    Only one site at a time owns /etc/ccs and the backend's values, so copy()
    puts back the baseline's.
    """

    def __init__(self, root: Path, server: FakeServer, site_server: SiteServer):
        self.root, self.server, self.site_server = root, server, site_server
        self.site, self.state = root / "site", root / "state"
        self.alerts = root / "run/alerts"
        self.checkout = root / "storage/proposals"
        self.env = {
            "SITE": site_server.url,
            "RELEASES": f"file://{root}/releases",
            "GITLAB_API": server.api,
            "CCS_BACK": str(root / "storage"),
            "STATE_DIRECTORY": str(self.state),
            "RUNTIME_DIRECTORY": str(root / "run"),
            "CREDENTIALS_DIRECTORY": str(server.credentials),
        }
        if site_server.certificate:
            self.env["CURL_CA_BUNDLE"] = str(site_server.certificate)

    @classmethod
    def build(cls, root: Path, keys: Keys, site_server: SiteServer) -> "Monitored":
        """Build release 1, a site rendered from it, and one monitor run."""
        server = FakeServer(root / "server")
        built = cls(root, server, site_server)
        fetcher = Fetcher(root / "web", server)
        shutil.copytree(fetcher.work, built.checkout)
        publish_merge_requests(server)
        built.publish_release(keys)

        shutil.rmtree(ETC, ignore_errors=True)
        make_etc(keys)
        write_list(ADDRESS_LIST, [A, B], keys)
        shutil.copytree(ETC, root / "etc")
        # as live, every proposal that takes donations has a listed address
        values = replaced(
            (EXAMPLE / "values").read_text(),
            "proposal example-no-address raised=0 contributions=0 address=-\n",
            f"proposal example-no-address raised=0 contributions=0 address={B}\n",
        )
        values = as_pushed(values, int(time.time()))
        VALUES.parent.mkdir(parents=True, exist_ok=True)
        for path in (VALUES, root / "values", fetcher.ccs / "in/values"):
            path.write_text(values)

        fetcher.fetch()
        env = {"CCS_DIR": str(fetcher.ccs), "SITE": site_server.url}
        run(built.release(1) / "deploy/web/update.py", env=env)
        shutil.copytree((fetcher.ccs / "current").resolve(), built.site)
        site_server.serve(built.site)
        built.monitor()
        server.stop()
        return built

    def publish_release(self, keys: Keys) -> None:
        """Publish release 1 of this repo, signed, and install it."""
        tar = publish(self.root / "releases", 1, keys)
        shutil.unpack_archive(tar, self.release(1), filter="tar")

    def copy(self, root: Path, server: FakeServer) -> "Monitored":
        """Copy this site to root, serve the copy, and use server as its GitLab."""
        shutil.rmtree(ETC)
        shutil.copytree(self.root / "etc", ETC)
        shutil.copy(self.root / "values", VALUES)
        copy = Monitored(root, server, self.site_server)
        for name in ("site", "state", "run", "storage", "lib", "releases"):
            shutil.copytree(self.root / name, root / name)
        # ccs-back's checkout belongs to another user, as live
        run("chown", "-R", "1234:1234", copy.checkout)
        publish_merge_requests(server)
        self.site_server.serve(copy.site)
        return copy

    def release(self, version: int) -> Path:
        return self.root / "lib/releases" / str(version)

    def monitor(self, release: int = 1, refusal: str | None = None, **env: str):
        script = self.release(release) / "deploy/backend/monitor.py"
        return run(script, refusal=refusal, env={**self.env, **env})

    def failures(self) -> list[str]:
        """Return the checks failing now, as the alert state names them."""
        return sorted(path.name for path in self.alerts.glob("[!.]*"))

    def age(self, name: str, seconds: int, field: int = 0) -> None:
        """Date a check's first failure seconds ago, or with field=1 its last alert."""
        parts = self.alert_state(name)
        parts[field] = str(int(time.time()) - seconds)
        (self.alerts / name).write_text(" ".join(parts))

    def failing_for(self, name: str, seconds: int) -> None:
        """Record a check as failing since seconds ago, so a failing run alerts."""
        (self.alerts / name).write_text(f"{int(time.time()) - seconds} 0 -\n")

    def reason(self, name: str) -> str:
        """Return the text a failing check records."""
        return self.alert_state(name)[2].rstrip("\n")

    def alert_state(self, name: str) -> list[str]:
        """Return a failing check's first failure, last alert and text."""
        path = self.alerts / name
        assert path.exists(), f"{name} is not failing; failing now: {self.failures()}"
        return path.read_text().split(" ", 2)

    def forget_verification(self, age: int = 3700) -> None:
        """Make GitLab's last check of the merge requests age seconds old."""
        path = self.state / "mrs-verified"
        digest = path.read_text().split()[0]
        path.write_text(f"{digest} {int(time.time()) - age}\n")

    def expected(self) -> list[str]:
        """Return each file of the expected render, sorted as the monitor sorts them."""
        root = self.state / "expected"
        return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())

    def flip(self, path: str) -> None:
        """Flip one bit of a served file. A second flip puts it back."""
        data = bytearray((self.site / path).read_bytes())
        data[-1] ^= 1
        (self.site / path).write_bytes(data)

    def set_status(self, **fields: object) -> None:
        """Set fields of the site's status.json."""
        path = self.site / "status.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), **fields}))

    def edit_merge_requests(self, edit) -> None:
        """Change the merge requests in the site's status.json with edit(mrs)."""
        path = self.site / "status.json"
        status = json.loads(path.read_text())
        edit(status["merge_requests"])
        path.write_text(json.dumps(status))


def publish_merge_requests(server: FakeServer) -> None:
    """Give the fake GitLab the example's open merge requests."""
    merge_requests = json.loads((EXAMPLE / "mr/open.json").read_text())
    for mr in merge_requests:
        server.changes(mr["iid"], [(name, True) for name in mr.pop("adds")])
        mr["author"] = {"username": mr["author"]}
        mr["sha"] = str(mr["iid"]) * 40
    server.set_merge_requests(merge_requests)


def page(path: str) -> str:
    """Return the name of the check that compares the file at path."""
    return "page-" + hashlib.sha256(path.encode()).hexdigest()[:16]
