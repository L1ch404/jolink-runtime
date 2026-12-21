import hashlib
import http.client
import io
import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError

import pytest

from jolink_runtime.launch import runtime_download
from jolink_runtime.launch.jdt_compile_session import JdtCandidate, JdtCompileError


@contextmanager
def responses(*steps):
    """Real HTTP, including clean EOF before the declared end of a response."""
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            index = len(requests)
            requests.append((self.path, self.headers.get("Range")))
            status, headers, body = steps[min(index, len(steps) - 1)]
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, str(value))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            worker.join(2)


def test_silent_short_read_resumes_exact_offset(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("JOLINK_DOWNLOAD_MIRROR", "official")
    body = b"prefix" * 11000 + b"tail"
    path = tmp_path / "worker.zip"
    split = len(body) - 4
    with responses(
        (200, {"Content-Length": len(body)}, body[:split]),
        (206, {"Content-Range": f"bytes {split}-{len(body)-1}/{len(body)}", "Content-Length": 4}, b"tail"),
    ) as (url, requests):
        digest = runtime_download.download_file(url, path, mirror_path=None)
    assert requests == [("/", None), ("/", f"bytes={split}-")]
    assert path.read_bytes() == body
    assert digest == hashlib.sha256(body).hexdigest()
    assert f"expected_bytes={len(body)}" in caplog.text
    assert f"received_bytes={split}" in caplog.text


@pytest.fixture
def fast_retries(monkeypatch):
    monkeypatch.setattr(runtime_download, "_wait_for_retry", lambda: None)
    monkeypatch.setenv("JOLINK_DOWNLOAD_MIRROR", "official")


@pytest.mark.parametrize("range_reply", [
    (200, {"Content-Length": 6}, b"abcdef"),  # ignored Range
    (416, {}, b""),
    (206, {"Content-Range": "bytes 2-5/6"}, b"cdef"),  # wrong start
    (206, {"Content-Range": "bytes 3-6/7"}, b"defg"),  # different total
    (206, {"Content-Range": "bytes 3-5/6", "Content-Length": 4}, b"defg"),
    (206, {}, b"def"),
])
def test_refused_or_invalid_range_restarts_cleanly(tmp_path, fast_retries, range_reply):
    target = tmp_path / "bundle"
    with responses(
        (200, {"Content-Length": 6}, b"old"), range_reply,
        (200, {"Content-Length": 6}, b"abcdef"),
    ) as (url, requests):
        runtime_download.download_file(url, target, mirror_path=None,
                                       expected_sha256=hashlib.sha256(b"abcdef").hexdigest())
    assert target.read_bytes() == b"abcdef"
    assert requests == [("/", None), ("/", "bytes=3-")] + ([] if range_reply[0] == 200 else [("/", None)])


def test_resume_again_after_partial_tail_and_lost_connection(tmp_path, fast_retries):
    target = tmp_path / "worker"
    with responses(
        (200, {"Content-Length": 6}, b"ab"),
        (206, {"Content-Range": "bytes 2-5/6", "Content-Length": 4}, b"cd"),
        (503, {}, b""),
        (206, {"Content-Range": "bytes 4-5/6"}, b"ef"),
    ) as (url, requests):
        runtime_download.download_file(url, target, mirror_path=None,
                                       expected_sha256=hashlib.sha256(b"abcdef").hexdigest())
    assert target.read_bytes() == b"abcdef"
    assert [r for _, r in requests] == [None, "bytes=2-", "bytes=4-", "bytes=4-"]


def test_no_invalid_prefix_is_published_or_shared_across_sources(tmp_path, fast_retries, monkeypatch, caplog):
    path = tmp_path / "core.jar"
    sha = hashlib.sha256(b"good").hexdigest()
    with responses(
        (200, {"Content-Length": 4}, b"ba"),
        (206, {"Content-Range": "bytes 2-3/4"}, b"dd"),
        (200, {}, b"<html>denied</html>"),
        (200, {}, b"good"),
    ) as (base, requests):
        monkeypatch.setenv("JOLINK_DOWNLOAD_MIRROR", base + "/mirror")
        assert runtime_download.download_file(base + "/official", path, mirror_path="core.jar",
                                              expected_sha256=sha) == sha
    assert path.read_bytes() == b"good"
    assert requests == [("/mirror/core.jar", None), ("/mirror/core.jar", "bytes=2-"),
                        ("/mirror/core.jar", None), ("/official", None)]
    assert "phase=checksum" in caplog.text and f"expected_sha256={sha}" in caplog.text
    assert "actual_sha256=" + hashlib.sha256(b"badd").hexdigest() in caplog.text


def test_unrequested_partial_and_terminal_bad_hash(tmp_path, fast_retries):
    with responses(
        (206, {"Content-Range": "bytes 0-2/6"}, b"abc"),
        (200, {}, b"bad"),
    ) as (base, requests):
        with pytest.raises(runtime_download.DownloadIntegrityError):
            runtime_download.download_file(base, tmp_path/"archive", mirror_path=None,
                                           expected_sha256=hashlib.sha256(b"abc").hexdigest())
    assert len(requests) == 2


def test_short_transfer_budget_is_bounded(tmp_path, fast_retries):
    with responses(
        (200, {"Content-Length": 6}, b"abc"),
        (206, {"Content-Range": "bytes 3-5/6"}, b""),
        (206, {"Content-Range": "bytes 3-5/6"}, b""),
        (206, {"Content-Range": "bytes 3-5/6"}, b""),
        (200, {"Content-Length": 6}, b"abc"),
    ) as (base, requests):
        with pytest.raises(http.client.HTTPException, match="length mismatch"):
            runtime_download.download_file(base, tmp_path / "broken", mirror_path=None)
    assert [r for _, r in requests] == [None, "bytes=3-", "bytes=3-", "bytes=3-", None]


def test_resume_enforces_limit_on_combined_bytes(tmp_path, fast_retries):
    with responses(
        (200, {"Content-Length": 6}, b"abc"),
        (206, {"Content-Range": "bytes 3-5/6"}, b"def"),
    ) as (base, requests):
        with pytest.raises(ValueError, match="download limit"):
            runtime_download.download_file(base, tmp_path / "jar", mirror_path=None, max_bytes=5)
    assert len(requests) == 2


def test_bad_jdt_digest_never_installs_a_jar(tmp_path, fast_retries):
    with responses((200, {}, b"wrong")) as (base, requests):
        lock = {
            "repository_url": base,
            "artifacts": [{"filename": "core.jar", "sha256": hashlib.sha256(b"good").hexdigest()}],
        }
        root = tmp_path / "candidate"
        with pytest.raises(JdtCompileError) as error:
            JdtCandidate._install_product_candidate(lock, product_root=root, legacy_roots=())
    assert len(requests) == 2
    assert error.value.error_code == "JDT_CANDIDATE_INTEGRITY_MISMATCH"
    assert not root.exists() and not list(tmp_path.rglob("*.jar"))


def test_jdk_source_archive_uses_exact_mirror_path_without_os_guess(monkeypatch):
    monkeypatch.setenv("JOLINK_DOWNLOAD_MIRROR", "cn")
    path = "jdk/temurin-21.0.12.1+1/OpenJDK21U-jdk-sources_21.0.12.1_1.tar.gz"
    official = "https://example.invalid/sources.tar.gz"
    assert runtime_download._download_sources(official, path) == [
        ("jolink", runtime_download.JOLINK_MIRROR + "/" + path),
        ("official", official),
    ]


@contextmanager
def download_server(mirror_status=200, *, tuna_status=200, jolink_status=200):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            statuses = {
                "/mirror/": mirror_status,
                "/tuna/": tuna_status,
                "/jolink/": jolink_status,
            }
            status = next(
                (
                    value
                    for prefix, value in statuses.items()
                    if self.path.startswith(prefix)
                ),
                200,
            )
            payload = b"pinned official bytes"
            self.send_response(status)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", requests
    finally:
        server.shutdown()
        server.server_close()
        worker.join(2)


def test_real_http_jdk_source_mirror_falls_back_to_official(tmp_path, monkeypatch):
    with download_server(jolink_status=404) as (base, requests):
        monkeypatch.setenv("JOLINK_DOWNLOAD_MIRROR", "cn")
        monkeypatch.setattr(runtime_download, "JOLINK_MIRROR", base + "/jolink")
        monkeypatch.setattr(runtime_download, "TUNA_MIRROR", base + "/tuna")
        path = "jdk/temurin-21.0.12.1+1/OpenJDK21U-jdk-sources_21.0.12.1_1.tar.gz"
        output = tmp_path / "sources.tar.gz"
        digest = runtime_download.download_file(base + "/official/sources.tar.gz", output, mirror_path=path)
        assert requests == ["/jolink/" + path, "/official/sources.tar.gz"]
        assert output.read_bytes() == b"pinned official bytes"
        assert digest == hashlib.sha256(output.read_bytes()).hexdigest()


@pytest.mark.parametrize("mirror_status", [200, 403, 404, 503])
def test_real_http_mirror_then_official(tmp_path, monkeypatch, mirror_status):
    with download_server(mirror_status) as (base, requests):
        monkeypatch.setenv("JOLINK_DOWNLOAD_MIRROR", base + "/mirror/")
        path = tmp_path / "jdk.zip"
        sha = runtime_download.download_file(
            base + "/official/jdk.zip", path, mirror_path="jdk/21/jdk.zip"
        )
        assert path.read_bytes() == b"pinned official bytes"
        assert sha == hashlib.sha256(path.read_bytes()).hexdigest()
        expected = ["/mirror/jdk/21/jdk.zip"]
        if mirror_status == 503:
            expected.append("/mirror/jdk/21/jdk.zip")
        if mirror_status != 200:
            expected.append("/official/jdk.zip")
        assert requests == expected


@pytest.mark.parametrize("mirror_path", [None, "jdk/21/jdk.zip"])
@pytest.mark.parametrize("setting", [None, "", "official"])
def test_explicit_official_only(tmp_path, monkeypatch, mirror_path, setting):
    with download_server() as (base, requests):
        if setting is None:
            monkeypatch.delenv("JOLINK_DOWNLOAD_MIRROR", raising=False)
        else:
            monkeypatch.setenv("JOLINK_DOWNLOAD_MIRROR", setting)
        runtime_download.download_file(
            base + "/official", tmp_path / "jdk.zip", mirror_path=mirror_path
        )
        assert requests == ["/official"]


def test_partial_mirror_is_replaced_not_appended(tmp_path, monkeypatch):
    class Interrupted(io.BytesIO):
        def read(self, size):
            if self.tell():
                raise http.client.IncompleteRead(b"partial")
            return super().read(size)

    monkeypatch.setenv("JOLINK_DOWNLOAD_MIRROR", "https://mirror.invalid")
    requests = []

    def open_url(request, **kwargs):
        requests.append(request.full_url)
        return Interrupted(b"partial") if len(requests) == 1 else io.BytesIO(b"whole")

    monkeypatch.setattr(runtime_download.urllib.request, "urlopen", open_url)
    path = tmp_path / "jdk.zip"
    sha = runtime_download.download_file(
        "https://official.invalid/file", path, mirror_path="jdk/file"
    )
    assert path.read_bytes() == b"whole"
    assert sha == hashlib.sha256(b"whole").hexdigest()
    assert len(requests) == 2


def test_both_sources_fail_without_hidden_retries(tmp_path, monkeypatch):
    monkeypatch.setenv("JOLINK_DOWNLOAD_MIRROR", "https://mirror.invalid")
    requests = []

    def reject(request, **kwargs):
        requests.append(request.full_url)
        raise HTTPError(request.full_url, 404, "missing", {}, None)

    monkeypatch.setattr(runtime_download.urllib.request, "urlopen", reject)
    with pytest.raises(HTTPError):
        runtime_download.download_file(
            "https://official.invalid/file",
            tmp_path / "jdk.zip",
            mirror_path="jdk/file",
        )
    assert len(requests) == 2


def test_eclipse_mirror_keeps_full_repository_path(tmp_path, monkeypatch):
    monkeypatch.setenv("JOLINK_DOWNLOAD_MIRROR", runtime_download.JOLINK_MIRROR)
    requests = []

    def open_url(request, **kwargs):
        requests.append(request.full_url)
        return io.BytesIO(b"bundle")

    monkeypatch.setattr(runtime_download.urllib.request, "urlopen", open_url)
    suffix = "eclipse/updates/4.40/R-4.40-202606010713/plugins/core.jar"
    sha = JdtCandidate._download_product_artifact(
        "https://download.eclipse.org/" + suffix,
        tmp_path / "core.jar",
        artifact="core.jar",
        expected_sha256=hashlib.sha256(b"bundle").hexdigest(),
    )
    assert sha == hashlib.sha256(b"bundle").hexdigest()
    assert requests == [runtime_download.JOLINK_MIRROR + "/" + suffix]


@pytest.mark.parametrize(
    ("first_status", "second_status"), [(200, 200), (403, 200), (404, 503), (503, 404)]
)
@pytest.mark.parametrize(
    ("kind", "first", "second"),
    [("jre", "jolink", "tuna"), ("jdk", "tuna", "jolink"), ("eclipse", "tuna", "jolink")],
)
def test_real_http_cn_source_order(
    tmp_path, monkeypatch, caplog, fast_retries, first_status, second_status, kind, first, second
):
    statuses = {first: first_status, second: second_status}
    with download_server(tuna_status=statuses["tuna"], jolink_status=statuses["jolink"]) as (
        base,
        requests,
    ):
        monkeypatch.setenv("JOLINK_DOWNLOAD_MIRROR", "cn")
        monkeypatch.setattr(runtime_download, "TUNA_MIRROR", base + "/tuna")
        monkeypatch.setattr(runtime_download, "JOLINK_MIRROR", base + "/jolink")
        if kind in {"jdk", "jre"}:
            name = f"OpenJDK21U-{kind}_x64_windows_hotspot_21.0.12.1_1.zip"
            relative = f"{kind}/temurin-21.0.12.1+1/" + name
            tuna = f"/tuna/Adoptium/21/{kind}/x64/windows/" + name
        else:
            relative = "eclipse/updates/4.40/R-4.40-202606010713/plugins/core.jar"
            tuna = "/tuna/eclipse/" + relative
        destination = tmp_path / "artifact"
        sha = runtime_download.download_file(
            base + "/official", destination, mirror_path=relative
        )
        paths = {"tuna": tuna, "jolink": "/jolink/" + relative, "official": "/official"}
        expected = [paths[first]]
        if first_status == 503:
            expected.append(paths[first])
        if first_status != 200:
            expected.append(paths[second])
            assert f"fallback source={first}" in caplog.text and f"next={second}" in caplog.text
            if second_status == 503:
                expected.append(paths[second])
            if second_status != 200:
                expected.append(paths["official"])
                assert f"fallback source={second}" in caplog.text and "next=official" in caplog.text
        assert requests == expected
        assert sha == hashlib.sha256(b"pinned official bytes").hexdigest()


@pytest.mark.parametrize(
    ("platform", "arch", "system"),
    [
        ("Darwin-x86_64", "x64", "mac"),
        ("Darwin-arm64", "aarch64", "mac"),
        ("Linux-x86_64", "x64", "linux"),
        ("Linux-arm64", "aarch64", "linux"),
        ("Windows-x86_64", "x64", "windows"),
        ("Windows-arm64", "aarch64", "windows"),
    ],
)
def test_cn_runtime_paths_keep_pinned_filename(monkeypatch, platform, arch, system):
    lock = json.loads(
        (
            Path(__file__).resolve().parents[2]
            / "src/jolink_runtime/launch/worker-runtime.json"
        ).read_text()
    )
    name = lock["distributions"][platform]["filename"]
    official = lock["release_url"] + "/" + name
    relative = f"{lock['image_type']}/temurin-{lock['version']}/{name}"
    monkeypatch.setenv("JOLINK_DOWNLOAD_MIRROR", "cn")
    sources = runtime_download._download_sources(official, relative)
    assert sources == [
        ("jolink", runtime_download.JOLINK_MIRROR + "/" + relative),
        (
            "tuna",
            f"{runtime_download.TUNA_MIRROR}/Adoptium/{lock['version'].split('.')[0]}/{lock['image_type']}/{arch}/{system}/{name}",
        ),
        ("official", official),
    ]


def test_cn_all_sources_fail_once(tmp_path, monkeypatch):
    monkeypatch.setenv("JOLINK_DOWNLOAD_MIRROR", "cn")
    requests = []

    def reject(request, **kwargs):
        requests.append(request.full_url)
        raise HTTPError(request.full_url, 404, "missing", {}, None)

    monkeypatch.setattr(runtime_download.urllib.request, "urlopen", reject)
    with pytest.raises(HTTPError):
        runtime_download.download_file(
            "https://official.invalid/core.jar",
            tmp_path / "core.jar",
            mirror_path="eclipse/updates/core.jar",
        )
    assert len(requests) == 3 and len(set(requests)) == 3


def test_cn_does_not_redirect_unmapped_repository(monkeypatch):
    monkeypatch.setenv("JOLINK_DOWNLOAD_MIRROR", "cn")
    assert runtime_download._download_sources("https://custom.invalid/file", None) == [
        ("official", "https://custom.invalid/file")
    ]


def test_existing_size_limit_still_applies(tmp_path, monkeypatch):
    monkeypatch.setenv("JOLINK_DOWNLOAD_MIRROR", "")
    monkeypatch.setattr(
        runtime_download.urllib.request,
        "urlopen",
        lambda *a, **kw: io.BytesIO(b"too large"),
    )
    with pytest.raises(ValueError, match="download limit"):
        runtime_download.download_file(
            "https://official.invalid/file",
            tmp_path / "bundle.jar",
            mirror_path=None,
            max_bytes=2,
        )
