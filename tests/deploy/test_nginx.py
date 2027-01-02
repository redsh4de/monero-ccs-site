"""nginx.conf: what the web server sends, as nginx serves the rendered site."""

import hashlib
import re
import shutil
import socket
import ssl
from pathlib import Path
from urllib.parse import unquote

import pytest

from render import runner
from harness import DEPLOY, EXAMPLE, REPO, replaced, run
from installing import make_certificate
from checks.markup import IMAGE_PATHS
from web import CURL_HERE

IMG_SRC = " ".join(["'self'", *(f"https://{host}" for host in sorted(IMAGE_PATHS))])
CSP = (
    f"default-src 'none'; img-src {IMG_SRC}; style-src 'self'; font-src 'self';"
    " form-action 'none'; frame-ancestors 'none'; base-uri 'none'"
)
SITE = Path("/var/lib/ccs/site/1")
ORIGIN = "https://ccs.getmonero.org"


# real proposals, each at the address that links to it have used for years
PROPOSALS = [
    "MoneroKon-2022-CCS",
    "Core%20website%20translation%20to%20serbian",
    "fcmp++-development",
    "fcmp%2B%2B-development",
    "v1docq47-into-russian-(february-july)",
    "%200xfffc-2025Q1",
]


@pytest.fixture(scope="module")
def nginx(tmp_path_factory):
    """Serve the rendered example site with deploy/web/nginx.conf, as installed."""
    shutil.rmtree(SITE, ignore_errors=True)
    SITE.parent.mkdir(parents=True, exist_ok=True)
    inputs = shutil.copytree(EXAMPLE, tmp_path_factory.mktemp("render") / "in")
    for name in map(unquote, PROPOSALS):
        (inputs / f"proposals/{name}.md").write_text("x")
    runner.render(REPO, inputs, SITE)
    (SITE / "status.json").write_text("{}")
    shutil.copy(
        SITE / "proposals/example-funding.html", SITE / "proposals/with space.html"
    )
    (SITE / "file.unknown").write_text("x\n")
    (SITE / "leak.html").symlink_to("/etc/passwd")
    (SITE / "inner.html").symlink_to(SITE / "index.html")
    current = Path("/var/lib/ccs/live")
    current.unlink(missing_ok=True)
    current.symlink_to(SITE)
    make_certificate()
    Path("/etc/nginx/sites-enabled/default").unlink(missing_ok=True)
    shutil.copy(DEPLOY / "web/nginx.conf", "/etc/nginx/conf.d/ccs.conf")
    acme = Path("/var/www/acme/.well-known/acme-challenge")
    acme.mkdir(parents=True, exist_ok=True)
    (acme / "t1").write_text("token-1\n")
    run("nginx")
    yield SITE
    run("nginx", "-s", "stop")


def head(path, *options):
    """Return the status line and the headers nginx sends for a path, over TLS."""
    sent = run(*CURL_HERE, "-o", "/dev/null", "-D", "-", *options, ORIGIN + path)
    return sent.stdout.replace("\r", "").splitlines()


def status(path):
    return int(head(path)[0].split()[1])


def headers(path, name):
    prefix = f"{name.lower()}: "
    return [
        line[len(prefix) :] for line in head(path) if line.lower().startswith(prefix)
    ]


def built(pattern):
    found = sorted(SITE.glob(pattern))
    assert found, f"the build holds no {pattern}"
    return "/" + str(found[0].relative_to(SITE))


def plain(path, host="ccs.getmonero.org"):
    """Return the headers and body of a request to port 80."""
    sent = run(
        "curl", "-s", "-D", "-", "-H", f"Host: {host}", f"http://127.0.0.1{path}"
    )
    return sent.stdout.replace("\r", "")


def test_the_site_config_loads_with_no_warnings(nginx):
    checked = run("nginx", "-t")
    assert "warn" not in checked.stderr.lower()


