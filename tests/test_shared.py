"""Unit tests for stateless _shared primitives, namespace isolation, and hygiene gate."""

from __future__ import annotations

import ast
import asyncio
import importlib
import json
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated, Any, cast

import httpx
import pytest
from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    HTTPException,
    Request,
    WebSocket,
    WebSocketException,
)
from fastapi.testclient import TestClient
from pydantic import BaseModel, ValidationError
from reliaforge.auth import ManagementPrincipal
from reliaforge.events import EventBus
from reliaforge.plugins.context import PluginContext
from reliaforge.plugins.contract import PluginState
from reliaforge.services import ServiceContainer
from starlette.websockets import WebSocketDisconnect

from reliaforge_plugins._shared.audit import (
    AuditEntryView,
    AuditRecorderProtocol,
    AuditRecordInput,
)
from reliaforge_plugins._shared.guards import (
    ROLE_RANK,
    RoleName,
    enforce_minimum_role,
    has_minimum_role,
    require_admin,
    require_audit_recorder,
    require_minimum_role,
    require_operator,
    require_running,
    resolve_principal_role,
)
from reliaforge_plugins._shared.http import BoundedClient, build_async_client
from reliaforge_plugins._shared.intents import (
    IntentExpiredError,
    IntentMismatchError,
    IntentNotFoundError,
    IntentRejectedError,
    IntentStore,
    RiskLevel,
    canonical_payload_json,
)
from reliaforge_plugins._shared.models import (
    ActionExecuteResponse,
    ActionPreviewResponse,
    DeepLink,
)
from reliaforge_plugins._shared.sessions import (
    SessionCapacityError,
    SessionRegistry,
    SessionStats,
)
from reliaforge_plugins._shared.sse import format_sse_event, sse_response
from reliaforge_plugins._shared.targets import (
    TargetInfo,
    TargetNotFoundError,
    TargetRegistry,
    parse_targets_json,
)
from reliaforge_plugins._shared.terminal import (
    PingControlMessage,
    ResizeControlMessage,
    TerminalBinaryFrame,
    TerminalControlFrame,
    TerminalDisconnect,
    TerminalProtocolError,
    decode_ws_client_event,
    encode_error,
    encode_exit,
    encode_pong,
    parse_client_control_message,
)
from scripts import check_open_source_hygiene
from scripts.check_open_source_hygiene import scan_repository

REPO_ROOT = Path(__file__).resolve().parent.parent


class _DummyPayload(BaseModel):
    replicas: int
    namespace: str


class _FakeClock:
    def __init__(self, initial: float = 100.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _FakeRecorder:
    def __init__(self) -> None:
        self.entries: list[AuditEntryView] = []

    async def record(self, entry: AuditRecordInput) -> AuditEntryView:
        view = AuditEntryView(
            id=f"aud-{len(self.entries) + 1}",
            timestamp=datetime.now(UTC),
            plugin_id=entry.plugin_id,
            actor=entry.actor,
            action=entry.action,
            target=entry.target,
            risk=entry.risk,
            outcome=entry.outcome,
            reason=entry.reason,
            metadata=entry.metadata,
        )
        self.entries.append(view)
        return view

    async def query(
        self,
        *,
        plugin_id: str | None = None,
        actor: str | None = None,
        outcome: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[AuditEntryView]:
        filtered = [
            item
            for item in self.entries
            if (plugin_id is None or item.plugin_id == plugin_id)
            and (actor is None or item.actor == actor)
            and (outcome is None or item.outcome == outcome)
        ]
        return filtered[offset : offset + limit]


class _FakePlugin:
    def __init__(self, state: PluginState, context: PluginContext | None = None) -> None:
        self.state = state
        self.context = context


class _FakeWebSocket:
    def __init__(self, *, fail_on_close: bool = False) -> None:
        self.closed_calls: list[tuple[int, str | None]] = []
        self._fail_on_close = fail_on_close

    async def close(self, code: int = 1000, reason: str | None = None) -> None:
        self.closed_calls.append((code, reason))
        if self._fail_on_close:
            raise RuntimeError("already closed")


def test_namespace_packages_have_zero_imports_and_no_shared_singletons() -> None:
    root_init = REPO_ROOT / "src" / "reliaforge_plugins" / "__init__.py"
    plugins_init = REPO_ROOT / "src" / "reliaforge_plugins" / "plugins" / "__init__.py"

    for path in (root_init, plugins_init):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imports = [
            node for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))
        ]
        assert imports == []

    for mod in list(sys.modules):
        if mod.startswith("reliaforge_plugins.plugins."):
            sys.modules.pop(mod, None)
    importlib.import_module("reliaforge_plugins.plugins")
    loaded_subplugins = [m for m in sys.modules if m.startswith("reliaforge_plugins.plugins.")]
    assert loaded_subplugins == []

    shared_dir = REPO_ROOT / "src" / "reliaforge_plugins" / "_shared"
    for py_file in shared_dir.glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for stmt in tree.body:
            if isinstance(stmt, ast.Assign):
                assert not isinstance(stmt.value, ast.Call) or (
                    getattr(stmt.value.func, "id", None)
                    not in {"IntentStore", "SessionRegistry", "BoundedClient", "AsyncClient"}
                )


