"""nginx.conf: what the web server sends, as nginx serves the rendered site."""

import shutil
import socket
import ssl
from pathlib import Path

import pytest

import lib
from harness import DEPLOY, EXAMPLE, REPO, run
from installing import make_certificate
from safety import IMAGE_PATHS
from web import CURL_HERE

IMG_SRC = " ".join(["'self'", *(f"https://{host}" for host in sorted(IMAGE_PATHS))])
CSP = (
    f"default-src 'none'; img-src {IMG_SRC}; style-src 'self'; font-src 'self';"
    " form-action 'none'; frame-ancestors 'none'; base-uri 'none'"
)
SITE = Path("/var/lib/ccs/site/1")
ORIGIN = "https://ccs.getmonero.org"


@pytest.fixture(scope="module")
def nginx():
    """Serve the rendered example site with deploy/web/nginx.conf, as installed."""
    shutil.rmtree(SITE, ignore_errors=True)
    lib.render(REPO, EXAMPLE, SITE)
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
    ],
)
def test_every_response_has_one_of_each_security_header(nginx, path, code):
    path = built(path) if "*" in path else path
    assert status(path) == code
    assert headers(path, "Content-Security-Policy") == [CSP]
    assert headers(path, "X-Content-Type-Options") == ["nosniff"]
    assert headers(path, "Referrer-Policy") == ["no-referrer"]
    assert headers(path, "Strict-Transport-Security") == ["max-age=31536000"]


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