@pytest.mark.parametrize(
    "path, code",
    [
        pytest.param("/", 200, id="the home page"),
        pytest.param("/ideas/", 200, id="a folder"),
        pytest.param("/proposals/with%20space.html", 200, id="a name with a space"),
        pytest.param("/missing.html", 404, id="a missing page"),
        pytest.param("/404.html", 200, id="the 404 page, which the monitor fetches"),
        pytest.param("_astro/*.css", 200, id="a stylesheet"),
        pytest.param("/../../etc/passwd", 404, id="a file off the site"),
        pytest.param("/.git/config", 404, id="a hidden file"),
        pytest.param("/proposals/", 403, id="a folder without a page of its own"),
    ],
)
def test_every_response_has_one_of_each_security_header(nginx, path, code):
    path = built(path) if "*" in path else path
    assert status(path) == code
    assert headers(path, "Content-Security-Policy") == [CSP]
    assert headers(path, "X-Content-Type-Options") == ["nosniff"]
    assert headers(path, "Referrer-Policy") == ["no-referrer"]
    assert headers(path, "Strict-Transport-Security") == ["max-age=31536000"]
    assert headers(path, "Set-Cookie") == []


@pytest.mark.parametrize(
    "path, kind",
    [
        pytest.param("/feed.xml", "application/rss+xml; charset=utf-8", id="the feed"),
        pytest.param(
            "/index.php/projects",
            "application/json; charset=utf-8",
            id="the projects API",
        ),
        pytest.param(
            "/status.json", "application/json; charset=utf-8", id="status.json"
        ),
        pytest.param("_astro/*.avif", "image/avif", id="AVIF"),
        pytest.param("_astro/*.woff2", "font/woff2", id="WOFF2"),
        pytest.param("_astro/*.css", "text/css; charset=utf-8", id="CSS"),
        pytest.param(
            "/file.unknown", "application/octet-stream", id="an unknown extension"
        ),
    ],
)
def test_each_file_has_its_type(nginx, path, kind):
    path = built(path) if "*" in path else path
    assert headers(path, "Content-Type") == [kind]


@pytest.mark.parametrize("name", PROPOSALS)
def test_a_proposal_opens_at_the_address_of_its_file_name(nginx, name):
    assert status(f"/proposals/{name}.html") == 200


def test_a_missing_page_shows_the_404_page(nginx):
    page = run(*CURL_HERE, ORIGIN + "/missing.html").stdout
    assert page == (SITE / "404.html").read_text()


def test_a_folder_without_its_slash_redirects(nginx):
    assert status("/ideas") == 301
    locations = headers("/ideas", "Location")
    assert len(locations) == 1 and locations[0].endswith("/ideas/"), locations


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("/leak.html", id="out of the tree"),
        pytest.param("/inner.html", id="inside it"),
    ],
)
def test_a_symlink_is_refused(nginx, path):
    assert status(path) == 403


@pytest.mark.parametrize(
    "path", ["/", "/feed.xml", "/index.php/projects", "_astro/*.css"]
)
def test_text_is_sent_compressed(nginx, path):
    path = built(path) if "*" in path else path
    assert "content-encoding: gzip" in head(path, "-H", "Accept-Encoding: gzip")


def send_odd_hello():
    """Offer TLS without the groups extension, which nginx logs at crit."""
    context, sent = ssl.create_default_context(), ssl.MemoryBIO()
    context.set_ecdh_curve("prime256v1")
    with pytest.raises(ssl.SSLWantReadError):
        context.wrap_bio(ssl.MemoryBIO(), sent, server_hostname="x").do_handshake()
    hello, groups = sent.read(), b"\0\x0a\0\4\0\2\0\x17"
    assert groups in hello
    with socket.create_connection(("127.0.0.1", 443), timeout=10) as client:
        client.sendall(hello.replace(groups, b"\xff" + groups[1:]))
        while client.recv(4096):
            pass


def test_no_log_names_a_visitor(nginx):
    for path in ("/", "/missing.html", "/leak.html", "/proposals/"):
        status(path)
        plain(path)
    plain("/.well-known/acme-challenge/missing")
    send_odd_hello()
    logs = [path.read_text() for path in Path("/var/log/nginx").glob("*.log")]
    assert logs and not any("127.0.0.1" in log for log in logs)