def test_intent_store_issue_consume_and_canonical_payload() -> None:
    clock = _FakeClock()
    store = IntentStore(ttl_seconds=60.0, clock=clock)

    intent = store.issue(
        actor="alice@example.com",
        plugin_id="kubernetes",
        action_id="scale",
        target="default/web",
        risk=RiskLevel.REVERSIBLE,
        payload={"namespace": "default", "replicas": 3},
    )
    assert len(store) == 1
    assert canonical_payload_json({"b": 2, "a": 1}) == '{"a":1,"b":2}'

    consumed = store.consume(
        intent.token,
        actor="alice@example.com",
        plugin_id="kubernetes",
        action_id="scale",
        target="default/web",
        payload=_DummyPayload(replicas=3, namespace="default"),
    )
    assert consumed.token == intent.token
    assert len(store) == 0

    with pytest.raises(IntentNotFoundError):
        store.consume(
            intent.token,
            actor="alice@example.com",
            plugin_id="kubernetes",
            action_id="scale",
            target="default/web",
            payload={"replicas": 3, "namespace": "default"},
        )


def test_intent_store_rejects_expiry_mismatch_and_destructive_actions() -> None:
    clock = _FakeClock()
    store = IntentStore(ttl_seconds=60.0, max_entries=2, clock=clock)

    with pytest.raises(IntentRejectedError):
        store.issue(
            actor="alice@example.com",
            plugin_id="proxmox",
            action_id="destroy_vm",
            target="101",
            risk=RiskLevel.DESTRUCTIVE,
        )

    destructive = store.issue(
        actor="alice@example.com",
        plugin_id="proxmox",
        action_id="destroy_vm",
        target="101",
        risk=RiskLevel.DESTRUCTIVE,
        allow_destructive=True,
    )
    with pytest.raises(IntentRejectedError):
        store.consume(
            destructive.token,
            actor="alice@example.com",
            plugin_id="proxmox",
            action_id="destroy_vm",
            target="101",
            allow_destructive=False,
        )

    expiring = store.issue(
        actor="alice@example.com",
        plugin_id="kubernetes",
        action_id="delete_pod",
        target="default/api-1",
        risk=RiskLevel.SENSITIVE,
    )
    clock.advance(60.0)
    with pytest.raises(IntentExpiredError):
        store.consume(
            expiring.token,
            actor="alice@example.com",
            plugin_id="kubernetes",
            action_id="delete_pod",
            target="default/api-1",
        )

    for field_override in (
        {"actor": "bob@example.com"},
        {"plugin_id": "proxmox"},
        {"action_id": "scale"},
        {"target": "default/other"},
        {"payload": {"replicas": 9}},
    ):
        issued = store.issue(
            actor="alice@example.com",
            plugin_id="kubernetes",
            action_id="restart",
            target="default/api",
            risk=RiskLevel.REVERSIBLE,
            payload={"replicas": 1},
        )
        kwargs: dict[str, Any] = {
            "actor": "alice@example.com",
            "plugin_id": "kubernetes",
            "action_id": "restart",
            "target": "default/api",
            "payload": {"replicas": 1},
        }
        kwargs.update(field_override)
        with pytest.raises(IntentMismatchError):
            store.consume(issued.token, **kwargs)
        with pytest.raises(IntentNotFoundError):
            store.consume(
                issued.token,
                actor="alice@example.com",
                plugin_id="kubernetes",
                action_id="restart",
                target="default/api",
                payload={"replicas": 1},
            )

    first = store.issue(
        actor="a",
        plugin_id="p",
        action_id="x",
        target="t1",
        risk=RiskLevel.SAFE,
    )
    second = store.issue(
        actor="a",
        plugin_id="p",
        action_id="x",
        target="t2",
        risk=RiskLevel.SAFE,
    )
    third = store.issue(
        actor="a",
        plugin_id="p",
        action_id="x",
        target="t3",
        risk=RiskLevel.SAFE,
    )
    assert len(store) == 2
    with pytest.raises(IntentNotFoundError):
        store.consume(first.token, actor="a", plugin_id="p", action_id="x", target="t1")
    store.clear()
    assert len(store) == 0
    assert second.token != third.token


