import base64
import json
import socket
import threading
import urllib.error
import urllib.request

import pytest

import tempfile
from pathlib import Path

from scanix500.menubar.bridge import ScanBusyError, origin_allowed, route_scan_request, start_bridge_server
from scanix500.menubar.pairing import PairingStore
from scanix500.menubar.profiles import Profile
from scanix500.menubar.runner import ScanResult


@pytest.fixture
def unused_tcp_port() -> int:
    """A real free TCP port on 127.0.0.1, found by binding to port 0 and
    reading back what the OS assigned -- avoids hardcoding a port number
    that a previous test run's server might still be shutting down on."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# One paired browser for the whole module: scans need its token.
PAIRING = PairingStore(Path(tempfile.mkdtemp()) / "paired_browsers.json")
TOKEN = PAIRING.pair(PAIRING.open_window())


def _post(url: str, token: str | None = None, headers: dict | None = None) -> tuple[int, dict]:
    all_headers = {"Authorization": f"Bearer {token or TOKEN}", **(headers or {})}
    req = urllib.request.Request(url, method="POST", data=b"", headers=all_headers)
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


# The three boolean query params every /scan request needs -- a plain
# "everything off" baseline most tests start from and override pieces of.
DEFAULT_PARAMS = {"skip_blank_filter": "false", "skip_ocr": "false", "split_on_blank": "false"}


def _scan_url(base: str, **overrides: str) -> str:
    params = {**DEFAULT_PARAMS, **overrides}
    query = "&".join(f"{k}={v}" for k, v in params.items())
    return f"{base}/scan?{query}"


class FakeScanTrigger:
    """Test double for bridge.ScanTrigger -- records the profile it was
    called with and returns/raises whatever the test configures, with no
    real threading, rumps, or AppKit involved."""

    def __init__(self, result: ScanResult | None = None, raises: Exception | None = None):
        self.result = result
        self.raises = raises
        self.called_with: Profile | None = None

    def trigger(self, profile: Profile) -> ScanResult:
        self.called_with = profile
        if self.raises is not None:
            raise self.raises
        return self.result


def test_route_scan_request_missing_param_returns_400():
    trigger = FakeScanTrigger()

    status, body = route_scan_request("/tmp/scans", {"skip_blank_filter": "false", "skip_ocr": "false"}, trigger)

    assert status == 400
    assert "split_on_blank" in body["error"]
    assert trigger.called_with is None


def test_route_scan_request_invalid_param_value_returns_400():
    trigger = FakeScanTrigger()

    status, body = route_scan_request(
        "/tmp/scans",
        {"skip_blank_filter": "yes", "skip_ocr": "false", "split_on_blank": "false"},
        trigger,
    )

    assert status == 400
    assert "skip_blank_filter" in body["error"]
    assert trigger.called_with is None


def test_route_scan_request_busy_returns_409():
    trigger = FakeScanTrigger(raises=ScanBusyError())

    status, body = route_scan_request("/tmp/scans", DEFAULT_PARAMS, trigger)

    assert status == 409
    assert "already in progress" in body["error"]


def test_route_scan_request_success_returns_200_with_scan_result_shape(tmp_path):
    scan_file = tmp_path / "scan_1.pdf"
    scan_file.write_bytes(b"%PDF-1.4 fake pdf bytes")
    result = ScanResult(ok=True, partial=False, message=str(scan_file), output_paths=[str(scan_file)])
    trigger = FakeScanTrigger(result=result)

    status, body = route_scan_request(str(tmp_path), DEFAULT_PARAMS, trigger)

    assert status == 200
    assert body == {
        "ok": True,
        "partial": False,
        "message": str(scan_file),
        "output_paths": [str(scan_file)],
        "files": [
            {
                "filename": "scan_1.pdf",
                "content_base64": base64.b64encode(b"%PDF-1.4 fake pdf bytes").decode("ascii"),
            }
        ],
    }
    assert trigger.called_with == Profile(
        name="Dossiary Bridge Scan", destination=str(tmp_path),
        skip_blank_filter=False, skip_ocr=False, split_on_blank=False,
    )


def test_route_scan_request_builds_profile_from_params_not_a_lookup(tmp_path):
    # The whole point of this change: the ephemeral Profile's flags come
    # directly from the request, not from any stored profiles.json entry.
    trigger = FakeScanTrigger(result=ScanResult(True, False, "ok", []))

    route_scan_request(
        str(tmp_path),
        {"skip_blank_filter": "true", "skip_ocr": "true", "split_on_blank": "true"},
        trigger,
    )

    assert trigger.called_with == Profile(
        name="Dossiary Bridge Scan", destination=str(tmp_path),
        skip_blank_filter=True, skip_ocr=True, split_on_blank=True,
    )


def test_route_scan_request_unreadable_output_path_is_skipped_in_files():
    # A path in output_paths that can no longer be read (removed between
    # the scan finishing and this call, permissions, etc.) must not raise
    # -- it's just omitted from `files`. output_paths itself is
    # untouched, and the safety-net copy in the destination folder
    # remains the record of truth regardless.
    result = ScanResult(ok=True, partial=False, message="ok", output_paths=["/tmp/scans/does-not-exist.pdf"])
    trigger = FakeScanTrigger(result=result)

    status, body = route_scan_request("/tmp/scans", DEFAULT_PARAMS, trigger)

    assert status == 200
    assert body["output_paths"] == ["/tmp/scans/does-not-exist.pdf"]
    assert body["files"] == []


def test_route_scan_request_multi_file_result_encodes_every_file(tmp_path):
    scan_1 = tmp_path / "scan_1.pdf"
    scan_2 = tmp_path / "scan_2.pdf"
    scan_1.write_bytes(b"first document")
    scan_2.write_bytes(b"second document")
    result = ScanResult(ok=True, partial=False, message="2 documents", output_paths=[str(scan_1), str(scan_2)])
    trigger = FakeScanTrigger(result=result)

    status, body = route_scan_request(str(tmp_path), {**DEFAULT_PARAMS, "split_on_blank": "true"}, trigger)

    assert status == 200
    assert body["files"] == [
        {"filename": "scan_1.pdf", "content_base64": base64.b64encode(b"first document").decode("ascii")},
        {"filename": "scan_2.pdf", "content_base64": base64.b64encode(b"second document").decode("ascii")},
    ]


def test_route_scan_request_partial_result_still_returns_200():
    result = ScanResult(
        ok=False,
        partial=True,
        message="Multi-feed detected at sheet 3 — partial scan saved to /tmp/scans/scan_1.pdf",
        output_paths=["/tmp/scans/scan_1.pdf"],
    )
    trigger = FakeScanTrigger(result=result)

    status, body = route_scan_request("/tmp/scans", {**DEFAULT_PARAMS, "split_on_blank": "true"}, trigger)

    assert status == 200
    assert body["ok"] is False
    assert body["partial"] is True


def test_bridge_server_round_trip_delivers_file_bytes(tmp_path, unused_tcp_port):
    scan_file = tmp_path / "scan_1.pdf"
    scan_file.write_bytes(b"%PDF-1.4 fake pdf bytes")
    result = ScanResult(ok=True, partial=False, message=str(scan_file), output_paths=[str(scan_file)])
    trigger = FakeScanTrigger(result=result)
    server = start_bridge_server(lambda: str(tmp_path), trigger, PAIRING, port=unused_tcp_port)
    try:
        status, body = _post(_scan_url(f"http://127.0.0.1:{unused_tcp_port}"))
    finally:
        server.shutdown()

    assert status == 200
    assert body["files"] == [
        {
            "filename": "scan_1.pdf",
            "content_base64": base64.b64encode(b"%PDF-1.4 fake pdf bytes").decode("ascii"),
        }
    ]


def test_bridge_server_round_trip_success(unused_tcp_port):
    result = ScanResult(ok=True, partial=False, message="/tmp/scans/scan_1.pdf", output_paths=["/tmp/scans/scan_1.pdf"])
    trigger = FakeScanTrigger(result=result)
    server = start_bridge_server(lambda: "/tmp/scans", trigger, PAIRING, port=unused_tcp_port)
    try:
        status, body = _post(_scan_url(f"http://127.0.0.1:{unused_tcp_port}"))
    finally:
        server.shutdown()

    assert status == 200
    assert body["ok"] is True
    assert trigger.called_with == Profile(
        name="Dossiary Bridge Scan", destination="/tmp/scans",
        skip_blank_filter=False, skip_ocr=False, split_on_blank=False,
    )


def test_bridge_server_round_trip_missing_params_is_400(unused_tcp_port):
    server = start_bridge_server(lambda: "/tmp/scans", FakeScanTrigger(), PAIRING, port=unused_tcp_port)
    try:
        status, body = _post(f"http://127.0.0.1:{unused_tcp_port}/scan?skip_ocr=true")
    finally:
        server.shutdown()

    assert status == 400
    assert "skip_blank_filter" in body["error"]


def test_bridge_server_round_trip_old_profile_path_is_404(unused_tcp_port):
    # The old POST /scan/<profile-name> endpoint is removed entirely, not
    # kept alongside the new parameterized one -- a request to that old
    # path shape must 404, never resolve to anything. This is exactly the
    # path the currently-shipped Dossiary still calls as of this branch,
    # so a regression here would silently break that integration.
    server = start_bridge_server(lambda: "/tmp/scans", FakeScanTrigger(), PAIRING, port=unused_tcp_port)
    try:
        status, body = _post(f"http://127.0.0.1:{unused_tcp_port}/scan/Dossiary%20Scan")
    finally:
        server.shutdown()

    assert status == 404
    assert body["ok"] is False and body["message"]


def test_bridge_server_round_trip_busy_is_409(unused_tcp_port):
    trigger = FakeScanTrigger(raises=ScanBusyError())
    server = start_bridge_server(lambda: "/tmp/scans", trigger, PAIRING, port=unused_tcp_port)
    try:
        status, _ = _post(_scan_url(f"http://127.0.0.1:{unused_tcp_port}"))
    finally:
        server.shutdown()

    assert status == 409


def test_bridge_server_echoes_allowed_origin(unused_tcp_port):
    result = ScanResult(ok=True, partial=False, message="ok", output_paths=[])
    server = start_bridge_server(lambda: "/tmp/scans", FakeScanTrigger(result=result), PAIRING, port=unused_tcp_port)
    try:
        req = urllib.request.Request(_scan_url(f"http://127.0.0.1:{unused_tcp_port}"), method="POST", data=b"",
                                     headers={"Authorization": f"Bearer {TOKEN}", "Origin": "null"})
        with urllib.request.urlopen(req) as resp:
            assert resp.headers["Access-Control-Allow-Origin"] == "null"
            assert "Origin" in resp.headers["Vary"]
        # Without an Origin header there's nothing to echo.
        req = urllib.request.Request(_scan_url(f"http://127.0.0.1:{unused_tcp_port}"), method="POST", data=b"",
                                     headers={"Authorization": f"Bearer {TOKEN}"})
        with urllib.request.urlopen(req) as resp:
            assert resp.headers["Access-Control-Allow-Origin"] is None
    finally:
        server.shutdown()


def test_bridge_server_options_preflight_is_handled(unused_tcp_port):
    server = start_bridge_server(lambda: "/tmp/scans", FakeScanTrigger(), PAIRING, port=unused_tcp_port)
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{unused_tcp_port}/scan", method="OPTIONS", headers={
            "Origin": "null", "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Private-Network": "true"})
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 204
            assert resp.headers["Access-Control-Allow-Origin"] == "null"
            assert resp.headers["Access-Control-Allow-Headers"] == "Content-Type, Authorization"
            assert resp.headers["Access-Control-Allow-Private-Network"] == "true"
    finally:
        server.shutdown()


@pytest.mark.parametrize("origin", [None, "null", "http://localhost", "http://localhost:5173", "http://127.0.0.1:8833"])
def test_origin_allowed(origin):
    assert origin_allowed(origin)


@pytest.mark.parametrize("origin", ["https://evil.example", "http://localhost.evil.example", "https://localhost",
                                    "http://localhost:0", "http://localhost:65536", "http://user@localhost",
                                    "http://localhost/", "http://[::1", "HTTP://LOCALHOST"])
def test_origin_refused(origin):
    assert not origin_allowed(origin)


def test_other_origins_get_403_before_anything_else(unused_tcp_port):
    trigger = FakeScanTrigger(result=ScanResult(True, False, "ok", []))
    server = start_bridge_server(lambda: "/tmp/scans", trigger, PAIRING, port=unused_tcp_port)
    try:
        status, body = _post(_scan_url(f"http://127.0.0.1:{unused_tcp_port}"), headers={"Origin": "https://evil.example"})
        assert status == 403 and body["error"]
        assert trigger.called_with is None
        req = urllib.request.Request(f"http://127.0.0.1:{unused_tcp_port}/health", headers={"Origin": "https://evil.example"})
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(req)
        assert err.value.code == 403
        assert err.value.headers["Access-Control-Allow-Origin"] is None
    finally:
        server.shutdown()


def test_scan_without_a_valid_token_is_401(unused_tcp_port):
    trigger = FakeScanTrigger(result=ScanResult(True, False, "ok", []))
    server = start_bridge_server(lambda: "/tmp/scans", trigger, PAIRING, port=unused_tcp_port)
    try:
        url = _scan_url(f"http://127.0.0.1:{unused_tcp_port}")
        for headers in [{}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic abc"}]:
            req = urllib.request.Request(url, method="POST", data=b"", headers=headers)
            with pytest.raises(urllib.error.HTTPError) as err:
                urllib.request.urlopen(req)
            assert err.value.code == 401
            assert "Pair a Browser" in json.loads(err.value.read())["error"]
        assert trigger.called_with is None
    finally:
        server.shutdown()


def _post_json(url: str, body) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, method="POST", data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_pairing_round_trip(tmp_path, unused_tcp_port):
    pairing = PairingStore(tmp_path / "paired.json")
    result = ScanResult(ok=True, partial=False, message="ok", output_paths=[])
    server = start_bridge_server(lambda: "/tmp/scans", FakeScanTrigger(result=result), pairing, port=unused_tcp_port)
    base = f"http://127.0.0.1:{unused_tcp_port}"
    try:
        # No window open yet.
        status, body = _post_json(f"{base}/pair", {"code": "123456"})
        assert status == 403 and "Pair a Browser" in body["error"]
        code = pairing.open_window()
        status, _ = _post_json(f"{base}/pair", {"code": "000000" if code != "000000" else "111111"})
        assert status == 403
        assert _post_json(f"{base}/pair", [])[0] == 400
        assert _post_json(f"{base}/pair", {"code": 123456})[0] == 400
        status, body = _post_json(f"{base}/pair", {"code": code})
        assert status == 200 and body["ok"] is True
        token = body["token"]
        # /health reports whether the sent token is paired.
        with urllib.request.urlopen(f"{base}/health") as resp:
            health = json.loads(resp.read())
            assert health["service"] == "scanix500-bridge" and health["paired"] is False
        req = urllib.request.Request(f"{base}/health", headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req) as resp:
            assert json.loads(resp.read())["paired"] is True
        assert _post(_scan_url(base), token=token)[0] == 200
        pairing.forget_all()
        status, _ = _post(_scan_url(base), token=token)
        assert status == 401
    finally:
        server.shutdown()


def test_bridge_server_reads_destination_live_not_a_snapshot(unused_tcp_port):
    # get_destination is called fresh on every request, not captured once
    # at start_bridge_server() time -- proves a destination changed via
    # the new "Set Bridge Scan Folder..." menu item while the bridge is
    # already running is picked up immediately.
    destination_box = ["/tmp/scans-old"]
    trigger = FakeScanTrigger(result=ScanResult(True, False, "ok", []))
    server = start_bridge_server(lambda: destination_box[0], trigger, PAIRING, port=unused_tcp_port)
    try:
        _post(_scan_url(f"http://127.0.0.1:{unused_tcp_port}"))
        assert trigger.called_with.destination == "/tmp/scans-old"
        destination_box[0] = "/tmp/scans-new"
        _post(_scan_url(f"http://127.0.0.1:{unused_tcp_port}"))
        assert trigger.called_with.destination == "/tmp/scans-new"
    finally:
        server.shutdown()


def test_bridge_server_health_endpoint_returns_200(unused_tcp_port):
    trigger = FakeScanTrigger()
    server = start_bridge_server(lambda: "/tmp/scans", trigger, PAIRING, port=unused_tcp_port)
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{unused_tcp_port}/health", method="GET",
                                     headers={"Origin": "null"})
        with urllib.request.urlopen(req) as resp:
            status = resp.status
            body = json.loads(resp.read())
            headers = resp.headers
    finally:
        server.shutdown()

    assert status == 200
    assert body["service"] == "scanix500-bridge" and body["paired"] is False and body["protocol"] == 2
    assert headers["Access-Control-Allow-Origin"] == "null"
    assert trigger.called_with is None


def test_bridge_server_get_on_a_post_endpoint_is_405(unused_tcp_port):
    server = start_bridge_server(lambda: "/tmp/scans", FakeScanTrigger(), PAIRING, port=unused_tcp_port)
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{unused_tcp_port}/scan", method="GET")
        try:
            with urllib.request.urlopen(req) as resp:
                status = resp.status
                body = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            status = e.code
            body = json.loads(e.read())
    finally:
        server.shutdown()

    assert status == 405  # GET /scan: the endpoint exists but only answers POST
    assert body["ok"] is False


def test_bridge_server_options_preflight_advertises_get(unused_tcp_port):
    server = start_bridge_server(lambda: "/tmp/scans", FakeScanTrigger(), PAIRING, port=unused_tcp_port)
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{unused_tcp_port}/health", method="OPTIONS")
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 204
            assert "GET" in resp.headers["Access-Control-Allow-Methods"]
    finally:
        server.shutdown()


def test_bridge_server_unhandled_method_still_has_cors_header(unused_tcp_port):
    # GET is explicitly handled by do_GET (see /health and its 404
    # fallback above) -- use PUT here instead, a method this bridge
    # genuinely never implements, to keep testing
    # BaseHTTPRequestHandler's own unhandled-method fallback (the
    # send_error override above), not do_GET's own routing.
    server = start_bridge_server(lambda: "/tmp/scans", FakeScanTrigger(), PAIRING, port=unused_tcp_port)
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{unused_tcp_port}/scan", method="PUT",
                                     headers={"Origin": "http://localhost:8833"})
        try:
            with urllib.request.urlopen(req) as resp:
                status = resp.status
                headers = resp.headers
        except urllib.error.HTTPError as e:
            status = e.code
            headers = e.headers
    finally:
        server.shutdown()

    assert status == 405  # the protocol answers a wrong method with 405, not stdlib's 501
    assert headers["Access-Control-Allow-Origin"] == "http://localhost:8833"


def _request(base, method, path, body=None, token=TOKEN, headers=None):
    all_headers = dict(headers or {})
    if token:
        all_headers["Authorization"] = f"Bearer {token}"
    data = None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
    req = urllib.request.Request(base + path, method=method, data=data, headers=all_headers)
    try:
        with urllib.request.urlopen(req) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None), dict(resp.headers)
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, (json.loads(raw) if raw else None), dict(e.headers)


@pytest.fixture
def v2_server(unused_tcp_port, tmp_path):
    trigger = FakeScanTrigger(result=ScanResult(ok=True, partial=False, message="No pages scanned.", output_paths=[]))
    server = start_bridge_server(lambda: str(tmp_path), trigger, PAIRING, port=unused_tcp_port)
    yield f"http://127.0.0.1:{unused_tcp_port}", trigger
    server.shutdown()
    server.server_close()


def test_health_is_version_2_and_keeps_the_service_name(v2_server):
    base, _ = v2_server
    status, body, headers = _request(base, "GET", "/health")
    assert status == 200
    assert body == {"ok": True, "helper": "scanix500", "version": "0.14.0", "protocol": 2,
                    "paired": True, "service": "scanix500-bridge"}
    assert headers["Content-Type"].startswith("application/json")


def test_scanners_lists_the_ix500(v2_server):
    base, _ = v2_server
    status, body, _ = _request(base, "GET", "/scanners")
    assert status == 200 and [s["id"] for s in body["scanners"]] == ["sane:ix500"]


def test_scanners_needs_a_token(v2_server):
    base, _ = v2_server
    status, body, _ = _request(base, "GET", "/scanners", token=None)
    assert status == 401 and body["ok"] is False and body["message"]


def test_v2_scan_runs_the_profile_from_the_settings(v2_server):
    base, trigger = v2_server
    status, body, _ = _request(base, "POST", "/scan", {"scanner": "sane:ix500", "duplex": True,
                                                     "colorMode": "gray", "resolution": 600,
                                                     "extras": {"splitOnBlank": True}})
    assert (status, body["message"]) == (500, "No paper in the feeder.")
    p = trigger.called_with
    assert (p.duplex, p.color_mode, p.resolution, p.split_on_blank, p.keep_blank_pages, p.skip_ocr) == (
        True, "gray", 600, True, True, False)


def test_v2_scan_busy_is_409(unused_tcp_port):
    server = start_bridge_server(lambda: "/tmp", FakeScanTrigger(raises=ScanBusyError()), PAIRING, port=unused_tcp_port)
    try:
        status, body, _ = _request(f"http://127.0.0.1:{unused_tcp_port}", "POST", "/scan", {"scanner": "sane:ix500"})
        assert status == 409 and body["ok"] is False
    finally:
        server.shutdown(); server.server_close()


@pytest.mark.parametrize("method, path, allow", [
    ("GET", "/scan", "POST, OPTIONS"), ("POST", "/health", "GET, OPTIONS"),
    ("PUT", "/pair", "POST, OPTIONS"), ("DELETE", "/scanners", "GET, OPTIONS"),
])
def test_wrong_method_is_405_with_allow(v2_server, method, path, allow):
    base, _ = v2_server
    status, body, headers = _request(base, method, path, body=b"{}" if method != "GET" else None, token=None)
    assert status == 405 and headers["Allow"] == allow and body["ok"] is False


def test_unknown_path_is_404_for_any_method(v2_server):
    base, _ = v2_server
    for method in ("GET", "POST", "DELETE"):
        status, body, _ = _request(base, method, "/nope", body=b"{}" if method == "POST" else None)
        assert status == 404 and body["ok"] is False


def test_v2_bad_bodies_are_400(v2_server):
    base, _ = v2_server
    for raw in (b"", b"not json", b"[]", b"null"):
        status, body, _ = _request(base, "POST", "/scan", raw)
        assert status == 400 and body["ok"] is False


def test_pair_validates_client(unused_tcp_port, tmp_path):
    store = PairingStore(tmp_path / "p.json")
    server = start_bridge_server(lambda: "/tmp", FakeScanTrigger(), store, port=unused_tcp_port)
    base = f"http://127.0.0.1:{unused_tcp_port}"
    try:
        code = store.open_window()
        assert _request(base, "POST", "/pair", {"code": code, "client": 5}, token=None)[0] == 400
        assert _request(base, "POST", "/pair", {"code": code, "client": "x" * 201}, token=None)[0] == 400
        status, body, _ = _request(base, "POST", "/pair", {"code": code, "client": "Chrome"}, token=None)
        assert status == 200 and body["ok"] is True and store.is_valid(body["token"])
        status, body, _ = _request(base, "POST", "/pair", {"code": "000000"}, token=None)
        assert status == 403 and body["ok"] is False and body["error"] == body["message"]
    finally:
        server.shutdown(); server.server_close()


def test_version_1_request_still_works(v2_server, tmp_path):
    base, trigger = v2_server
    status, body = _post(_scan_url(base))
    assert status == 200 and "output_paths" in body and trigger.called_with.name == "Dossiary Bridge Scan"


@pytest.fixture
def ocr_server(unused_tcp_port, tmp_path):
    from pypdf import PdfWriter

    from scanix500.menubar.bridge import RealBackend
    from scanix500.menubar.ocr_jobs import OcrJobQueue
    pdf = tmp_path / "scan_2026-10-11_120000.pdf"
    w = PdfWriter()
    w.add_blank_page(100, 100)
    w.write(str(pdf))
    trigger = FakeScanTrigger(result=ScanResult(ok=True, partial=False, message="x", output_paths=[str(pdf)]))

    def fake_ocr(src, dst, languages):
        Path(dst).write_bytes(Path(src).read_bytes() + b"%SEARCHABLE")

    queue = OcrJobQueue(tmp_path / "jobs", ocr=fake_ocr)
    backend = RealBackend(lambda: str(tmp_path), trigger, ocr_jobs=queue)
    server = start_bridge_server(lambda: str(tmp_path), trigger, PAIRING, port=unused_tcp_port, backend=backend)
    yield f"http://127.0.0.1:{unused_tcp_port}", trigger, queue, pdf
    server.shutdown()
    server.server_close()


def test_ocr_scan_answers_with_jobs_and_skips_ocr(ocr_server, monkeypatch):
    monkeypatch.setattr("scanix500.menubar.bridge.installed_ocr_languages", lambda: ["deu", "eng", "fra"])
    base, trigger, queue, pdf = ocr_server
    status, body, _ = _request(base, "POST", "/scan", {"scanner": "sane:ix500", "ocr": True, "ocrLanguages": ["fra"]})
    assert status == 200 and trigger.called_with.skip_ocr is True
    job = body["files"][0]["ocrJob"]
    assert _request(base, "GET", f"/ocr/{job}")[0] == 202
    queue.run_next()
    status, body, _ = _request(base, "GET", f"/ocr/{job}")
    assert status == 200 and len(body["files"]) == 1 and body["files"][0]["name"] == pdf.name
    assert pdf.read_bytes().endswith(b"%SEARCHABLE")  # the safety-net copy was replaced
    assert _request(base, "GET", f"/ocr/{job}")[0] == 404


def test_scan_without_ocr_has_no_jobs(ocr_server):
    base, trigger, _, _ = ocr_server
    status, body, _ = _request(base, "POST", "/scan", {"scanner": "sane:ix500"})
    assert status == 200 and "ocrJob" not in body["files"][0] and trigger.called_with.skip_ocr is False


def test_ocr_routes(ocr_server):
    base, *_ = ocr_server
    assert _request(base, "GET", "/ocr/" + "x" * 30, token=None)[0] == 401
    status, _, headers = _request(base, "POST", "/ocr/" + "x" * 30, body=b"{}", token=None)
    assert status == 405 and headers["Allow"] == "GET, OPTIONS"
    assert _request(base, "GET", "/ocr/")[0] == 404
    assert _request(base, "GET", "/ocr")[0] == 404
    assert _request(base, "GET", "/ocr/" + "x" * 30)[0] == 404
    assert _request(base, "GET", "/ocr/..%2F..%2Fetc")[0] == 404


def test_backend_without_ocr_does_not_offer_it(tmp_path):
    from scanix500.menubar.bridge import RealBackend
    backend = RealBackend(lambda: str(tmp_path), FakeScanTrigger(), ocr_jobs=False)
    assert "ocr" not in backend.scanners()[0]
    with pytest.raises(Exception) as info:
        from scanix500.menubar.protocol_v2 import validate
        validate({"scanner": "sane:ix500", "ocr": True}, backend.scanners())
    assert info.value.status == 422
    assert backend.ocr_job("x" * 30)[0] == 404


def test_scan_survives_a_failing_ocr_submit(ocr_server, monkeypatch):
    base, _, queue, _ = ocr_server

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(queue, "submit", boom)
    status, body, _ = _request(base, "POST", "/scan", {"scanner": "sane:ix500", "ocr": True})
    assert status == 200 and "ocrJob" not in body["files"][0] and len(body["files"]) == 1


def test_offered_ocr_languages_are_the_installed_ones(tmp_path, monkeypatch):
    from scanix500.menubar.bridge import RealBackend
    monkeypatch.setattr("scanix500.menubar.bridge.installed_ocr_languages", lambda: ["eng", "deu", "osd"])
    backend = RealBackend(lambda: str(tmp_path), FakeScanTrigger(), ocr_jobs=False)
    assert RealBackend(lambda: str(tmp_path), FakeScanTrigger()).scanners()[0]["ocr"]["languages"] == ["deu", "eng"]
    monkeypatch.setattr("scanix500.menubar.bridge.installed_ocr_languages", lambda: None)
    assert "fra" in RealBackend(lambda: str(tmp_path), FakeScanTrigger()).scanners()[0]["ocr"]["languages"]


BOTH = {(0x04C5, 0x132B), (0x04A9, 0x1901)}
ONLY_8800F = {(0x04A9, 0x1901)}


def test_scanners_lists_what_is_plugged_in(v2_server, monkeypatch):
    base, _ = v2_server
    for ids, expected in [(BOTH, ["sane:ix500", "sane:canoscan-8800f"]), (ONLY_8800F, ["sane:canoscan-8800f"]), (set(), [])]:
        monkeypatch.setattr("scanix500.scanners.usb_ids", lambda ids=ids: ids)
        status, body, _ = _request(base, "GET", "/scanners")
        assert status == 200 and [s["id"] for s in body["scanners"]] == expected


def test_scan_on_the_8800f_runs_a_profile_for_it(v2_server, monkeypatch):
    base, trigger = v2_server
    monkeypatch.setattr("scanix500.scanners.usb_ids", lambda: BOTH)
    _request(base, "POST", "/scan", {"scanner": "sane:canoscan-8800f", "colorMode": "gray", "resolution": 150})
    p = trigger.called_with
    assert (p.scanner, p.duplex, p.color_mode, p.resolution) == ("sane:canoscan-8800f", False, "gray", 150)


def test_8800f_refuses_feeder_extras_and_duplex(v2_server, monkeypatch):
    base, _ = v2_server
    monkeypatch.setattr("scanix500.scanners.usb_ids", lambda: BOTH)
    status, body, _ = _request(base, "POST", "/scan", {"scanner": "sane:canoscan-8800f", "extras": {"splitOnBlank": True}})
    assert status == 422
    status, body, _ = _request(base, "POST", "/scan", {"scanner": "sane:canoscan-8800f", "duplex": True})
    assert status == 422
    status, body, _ = _request(base, "POST", "/scan", {"scanner": "sane:canoscan-8800f", "source": "feeder"})
    assert status == 422


def test_scan_on_an_unplugged_known_scanner_is_503(v2_server):
    base, trigger = v2_server  # only the iX500 is attached (conftest)
    status, body, _ = _request(base, "POST", "/scan", {"scanner": "sane:canoscan-8800f"})
    assert status == 503 and body["message"].startswith("The Canon CanoScan 8800F isn't connected")
    assert body["error"] == body["message"] and trigger.called_with is None


def test_unplugged_known_scanner_is_still_validated_first(v2_server):
    base, _ = v2_server
    status, _, _ = _request(base, "POST", "/scan", {"scanner": "sane:canoscan-8800f", "resolution": 4800})
    assert status == 422
    status, _, _ = _request(base, "POST", "/scan", {"scanner": "sane:canoscan-8800f", "duplex": "yes"})
    assert status == 400


def test_scan_on_an_unknown_scanner_is_still_404(v2_server):
    base, _ = v2_server
    status, _, _ = _request(base, "POST", "/scan", {"scanner": "sane:nope"})
    assert status == 404


def test_scanners_lists_the_8800fs_formats_and_areas(v2_server, monkeypatch):
    base, _ = v2_server
    monkeypatch.setattr("scanix500.scanners.usb_ids", lambda: BOTH)
    _, body, _ = _request(base, "GET", "/scanners")
    ix500, canoscan = body["scanners"]
    assert "formats" not in ix500 and "areas" not in ix500
    assert canoscan["formats"] == ["pdf", "jpeg", "png"]
    assert canoscan["areas"] == ["a4", "a5", "a6", "10x15", "13x18"]
    assert canoscan["resolutions"] == [150, 300, 600, 1200]


def test_a_photo_scan_runs_a_profile_with_its_format_and_area(v2_server, monkeypatch):
    base, trigger = v2_server
    monkeypatch.setattr("scanix500.scanners.usb_ids", lambda: BOTH)
    _request(base, "POST", "/scan", {"scanner": "sane:canoscan-8800f", "format": "jpeg", "area": "10x15",
                                     "resolution": 1200})
    p = trigger.called_with
    assert (p.scanner, p.format, p.area, p.resolution) == ("sane:canoscan-8800f", "jpeg", "10x15", 1200)


def test_the_bridge_refuses_what_the_protocol_refuses(v2_server, monkeypatch):
    base, trigger = v2_server
    monkeypatch.setattr("scanix500.scanners.usb_ids", lambda: BOTH)
    for body in ({"format": "jpeg", "colorMode": "bw"}, {"format": "png", "ocr": True},
                 {"area": "a4", "resolution": 1200}, {"format": "tiff"}):
        status, response, _ = _request(base, "POST", "/scan", {"scanner": "sane:canoscan-8800f", **body})
        assert status == 422 and response["message"] == response["error"], body
    status, _, _ = _request(base, "POST", "/scan", {"scanner": "sane:ix500", "format": "jpeg"})
    assert status == 422
    assert trigger.called_with is None