def test_only_astro_files_are_cached_for_good(nginx):
    assert headers(built("_astro/*.css"), "Cache-Control") == ["max-age=315360000"]
    assert headers("/", "Cache-Control") == ["no-cache"]


def test_port_80_answers_acme_and_redirects_the_rest_to_https(nginx):
    assert plain("/.well-known/acme-challenge/t1").endswith("token-1\n")
    assert plain("/.well-known/other").startswith("HTTP/1.1 301")
    redirect = plain("/ideas/")
    assert redirect.startswith("HTTP/1.1 301")
    assert "\nLocation: https://ccs.getmonero.org/ideas/\n" in redirect


def test_a_forged_host_does_not_steer_the_redirect(nginx):
    assert "\nLocation: https://ccs.getmonero.org/x\n" in plain(
        "/x", host="evil.example"
    )


def tls(*options, refusal=None):
    target = ["-connect", "127.0.0.1:443", "-servername", "ccs.getmonero.org"]
    return run("openssl", "s_client", *target, *options, input="", refusal=refusal)


@pytest.mark.parametrize("version", ["-tls1_3", "-tls1_2"])
def test_tls_1_3_and_1_2_are_offered(nginx, version):
    tls(version)


def test_tls_1_1_is_refused_even_to_a_client_that_offers_it(nginx):
    tls("-tls1_1", "-cipher", "DEFAULT:@SECLEVEL=0", refusal="alert protocol version")


def test_no_session_ticket_is_handed_out(nginx):
    assert "TLS session ticket:" not in tls("-tls1_2").stdout


def test_every_address_of_the_old_site_opens_its_page(nginx, tmp_path):
    titles = {
        "/": "Monero CCS</title>",
        "/ideas/": "Ideas",
        "/funding-required/": "Funding Required",
        "/work-in-progress/": "Work in Progress",
        "/completed-proposals/": "Completed",
        "/what-is-ccs/": "What is the CCS",
        "/how-to-ccs/": "How to submit a CCS proposal",
        "/donate/": "Donate",
    }
    for path, title in titles.items():
        run(*CURL_HERE, "-o", tmp_path / "page", ORIGIN + path)
        assert f"<title>{title}" in (tmp_path / "page").read_text(), path


def weight(page):
    """Return the bytes that nginx sends for a page and all that it may show."""
    file = SITE / page[1:]
    text = (file / "index.html" if file.is_dir() else file).read_text()
    files = re.findall('(?:href|src)="(/(?:_astro|meta|qr)/[^"]*)"', text)
    style = (SITE / built("_astro/*.css")[1:]).read_text()
    files += re.findall(r"url\((/_astro/[^)]*\.avif)\)", style)
    sent = ["-H", "Accept-Encoding: gzip", "-w", "%{size_download} "]
    for file in [page, *set(files)]:
        sent += ["-o", "/dev/null", ORIGIN + file]
    return sum(map(int, run(*CURL_HERE, *sent).stdout.split()))


def test_a_first_visit_costs_little(nginx, tmp_path):
    """The proposal is as long as the longest of 2026, and the list holds 300."""
    inputs = shutil.copytree(EXAMPLE, tmp_path / "in")
    done = (inputs / "proposals/example-completed.md").read_text()
    guides = "".join(path.read_text() for path in sorted(DEPLOY.rglob("*.md")))
    (inputs / "proposals/long.md").write_text(done + guides[:34_000])
    for number in range(298):
        # as long as a real title, and as hard to compress
        title = hashlib.sha256(str(number).encode()).hexdigest()[:40]
        text = replaced(done, "title: Example completed", f"title: {title}")
        (inputs / f"proposals/{title[:20]}.md").write_text(text)
    runner.render(REPO, inputs, tmp_path / "out")
    shutil.copy(tmp_path / "out/completed-proposals/index.html", SITE / "300.html")
    shutil.copy(tmp_path / "out/proposals/long.html", SITE)
    assert (SITE / "300.html").read_text().count("<article ") == 300
    most = {"/": 100_000, "/300.html": 100_000, "/long.html": 100_000}
    most["/how-to-ccs/"] = 300_000
    heavy = {page: weight(page) for page in most}
    assert {page: size for page, size in heavy.items() if size > most[page]} == {}