def test_guards_require_running_and_fail_closed_audit() -> None:
    plugin = _FakePlugin(PluginState.STOPPED)
    app = FastAPI()
    router = APIRouter(dependencies=[Depends(require_running(plugin))])

    @router.get("/items")
    async def read_items() -> dict[str, str]:
        return {"ok": "yes"}

    @router.websocket("/ws")
    async def terminal_ws(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_text("connected")
        await websocket.close()

    app.include_router(router)

    with TestClient(app) as client:
        assert client.get("/items").status_code == 503
        with pytest.raises(WebSocketDisconnect) as exc_info, client.websocket_connect("/ws"):
            pass
        assert exc_info.value.code == 1013

        plugin.state = PluginState.RUNNING
        assert client.get("/items").json() == {"ok": "yes"}
        with client.websocket_connect("/ws") as ws:
            assert ws.receive_text() == "connected"

    assert require_audit_recorder(plugin, read_only=True) is None
    with pytest.raises(HTTPException) as exc:
        require_audit_recorder(plugin, read_only=False)
    assert exc.value.status_code == 503
    assert exc.value.detail == "audit_unavailable"

    services = ServiceContainer()
    events = EventBus(1.0)
    recorder = _FakeRecorder()
    assert isinstance(recorder, AuditRecorderProtocol)
    services.register("ops_audit.recorder", "ops_audit", recorder)
    consumer_ctx = PluginContext(
        "proxmox",
        services,
        events,
        dependencies=("ops_audit",),
    )
    plugin_with_ctx = _FakePlugin(PluginState.RUNNING, consumer_ctx)
    assert require_audit_recorder(plugin_with_ctx, read_only=False) is recorder

    services.unregister_provider("ops_audit")
    assert require_audit_recorder(plugin_with_ctx, read_only=True) is None
    with pytest.raises(HTTPException) as stopped_exc:
        require_audit_recorder(plugin_with_ctx, read_only=False)
    assert stopped_exc.value.detail == "audit_unavailable"


def test_audit_and_shared_models_validation() -> None:
    valid = AuditRecordInput(
        plugin_id="kubernetes",
        actor="alice@example.com",
        action="kubernetes.pod.delete",
        target="default/api-0",
        risk=RiskLevel.SENSITIVE,
        outcome="succeeded",
        metadata={"namespace": "default", "grace_seconds": 30},
    )
    assert valid.risk is RiskLevel.SENSITIVE

    with pytest.raises(ValidationError):
        AuditRecordInput(
            plugin_id="kubernetes",
            actor="alice@example.com",
            action="kubernetes.pod.delete",
            target="default/api-0",
            outcome="succeeded",
            metadata={"nested": {"api_key": "example-token-placeholder"}},
        )

    link = DeepLink(label="Console", label_zh="控制台", url="https://proxmox.example.com:8006")
    assert link.url == "https://proxmox.example.com:8006"
    with pytest.raises(ValidationError):
        DeepLink(label="Bad", url="javascript:alert(1)")

    preview = ActionPreviewResponse(
        intent_token="example-intent-token-placeholder",
        plugin_id="proxmox",
        action_id="reboot",
        target="101",
        risk=RiskLevel.REVERSIBLE,
        summary="Reboot LXC 101",
        expires_at=datetime.now(UTC),
    )
    execute = ActionExecuteResponse(
        plugin_id="proxmox",
        action_id="reboot",
        target="101",
        message="Reboot initiated",
        audit_id="aud-1",
    )
    assert preview.action_id == "reboot"
    assert execute.status == "completed"


async def test_session_registry_cap_idle_and_close_all() -> None:
    clock = _FakeClock()
    registry = SessionRegistry(max_sessions=2, idle_timeout_seconds=30.0, clock=clock)
    ws1 = _FakeWebSocket()
    ws2 = _FakeWebSocket(fail_on_close=True)
    ws3 = _FakeWebSocket()

    sid1 = registry.register(ws1, actor="alice", target="pod/a")
    sid2 = registry.register(ws2, actor="bob", target="pod/b")
    assert registry.active_count == 2
    assert len(registry.snapshot()) == 2

    with pytest.raises(SessionCapacityError):
        registry.register(ws3, actor="carol", target="pod/c")

    clock.advance(31.0)
    assert registry.is_idle_expired(sid1) is True
    registry.touch(sid1)
    assert registry.is_idle_expired(sid1) is False

    closed = await registry.close_all(code=1001, reason="Stopping")
    assert closed == 1
    assert ws1.closed_calls == [(1001, "Stopping")]
    assert ws2.closed_calls == [(1001, "Stopping")]
    assert registry.active_count == 0
    assert sid2 != sid1

    async with registry.track(ws3, actor="alice", target="lxc/101") as tracked_id:
        assert registry.active_count == 1
        assert tracked_id
    assert registry.active_count == 0


async def test_sse_response_heartbeats_and_disconnect_cancellation() -> None:
    assert (
        format_sse_event("line1\nline2", event="log", event_id="42", retry_ms=1000)
        == "id: 42\nevent: log\nretry: 1000\ndata: line1\ndata: line2\n\n"
    )

    upstream_closed = asyncio.Event()
    upstream_cancelled = asyncio.Event()
    allow_second_event = asyncio.Event()

    async def upstream_events() -> AsyncIterator[str]:
        try:
            yield "data: first\n\n"
            await allow_second_event.wait()
            yield "data: second\n\n"
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            upstream_cancelled.set()
            raise
        finally:
            upstream_closed.set()

    class _FakeRequest:
        def __init__(self) -> None:
            self.disconnected = False

        async def is_disconnected(self) -> bool:
            return self.disconnected

    fake_request = _FakeRequest()
    response = sse_response(
        fake_request,  # type: ignore[arg-type]
        upstream_events(),
        ping_interval=0.04,
        disconnect_poll_interval=0.02,
    )
    assert response.media_type == "text/event-stream"
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"

    received: list[str] = []
    stream_iter = aiter(response.body_iterator)
    first = await anext(stream_iter)
    assert isinstance(first, str)
    received.append(first)

    ping_chunk = await anext(stream_iter)
    assert ping_chunk == ": ping\n\n"

    allow_second_event.set()
    second = await anext(stream_iter)
    assert second == "data: second\n\n"

    # Wait for one ping so pending_next is actively blocked inside await asyncio.sleep(10).
    idle_ping = await anext(stream_iter)
    assert idle_ping == ": ping\n\n"

    fake_request.disconnected = True
    remaining = [chunk async for chunk in stream_iter]
    assert remaining == [] or all(chunk == ": ping\n\n" for chunk in remaining)
    await asyncio.wait_for(upstream_closed.wait(), timeout=1.0)
    assert upstream_cancelled.is_set()

    app = FastAPI()

    @app.get("/events")
    async def events_endpoint(request: Request) -> object:
        async def finite_events() -> AsyncIterator[str]:
            yield format_sse_event("hello")

        return sse_response(request, finite_events(), ping_interval=5.0)

    with TestClient(app) as client:
        res = client.get("/events")
        assert res.status_code == 200
        assert res.headers["cache-control"] == "no-cache"
        assert res.headers["x-accel-buffering"] == "no"
        assert "data: hello\n\n" in res.text


async def test_http_client_factory_and_bounded_concurrency(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        build_async_client("ftp://example.com")
    with pytest.raises(ValueError):
        build_async_client("https://example.com", timeout_seconds=0)
    with pytest.raises(ValueError):
        build_async_client("https://example.com", ca_bundle_path=tmp_path / "missing.crt")

    in_flight = 0
    peak_in_flight = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal in_flight, peak_in_flight
        in_flight += 1
        peak_in_flight = max(peak_in_flight, in_flight)
        await asyncio.sleep(0.02)
        in_flight -= 1
        return httpx.Response(200, json={"path": request.url.path})

    raw_client = build_async_client(
        "https://proxmox.example.com:8006/",
        timeout_seconds=5.0,
        verify_tls=False,
        headers={"Accept": "application/json"},
        transport=httpx.MockTransport(handler),
    )
    async with BoundedClient(raw_client, max_concurrency=2) as bounded:
        responses = await asyncio.gather(*(bounded.get(f"/nodes/{i}") for i in range(6)))
        assert len(responses) == 6
        assert all(resp.status_code == 200 for resp in responses)
        assert peak_in_flight <= 2
        async with bounded.stream("GET", "/stream") as streamed:
            assert streamed.status_code == 200


def test_terminal_codec_preserves_raw_binary_and_validates_control_frames() -> None:
    raw_non_utf8 = b"\xff\xfe\x80\x00\x1b[32mhello"
    decoded_bin = decode_ws_client_event({"type": "websocket.receive", "bytes": raw_non_utf8})
    assert isinstance(decoded_bin, TerminalBinaryFrame)
    assert decoded_bin.data == raw_non_utf8

    resize_msg = parse_client_control_message('{"type":"resize","cols":120,"rows":36}')
    assert resize_msg == ResizeControlMessage(cols=120, rows=36)

    ping_frame = decode_ws_client_event({"type": "websocket.receive", "text": '{"type":"ping"}'})
    assert ping_frame == TerminalControlFrame(message=PingControlMessage())

    disconnect_frame = decode_ws_client_event({"type": "websocket.disconnect", "code": 1001})
    assert disconnect_frame == TerminalDisconnect(code=1001)

    for invalid_payload in (
        "not-json",
        '{"type":"unknown"}',
        '{"type":"resize","cols":0,"rows":24}',
        '{"type":"resize","cols":80,"rows":24,"extra":true}',
    ):
        with pytest.raises(TerminalProtocolError):
            parse_client_control_message(invalid_payload)

    assert json.loads(encode_pong()) == {"type": "pong"}
    assert json.loads(encode_exit(0)) == {"type": "exit", "code": 0}
    assert json.loads(encode_error("session timed out")) == {
        "type": "error",
        "reason": "session timed out",
    }


def test_open_source_hygiene_scanner_and_clean_repo(tmp_path: Path) -> None:
    assert Path(check_open_source_hygiene.__file__).resolve().parent.parent == REPO_ROOT
    assert scan_repository(REPO_ROOT) == []

    private_ip = ".".join(("10", "20", "30", "40"))
    internal_host = ".".join(("svc", "cluster", "local"))
    legacy_brand = "op" + "po"
    fake_uuid_v4 = "-".join(("12345678", "1234", "4234", "8234", "1234567890ab"))
    secret_key = "api_" + "key"
    secret_val = "-".join(("sensitive", "secret", "value"))
    unsafe = tmp_path / "unsafe.txt"
    unsafe.write_text(
        "\n".join(
            (
                f"ip={private_ip}",
                f"host={internal_host}",
                f"brand={legacy_brand}",
                f"uid={fake_uuid_v4}",
                f'{secret_key} = "{secret_val}"',
            )
        ),
        encoding="utf-8",
    )
    (tmp_path / "state.sqlite3").write_text("placeholder", encoding="utf-8")

    findings = scan_repository(tmp_path)
    rules = {finding.rule for finding in findings}
    assert {
        "private_ipv4",
        "internal_domain",
        "legacy_brand",
        "document_identifier",
        "literal_secret",
        "risky_file",
    } <= rules

    safe_dir = tmp_path / "safe"
    safe_dir.mkdir()
    (safe_dir / "clean.txt").write_text(
        "\n".join(
            (
                "cluster=kubernetes.default.svc",
                "fixture=00000000-0000-0000-0000-000000000001",
                "owner=ops@example.com",
                'token="example-token-placeholder"',
            )
        ),
        encoding="utf-8",
    )
    assert scan_repository(safe_dir) == []


class _RolePrincipal(ManagementPrincipal):
    role: RoleName = "admin"


def test_rbac_role_resolution_and_enforcement() -> None:
    assert ROLE_RANK == {"viewer": 0, "operator": 1, "admin": 2}

    legacy = ManagementPrincipal(identity="legacy@example.com", source="proxy")
    none_role = SimpleNamespace(identity="none@example.com", role=None)
    viewer = SimpleNamespace(identity="v@example.com", role="viewer")
    operator = SimpleNamespace(identity="o@example.com", role="operator")
    admin = SimpleNamespace(identity="a@example.com", role="admin")
    unknown_str = SimpleNamespace(identity="u@example.com", role="superuser")
    non_str = SimpleNamespace(identity="n@example.com", role=42)

    assert resolve_principal_role(legacy) == "admin"
    assert resolve_principal_role(none_role) == "admin"
    assert resolve_principal_role(viewer) == "viewer"
    assert resolve_principal_role(operator) == "operator"
    assert resolve_principal_role(admin) == "admin"
    assert resolve_principal_role(unknown_str) == "viewer"
    assert resolve_principal_role(non_str) == "viewer"
    assert resolve_principal_role(None) == "viewer"

    expected_matrix: list[tuple[object, RoleName, bool]] = [
        (viewer, "viewer", True),
        (viewer, "operator", False),
        (viewer, "admin", False),
        (operator, "viewer", True),
        (operator, "operator", True),
        (operator, "admin", False),
        (admin, "admin", True),
        (legacy, "admin", True),
        (unknown_str, "viewer", True),
        (unknown_str, "operator", False),
    ]
    for principal, min_role, allowed in expected_matrix:
        assert has_minimum_role(principal, min_role) is allowed

    enforce_minimum_role(operator, "operator")
    with pytest.raises(HTTPException) as http_exc:
        enforce_minimum_role(viewer, "operator")
    assert http_exc.value.status_code == 403
    assert http_exc.value.detail == "Requires operator role"

    with pytest.raises(WebSocketException) as ws_exc:
        enforce_minimum_role(operator, "admin", is_websocket=True)
    assert ws_exc.value.code == 1008
    assert ws_exc.value.reason == "Requires admin role"


_REQUIRE_VIEWER = require_minimum_role("viewer")


def _make_test_principal(mode: str) -> ManagementPrincipal:
    if mode == "legacy":
        return ManagementPrincipal(
            identity="legacy@example.com",
            source="proxy",
        )
    if mode in {"viewer", "operator", "admin"}:
        return _RolePrincipal(
            identity=f"{mode}@example.com",
            source="proxy",
            role=cast(RoleName, mode),
        )
    return ManagementPrincipal.model_construct(
        identity=f"{mode}@example.com",
        source="proxy",
        role=cast(Any, mode),
    )


def _build_rbac_test_app() -> Any:
    app = FastAPI()

    @app.get("/viewer")
    async def viewer_route(
        principal: Annotated[ManagementPrincipal, Depends(_REQUIRE_VIEWER)],
    ) -> dict[str, str]:
        return {"identity": principal.identity}

    @app.post("/operate")
    async def operate_route(
        principal: Annotated[ManagementPrincipal, Depends(require_operator)],
    ) -> dict[str, str]:
        return {"identity": principal.identity}

    @app.post("/admin")
    async def admin_route(
        principal: Annotated[ManagementPrincipal, Depends(require_admin)],
    ) -> dict[str, str]:
        return {"identity": principal.identity}

    @app.websocket("/ws-op")
    async def ws_op(
        websocket: WebSocket,
        _: Annotated[ManagementPrincipal, Depends(require_operator)],
    ) -> None:
        await websocket.accept()
        await websocket.send_text("op-ok")
        await websocket.close()

    @app.websocket("/ws-admin")
    async def ws_admin(
        websocket: WebSocket,
        _: Annotated[ManagementPrincipal, Depends(require_admin)],
    ) -> None:
        await websocket.accept()
        await websocket.send_text("admin-ok")
        await websocket.close()

    async def middleware(scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] in {"http", "websocket"}:
            headers = dict(scope.get("headers", ()))
            mode = headers.get(b"x-test-principal", b"").decode()
            state = scope.setdefault("state", {})
            if mode:
                state["management_principal"] = _make_test_principal(mode)
        await app(scope, receive, send)

    return middleware


def test_rbac_fastapi_dependencies_http_and_websocket() -> None:
    wrapped_app = _build_rbac_test_app()

    def _ws_denied(client: TestClient, path: str, role: str) -> int:
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with client.websocket_connect(path, headers={"x-test-principal": role}):
                pass
        return exc_info.value.code

    with TestClient(wrapped_app) as client:
        assert client.get("/viewer").status_code == 401
        assert _ws_denied(client, "/ws-op", "") == 1008

        assert client.get("/viewer", headers={"x-test-principal": "viewer"}).status_code == 200
        assert client.post("/operate", headers={"x-test-principal": "viewer"}).status_code == 403
        assert client.post("/admin", headers={"x-test-principal": "viewer"}).status_code == 403
        assert _ws_denied(client, "/ws-op", "viewer") == 1008
        assert _ws_denied(client, "/ws-admin", "viewer") == 1008

        assert client.post("/operate", headers={"x-test-principal": "unknown"}).status_code == 403

        assert client.post("/operate", headers={"x-test-principal": "operator"}).status_code == 200
        assert client.post("/admin", headers={"x-test-principal": "operator"}).status_code == 403
        with client.websocket_connect("/ws-op", headers={"x-test-principal": "operator"}) as ws:
            assert ws.receive_text() == "op-ok"
        assert _ws_denied(client, "/ws-admin", "operator") == 1008

        for role in ("admin", "legacy"):
            assert client.post("/operate", headers={"x-test-principal": role}).status_code == 200
            assert client.post("/admin", headers={"x-test-principal": role}).status_code == 200
            with client.websocket_connect("/ws-admin", headers={"x-test-principal": role}) as ws:
                assert ws.receive_text() == "admin-ok"


class _TargetItem(BaseModel):
    id: str
    endpoint: str


class _TargetNoId(BaseModel):
    endpoint: str


def test_target_registry_defaults_resolution_and_status() -> None:
    registry: TargetRegistry[str] = TargetRegistry()
    assert registry.default_id is None
    assert len(registry) == 0
    assert registry.ids() == []
    assert registry.items() == []
    assert registry.list_targets() == []
    assert "prod-eu" not in registry
    assert 123 not in registry

    with pytest.raises(TargetNotFoundError):
        registry.resolve()
    with pytest.raises(TargetNotFoundError):
        registry.get("prod-eu")
    with pytest.raises(TargetNotFoundError):
        registry.set_status("prod-eu", "offline")

    first = registry.register("prod-eu", "client-eu", meta="eu-west")
    assert first == TargetInfo(
        id="prod-eu",
        label="prod-eu",
        status="healthy",
        meta="eu-west",
        is_default=True,
    )
    second = registry.register("us_east.1", "client-us", label="US East")
    assert second.is_default is False
    assert registry.default_id == "prod-eu"

    third = registry.register("staging", "client-stg", is_default=True, status="degraded")
    assert third.is_default is True
    assert registry.default_id == "staging"
    assert len(registry) == 3
    assert "prod-eu" in registry
    assert " staging " in registry
    assert registry.ids() == ["prod-eu", "us_east.1", "staging"]
    assert registry.items() == [
        ("prod-eu", "client-eu"),
        ("us_east.1", "client-us"),
        ("staging", "client-stg"),
    ]

    assert registry.resolve() == ("staging", "client-stg")
    assert registry.resolve("  ") == ("staging", "client-stg")
    assert registry.resolve(" prod-eu ") == ("prod-eu", "client-eu")
    assert registry.get() == "client-stg"
    assert registry.get("us_east.1") == "client-us"
    with pytest.raises(TargetNotFoundError):
        registry.resolve("unknown")

    registry.set_status("prod-eu", "degraded")
    targets_by_id = {info.id: info for info in registry.list_targets()}
    assert targets_by_id["prod-eu"].status == "degraded"
    assert targets_by_id["prod-eu"].meta == "eu-west"
    assert targets_by_id["prod-eu"].is_default is False
    assert targets_by_id["staging"].is_default is True

    registry.set_status("prod-eu", "offline", meta="timeout")
    assert registry.list_targets()[0].meta == "timeout"

    with pytest.raises(ValueError):
        registry.register("prod-eu", "dup")
    for bad_id in ("", "   ", "-leading", ".dot", "has space", "a" * 65):
        with pytest.raises(ValueError):
            registry.register(bad_id, "bad")
    with pytest.raises(ValidationError):
        registry.register("valid-id", "bad-label", label="   ")
    with pytest.raises(ValidationError):
        TargetInfo(id="ok", label="ok", extra_field="forbidden")  # type: ignore[call-arg]


def test_parse_targets_json_validation() -> None:
    assert parse_targets_json("", _TargetItem) == []
    assert parse_targets_json("   ", _TargetItem) == []
    assert parse_targets_json("[]", _TargetItem) == []

    parsed = parse_targets_json(
        '[{"id":"prod","endpoint":"https://prod.example.com"}]',
        _TargetItem,
    )
    assert parsed == [_TargetItem(id="prod", endpoint="https://prod.example.com")]

    no_id = parse_targets_json('[{"endpoint":"https://one.example.com"}]', _TargetNoId)
    assert no_id == [_TargetNoId(endpoint="https://one.example.com")]

    for invalid_json in ("{not-json", '{"id":"prod"}', "123"):
        with pytest.raises(ValueError):
            parse_targets_json(invalid_json, _TargetItem)

    with pytest.raises(ValueError):
        parse_targets_json('[{"id":"   ","endpoint":"https://a.example.com"}]', _TargetItem)
    with pytest.raises(ValueError):
        parse_targets_json(
            '[{"id":"a","endpoint":"https://1.example.com"},'
            '{"id":" a ","endpoint":"https://2.example.com"}]',
            _TargetItem,
        )
    with pytest.raises(ValidationError):
        parse_targets_json('[{"id":"a"}]', _TargetItem)


async def test_session_registry_stats_and_byte_counters() -> None:
    clock = _FakeClock(initial=100.0)
    registry = SessionRegistry(max_sessions=2, idle_timeout_seconds=30.0, clock=clock)
    ws1 = _FakeWebSocket()
    ws2 = _FakeWebSocket()

    assert registry.elapsed_seconds("missing") == 0.0
    assert registry.stats("missing") is None
    registry.record_bytes("missing", bytes_in=10, bytes_out=20)

    sid = registry.register(ws1, actor="alice", target="pod/a", session_id="sess-1")
    assert registry.elapsed_seconds(sid) == 0.0
    assert registry.stats(sid) == SessionStats(
        session_id="sess-1",
        duration_seconds=0.0,
        bytes_in=0,
        bytes_out=0,
    )

    registry.record_bytes(sid, bytes_in=128, bytes_out=256)
    registry.record_bytes(sid, bytes_in=-50, bytes_out=44)
    clock.advance(12.3456)
    assert registry.elapsed_seconds(sid) == pytest.approx(12.3456)
    assert registry.stats(sid) == SessionStats(
        session_id="sess-1",
        duration_seconds=12.346,
        bytes_in=128,
        bytes_out=300,
    )

    registry.unregister(sid)
    assert registry.elapsed_seconds(sid) == 0.0
    assert registry.stats(sid) is None

    re_sid = registry.register(ws1, actor="alice", target="pod/a", session_id="sess-1")
    assert registry.stats(re_sid) == SessionStats(
        session_id="sess-1",
        duration_seconds=0.0,
        bytes_in=0,
        bytes_out=0,
    )

    async with registry.track(ws2, actor="bob", target="pod/b") as tracked_id:
        registry.record_bytes(tracked_id, bytes_in=10, bytes_out=20)
        clock.advance(2.5)
        tracked_stats = registry.stats(tracked_id)
        assert tracked_stats is not None
        assert tracked_stats.duration_seconds == 2.5
        assert tracked_stats.bytes_in == 10
        assert tracked_stats.bytes_out == 20
    assert registry.stats(tracked_id) is None

    await registry.close_all()
    assert registry.stats(re_sid) is None
