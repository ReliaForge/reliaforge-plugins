"""Argo CD HTTP client integration, polling, and guarded action orchestration."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import difflib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx
import yaml
from fastapi import HTTPException, status
from pydantic import JsonValue
from reliaforge.plugins.contract import HealthStatus, PluginHealth

from reliaforge_plugins._shared import http as shared_http
from reliaforge_plugins._shared.audit import AuditRecorderProtocol, AuditRecordInput
from reliaforge_plugins._shared.guards import require_audit_recorder
from reliaforge_plugins._shared.http import BoundedClient
from reliaforge_plugins._shared.intents import (
    IntentExpiredError,
    IntentMismatchError,
    IntentNotFoundError,
    IntentRejectedError,
    IntentStore,
    RiskLevel,
)

from .models import (
    ArgoAction,
    ArgoActionExecuteResponse,
    ArgoActionPreviewResponse,
    ArgoApplication,
    ArgoApplicationDetailResponse,
    ArgoApplicationDiffResponse,
    ArgoApplicationsResponse,
    ArgoResource,
    ArgoResourceDiff,
    ArgoRevisionHistoryItem,
)
from .settings import GitOpsArgoCdSettings

_APP_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_BASE_ACTIONS: tuple[ArgoAction, ...] = ("refresh", "hard_refresh", "sync")
_ALL_WRITABLE_ACTIONS: tuple[ArgoAction, ...] = ("refresh", "hard_refresh", "sync", "rollback")
_SECRET_LAST_APPLIED_ANNOTATION = "kubectl.kubernetes.io/last-applied-configuration"
_ROLLBACK_BLOCKED_REASON = (
    "Rollback is blocked while automated sync or self-heal is enabled; "
    "disable auto-sync or revert in Git."
)
_REDACTED_VALUE = "<redacted>"
_REDACTED_LIVE = "<redacted (live)>"
_REDACTED_DESIRED = "<redacted (desired)>"
_STATELESS_RESOURCE_KINDS: frozenset[str] = frozenset(
    {
        "configmap",
        "namespace",
        "networkpolicy",
        "secret",
        "serviceaccount",
        "role",
        "clusterrole",
        "rolebinding",
        "clusterrolebinding",
        "limitrange",
        "resourcequota",
        "poddisruptionbudget",
        "endpoints",
        "endpointslice",
    }
)
_HEALTH_PRIORITY: dict[str, int] = {
    "degraded": 0,
    "missing": 1,
    "progressing": 3,
    "unknown": 4,
    "suspended": 5,
    "healthy": 6,
}


@dataclass(frozen=True)
class _ParsedApplication:
    app: ArgoApplication
    resources: list[ArgoResource]
    meta_namespace: str
    auto_sync: bool
    rollback_blocked_reason: str | None
    history: list[ArgoRevisionHistoryItem]


@dataclass
class _ResourceNodeDraft:
    index: int
    key: str
    group: str
    kind: str
    namespace: str
    name: str
    uid: str
    status: str
    health: str
    health_message: str
    raw_parent_refs: list[dict[str, Any]]
    parent_key: str | None = None
    parent_refs: list[str] | None = None


class ArgoCdServiceError(Exception):
    """Domain error mapped cleanly by the router."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _validate_app_name(name: str) -> str:
    cleaned = name.strip()
    if _APP_NAME_PATTERN.fullmatch(cleaned) is None:
        raise ArgoCdServiceError(status.HTTP_400_BAD_REQUEST, "Invalid Argo CD application name")
    return cleaned


def _as_dict(value: object) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _is_stateless_kind(kind: str) -> bool:
    return kind.strip().lower() in _STATELESS_RESOURCE_KINDS


def _resource_priority(sync_status: str, health_status: str) -> int:
    health_norm = health_status.strip().lower()
    sync_norm = sync_status.strip().lower()
    health_rank = _HEALTH_PRIORITY.get(health_norm, 6 if not health_norm else 4)
    if sync_norm == "outofsync":
        return min(health_rank, 2)
    return health_rank


def _resolve_resource_health(
    kind: str,
    health_block: Mapping[str, Any],
    *,
    fallback_health: str = "",
    fallback_message: str = "",
) -> tuple[str, str]:
    raw_status = str(health_block.get("status") or "").strip()
    raw_message = str(health_block.get("message") or "").strip()
    message = raw_message or fallback_message
    status_val = raw_status or fallback_health
    if not status_val:
        return ("" if _is_stateless_kind(kind) else "Unknown"), message
    return status_val, message


def _parse_resources(raw_resources: object) -> list[ArgoResource]:
    if not isinstance(raw_resources, list):
        return []
    parsed: list[ArgoResource] = []
    for item in raw_resources:
        entry = _as_dict(item)
        kind = str(entry.get("kind") or "Resource")
        health_block = _as_dict(entry.get("health"))
        health, health_message = _resolve_resource_health(kind, health_block)
        parsed.append(
            ArgoResource(
                kind=kind,
                namespace=str(entry.get("namespace") or ""),
                name=str(entry.get("name") or ""),
                status=str(entry.get("status") or "Unknown"),
                health=health,
                health_message=health_message,
                uid=str(entry.get("uid") or "").strip(),
            )
        )
    parsed.sort(key=lambda res: _resource_priority(res.status, res.health))
    return parsed


def _parse_node_drafts(
    raw_nodes: list[dict[str, Any]],
    fallback_by_kns: Mapping[tuple[str, str, str], ArgoResource],
) -> tuple[
    list[_ResourceNodeDraft],
    dict[str, _ResourceNodeDraft],
    dict[str, str],
    dict[tuple[str, str, str, str], str],
    dict[tuple[str, str, str], str],
]:
    drafts: list[_ResourceNodeDraft] = []
    by_key: dict[str, _ResourceNodeDraft] = {}
    uid_to_key: dict[str, str] = {}
    gkns_to_key: dict[tuple[str, str, str, str], str] = {}
    kns_to_key: dict[tuple[str, str, str], str] = {}

    for idx, entry in enumerate(raw_nodes):
        kind = str(entry.get("kind") or "Resource")
        group = str(entry.get("group") or "").strip()
        namespace = str(entry.get("namespace") or "")
        name = str(entry.get("name") or "")
        uid = str(entry.get("uid") or "").strip()
        matched = fallback_by_kns.get((kind, namespace, name))
        raw_status = str(entry.get("status") or "").strip()
        status_val = raw_status or (matched.status if matched is not None else "")
        health, health_message = _resolve_resource_health(
            kind,
            _as_dict(entry.get("health")),
            fallback_health=matched.health if matched is not None else "",
            fallback_message=matched.health_message if matched is not None else "",
        )
        raw_refs = entry.get("parentRefs")
        parent_dicts = (
            [dict(ref) for ref in raw_refs if isinstance(ref, Mapping)]
            if isinstance(raw_refs, list)
            else []
        )
        key = f"node:{idx}"
        draft = _ResourceNodeDraft(
            index=idx,
            key=key,
            group=group,
            kind=kind,
            namespace=namespace,
            name=name,
            uid=uid,
            status=status_val,
            health=health,
            health_message=health_message,
            raw_parent_refs=parent_dicts,
            parent_refs=[],
        )
        drafts.append(draft)
        by_key[key] = draft
        if uid:
            uid_to_key.setdefault(uid, key)
        gkns_to_key.setdefault((group, kind, namespace, name), key)
        kns_to_key.setdefault((kind, namespace, name), key)
    return drafts, by_key, uid_to_key, gkns_to_key, kns_to_key


def _match_parent_key(
    ref: Mapping[str, Any],
    uid_to_key: Mapping[str, str],
    gkns_to_key: Mapping[tuple[str, str, str, str], str],
    kns_to_key: Mapping[tuple[str, str, str], str],
) -> str | None:
    ref_uid = str(ref.get("uid") or "").strip()
    if ref_uid and ref_uid in uid_to_key:
        return uid_to_key[ref_uid]
    ref_group = str(ref.get("group") or "").strip()
    ref_kind = str(ref.get("kind") or "").strip()
    ref_ns = str(ref.get("namespace") or "")
    ref_name = str(ref.get("name") or "")
    return gkns_to_key.get((ref_group, ref_kind, ref_ns, ref_name)) or kns_to_key.get(
        (ref_kind, ref_ns, ref_name)
    )


def _format_parent_ref(
    ref: Mapping[str, Any],
    matched_draft: _ResourceNodeDraft | None,
) -> str:
    ref_uid = str(ref.get("uid") or "").strip()
    if ref_uid:
        return ref_uid
    if matched_draft is not None and matched_draft.uid:
        return matched_draft.uid
    ref_kind = str(ref.get("kind") or "").strip()
    ref_ns = str(ref.get("namespace") or "").strip()
    ref_name = str(ref.get("name") or "").strip()
    if not ref_kind or not ref_name:
        return ""
    return f"{ref_kind}/{ref_ns}/{ref_name}" if ref_ns else f"{ref_kind}/{ref_name}"


def _resolve_parent_links(
    drafts: list[_ResourceNodeDraft],
    by_key: Mapping[str, _ResourceNodeDraft],
    uid_to_key: Mapping[str, str],
    gkns_to_key: Mapping[tuple[str, str, str, str], str],
    kns_to_key: Mapping[tuple[str, str, str], str],
) -> None:
    for draft in drafts:
        refs: list[str] = []
        for ref in draft.raw_parent_refs:
            matched_key = _match_parent_key(ref, uid_to_key, gkns_to_key, kns_to_key)
            matched_draft = by_key.get(matched_key) if matched_key is not None else None
            formatted = _format_parent_ref(ref, matched_draft)
            if formatted:
                refs.append(formatted)
            if draft.parent_key is None and matched_key is not None and matched_key != draft.key:
                draft.parent_key = matched_key
        draft.parent_refs = refs


def _break_parent_cycles(
    drafts: list[_ResourceNodeDraft],
    by_key: Mapping[str, _ResourceNodeDraft],
) -> None:
    for draft in drafts:
        seen = {draft.key}
        cursor = draft
        while cursor.parent_key is not None:
            if cursor.parent_key in seen:
                cursor.parent_key = None
                break
            seen.add(cursor.parent_key)
            parent = by_key.get(cursor.parent_key)
            if parent is None:
                cursor.parent_key = None
                break
            cursor = parent


def _compute_subtree_priority(
    key: str,
    by_key: Mapping[str, _ResourceNodeDraft],
    children_map: Mapping[str, list[_ResourceNodeDraft]],
    memo: dict[str, int],
) -> int:
    if key in memo:
        return memo[key]
    draft = by_key[key]
    best = _resource_priority(draft.status, draft.health)
    for child in children_map.get(key, ()):
        child_prio = _compute_subtree_priority(child.key, by_key, children_map, memo)
        if child_prio < best:
            best = child_prio
    memo[key] = best
    return best


def _walk_resource_tree(
    nodes: list[_ResourceNodeDraft],
    depth: int,
    children_map: Mapping[str, list[_ResourceNodeDraft]],
    out: list[ArgoResource],
) -> None:
    for node in nodes:
        out.append(
            ArgoResource(
                kind=node.kind,
                namespace=node.namespace,
                name=node.name,
                status=node.status,
                health=node.health,
                health_message=node.health_message,
                uid=node.uid,
                parent_refs=list(node.parent_refs or ()),
                depth=depth,
            )
        )
        children = children_map.get(node.key)
        if children:
            _walk_resource_tree(children, depth + 1, children_map, out)


def _build_resource_tree(
    raw_nodes: list[dict[str, Any]],
    fallback_resources: list[ArgoResource],
) -> list[ArgoResource]:
    fallback_by_kns = {(res.kind, res.namespace, res.name): res for res in fallback_resources}
    drafts, by_key, uid_to_key, gkns_to_key, kns_to_key = _parse_node_drafts(
        raw_nodes,
        fallback_by_kns,
    )
    _resolve_parent_links(drafts, by_key, uid_to_key, gkns_to_key, kns_to_key)
    _break_parent_cycles(drafts, by_key)

    roots: list[_ResourceNodeDraft] = []
    children_map: dict[str, list[_ResourceNodeDraft]] = {}
    for draft in drafts:
        if draft.parent_key is None:
            roots.append(draft)
        else:
            children_map.setdefault(draft.parent_key, []).append(draft)

    memo: dict[str, int] = {}
    for draft in drafts:
        _compute_subtree_priority(draft.key, by_key, children_map, memo)

    def _sort_key(node: _ResourceNodeDraft) -> tuple[int, int, int]:
        return (memo[node.key], _resource_priority(node.status, node.health), node.index)

    roots.sort(key=_sort_key)
    for children in children_map.values():
        children.sort(key=_sort_key)

    ordered: list[ArgoResource] = []
    _walk_resource_tree(roots, 0, children_map, ordered)
    return ordered


def _extract_sync_flags(spec: Mapping[str, Any]) -> tuple[bool, bool, bool]:
    sync_policy = _as_dict(spec.get("syncPolicy"))
    raw_automated = sync_policy.get("automated")
    automated = _as_dict(raw_automated)
    auto_sync = (
        raw_automated
        if isinstance(raw_automated, bool)
        else isinstance(raw_automated, Mapping) or bool(raw_automated)
    )
    self_heal = bool(automated.get("selfHeal", False))
    prune = bool(automated.get("prune", False))
    return auto_sync, self_heal, prune


def _rollback_blocked_reason(*, auto_sync: bool, self_heal: bool) -> str | None:
    return _ROLLBACK_BLOCKED_REASON if (auto_sync or self_heal) else None


def _parse_initiated_by(raw: object) -> str:
    if isinstance(raw, str):
        return raw.strip()
    if isinstance(raw, Mapping):
        username = raw.get("username")
        if isinstance(username, str) and username.strip():
            return username.strip()
        if raw.get("automated"):
            return "automated"
    return ""


def _parse_source_repo(entry: Mapping[str, Any]) -> str:
    source = _as_dict(entry.get("source"))
    repo = source.get("repoURL") or source.get("repo_url")
    if isinstance(repo, str) and repo.strip():
        return repo.strip()
    sources = entry.get("sources")
    if isinstance(sources, list) and sources:
        first = _as_dict(sources[0])
        first_repo = first.get("repoURL") or first.get("repo_url")
        if isinstance(first_repo, str) and first_repo.strip():
            return first_repo.strip()
    direct = entry.get("source_repo") or entry.get("sourceRepo")
    return direct.strip() if isinstance(direct, str) else ""


def _parse_history(raw_history: object) -> list[ArgoRevisionHistoryItem]:
    if not isinstance(raw_history, list):
        return []
    items: list[ArgoRevisionHistoryItem] = []
    for raw_entry in raw_history:
        entry = _as_dict(raw_entry)
        raw_id = entry.get("id")
        if isinstance(raw_id, bool) or not isinstance(raw_id, int) or raw_id < 0:
            continue
        raw_started = entry.get("deployStartedAt") or entry.get("deploy_started_at")
        deploy_started_at = (
            raw_started.strip() if isinstance(raw_started, str) and raw_started.strip() else None
        )
        items.append(
            ArgoRevisionHistoryItem(
                id=raw_id,
                revision=str(entry.get("revision") or ""),
                deployed_at=str(entry.get("deployedAt") or entry.get("deployed_at") or ""),
                deploy_started_at=deploy_started_at,
                source_repo=_parse_source_repo(entry),
                initiated_by=_parse_initiated_by(
                    entry.get("initiatedBy") or entry.get("initiated_by")
                ),
            )
        )
    items.sort(key=lambda item: item.id, reverse=True)
    return items


def _pick_state_raw(entry: Mapping[str, Any], primary: str, fallback: str) -> object:
    val = entry.get(primary)
    if isinstance(val, str):
        if val.strip() and val.strip() != "null":
            return val
    elif val is not None:
        return val
    return entry.get(fallback)


def _parse_manifest_state(raw: object) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return copy.deepcopy(dict(raw))
    if not isinstance(raw, str):
        return {}
    stripped = raw.strip()
    if not stripped or stripped == "null":
        return {}
    try:
        parsed = json.loads(stripped)
    except ValueError:
        return {}
    return copy.deepcopy(dict(parsed)) if isinstance(parsed, Mapping) else {}


def _strip_manifest_noise(manifest: dict[str, Any], *, is_secret: bool) -> None:
    metadata = manifest.get("metadata")
    if not isinstance(metadata, dict):
        return
    metadata.pop("managedFields", None)
    if not is_secret:
        return
    annotations = metadata.get("annotations")
    if isinstance(annotations, dict) and _SECRET_LAST_APPLIED_ANNOTATION in annotations:
        del annotations[_SECRET_LAST_APPLIED_ANNOTATION]
        if not annotations:
            del metadata["annotations"]


def _redact_single_secret_field(value: object) -> dict[str, str] | str:
    if isinstance(value, Mapping):
        return {str(key): _REDACTED_VALUE for key in sorted(value, key=str)}
    return _REDACTED_VALUE


def _redact_secret_mapping(
    live_map: Mapping[str, Any],
    desired_map: Mapping[str, Any],
) -> tuple[dict[str, str], dict[str, str]]:
    redacted_live: dict[str, str] = {}
    redacted_desired: dict[str, str] = {}
    for key in sorted(set(live_map) | set(desired_map), key=str):
        key_str = str(key)
        in_live = key in live_map
        in_desired = key in desired_map
        if in_live and in_desired:
            same = live_map[key] == desired_map[key]
            redacted_live[key_str] = _REDACTED_VALUE if same else _REDACTED_LIVE
            redacted_desired[key_str] = _REDACTED_VALUE if same else _REDACTED_DESIRED
        elif in_live:
            redacted_live[key_str] = _REDACTED_VALUE
        else:
            redacted_desired[key_str] = _REDACTED_VALUE
    return redacted_live, redacted_desired


def _redact_secret_manifests(live: dict[str, Any], desired: dict[str, Any]) -> None:
    for field in ("data", "stringData"):
        in_live = field in live
        in_desired = field in desired
        if not in_live and not in_desired:
            continue
        live_val = live.get(field)
        desired_val = desired.get(field)
        if isinstance(live_val, Mapping) and isinstance(desired_val, Mapping):
            live[field], desired[field] = _redact_secret_mapping(live_val, desired_val)
        elif in_live and in_desired and live_val != desired_val:
            live[field] = _REDACTED_LIVE
            desired[field] = _REDACTED_DESIRED
        else:
            if in_live:
                live[field] = _redact_single_secret_field(live_val)
            if in_desired:
                desired[field] = _redact_single_secret_field(desired_val)


def _build_resource_diff(entry: Mapping[str, Any]) -> ArgoResourceDiff | None:
    # Prefer Argo CD's normalized pair so K8s runtime noise (uid, resourceVersion,
    # status, last-applied-configuration) does not trigger false diffs on synced apps;
    # fall back to raw states when normalized fields are absent or "null".
    live_manifest = _parse_manifest_state(
        _pick_state_raw(entry, "normalizedLiveState", "liveState")
    )
    desired_manifest = _parse_manifest_state(
        _pick_state_raw(entry, "predictedLiveState", "targetState")
    )
    kind = str(
        entry.get("kind") or live_manifest.get("kind") or desired_manifest.get("kind") or "Resource"
    )
    is_secret = kind.strip().lower() == "secret"
    _strip_manifest_noise(live_manifest, is_secret=is_secret)
    _strip_manifest_noise(desired_manifest, is_secret=is_secret)
    if is_secret:
        _redact_secret_manifests(live_manifest, desired_manifest)

    live_yaml = yaml.safe_dump(live_manifest, sort_keys=True) if live_manifest else ""
    desired_yaml = yaml.safe_dump(desired_manifest, sort_keys=True) if desired_manifest else ""
    diff_lines = list(
        difflib.unified_diff(
            live_yaml.splitlines(),
            desired_yaml.splitlines(),
            fromfile="live",
            tofile="desired",
            lineterm="",
        )
    )
    if not diff_lines:
        return None
    return ArgoResourceDiff(
        kind=kind,
        group=str(entry.get("group") or ""),
        namespace=str(entry.get("namespace") or ""),
        name=str(entry.get("name") or ""),
        status=str(entry.get("status") or "OutOfSync"),
        unified_diff="\n".join(diff_lines),
        redacted=is_secret,
    )


def _action_risk(action: ArgoAction) -> RiskLevel:
    if action == "rollback":
        return RiskLevel.SENSITIVE
    if action == "sync":
        return RiskLevel.REVERSIBLE
    return RiskLevel.SAFE


def _action_metadata(
    revision_id: int | None,
    *,
    upstream_status: int | None = None,
) -> dict[str, JsonValue]:
    metadata: dict[str, JsonValue] = {"prune": False}
    if revision_id is not None:
        metadata["revision_id"] = revision_id
    if upstream_status is not None:
        metadata["upstream_status"] = upstream_status
    return metadata


def _parse_application(
    raw: object,
    *,
    web_base_url: str,
    allow_actions: set[str],
    read_only: bool,
    app_namespace: str,
) -> _ParsedApplication:
    root = _as_dict(raw)
    metadata = _as_dict(root.get("metadata"))
    spec = _as_dict(root.get("spec"))
    destination = _as_dict(spec.get("destination"))
    auto_sync, self_heal, prune = _extract_sync_flags(spec)
    status_block = _as_dict(root.get("status"))
    sync_block = _as_dict(status_block.get("sync"))
    health_block = _as_dict(status_block.get("health"))
    op_state = _as_dict(status_block.get("operationState"))
    sync_result = _as_dict(op_state.get("syncResult"))

    name = str(metadata.get("name") or "")
    raw_ns = metadata.get("namespace")
    meta_namespace = raw_ns.strip() if isinstance(raw_ns, str) else ""
    namespace_ok = not meta_namespace or meta_namespace == app_namespace
    resources = _parse_resources(status_block.get("resources"))
    out_of_sync_count = sum(1 for res in resources if res.status == "OutOfSync")
    revision = str(sync_block.get("revision") or sync_result.get("revision") or "")
    repo_url = _parse_source_repo(spec) or _parse_source_repo(
        _as_dict(sync_block.get("comparedTo"))
    )
    web_url = f"{web_base_url}/applications/{quote(name, safe='')}" if web_base_url and name else ""

    if read_only or not namespace_ok or name not in allow_actions:
        allowed: list[str] = []
    elif auto_sync or self_heal:
        allowed = list(_BASE_ACTIONS)
    else:
        allowed = list(_ALL_WRITABLE_ACTIONS)

    app = ArgoApplication(
        name=name,
        project=str(spec.get("project") or "default"),
        namespace=str(destination.get("namespace") or ""),
        sync_status=str(sync_block.get("status") or "Unknown"),
        health_status=str(health_block.get("status") or "Unknown"),
        revision=revision,
        repo_url=repo_url,
        self_heal=self_heal,
        prune=prune,
        out_of_sync_count=out_of_sync_count,
        web_url=web_url,
        allowed_actions=allowed,
    )
    return _ParsedApplication(
        app=app,
        resources=resources,
        meta_namespace=meta_namespace,
        auto_sync=auto_sync,
        rollback_blocked_reason=_rollback_blocked_reason(
            auto_sync=auto_sync,
            self_heal=self_heal,
        ),
        history=_parse_history(status_block.get("history")),
    )


class ArgoCdService:
    """Service layer backing Argo CD queries, guarded actions, and capability checks."""

    def __init__(self, settings: GitOpsArgoCdSettings) -> None:
        self._settings = settings
        self._intents = IntentStore(ttl_seconds=60.0)
        self._pending_actions: dict[str, tuple[str, ArgoAction, int | None]] = {}
        self._client: BoundedClient | None = None
        self._poll_task: asyncio.Task[None] | None = None
        self._healthy = False
        self._last_app_count = 0
        self._allowed_apps = frozenset(settings.allowed_action_apps)
        self._cross_namespace_apps: set[str] = set()

    @property
    def is_configured(self) -> bool:
        return self._settings.is_configured

    @property
    def is_healthy(self) -> bool:
        return self._healthy

    def set_client(self, client: BoundedClient) -> None:
        """Replace the HTTP client (primarily for deterministic unit testing)."""

        self._client = client

    async def start(self) -> None:
        """Initialize the bounded HTTP client and start background polling."""

        if not self._settings.is_configured:
            self._healthy = False
            return
        if self._client is None:
            assert self._settings.argocd_url is not None
            assert self._settings.api_token is not None
            raw_client = shared_http.build_async_client(
                self._settings.argocd_url,
                timeout_seconds=self._settings.query_timeout_seconds,
                verify_tls=self._settings.verify_tls,
                ca_bundle_path=self._settings.ca_bundle_path,
                headers={
                    "Authorization": f"Bearer {self._settings.api_token.get_secret_value()}",
                    "Accept": "application/json",
                },
            )
            self._client = BoundedClient(raw_client, max_concurrency=8)
        self._healthy = True
        self._poll_task = asyncio.create_task(self._poll_loop())

    async def stop(self) -> None:
        """Stop background polling, clear pending intents, and close HTTP resources."""

        if self._poll_task is not None:
            self._poll_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._poll_task
            self._poll_task = None
        self._intents.clear()
        self._pending_actions.clear()
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        self._cross_namespace_apps.clear()
        self._healthy = False

    def health_snapshot(self) -> PluginHealth:
        """Return a side-effect-free health snapshot without URLs or hostnames."""

        if not self._settings.is_configured:
            return PluginHealth(
                status=HealthStatus.DEGRADED,
                details={"configured": False},
            )
        return PluginHealth(
            status=HealthStatus.HEALTHY if self._healthy else HealthStatus.DEGRADED,
            details={
                "configured": True,
                "healthy": self._healthy,
                "applications": self._last_app_count,
            },
        )

    async def poll_health_once(self) -> bool:
        """Execute a single background health check against Argo CD."""

        if not self._settings.is_configured or self._client is None:
            self._healthy = False
            return False
        try:
            response = await self._client.get("/api/v1/applications")
            if not (200 <= response.status_code < 300):
                self._healthy = False
                return False
            payload = _as_dict(response.json())
        except (httpx.HTTPError, ValueError):
            self._healthy = False
            return False
        items = payload.get("items")
        if isinstance(items, list):
            self._last_app_count = len(items)
        self._healthy = True
        return True

    async def _poll_loop(self) -> None:
        while True:
            try:
                await self.poll_health_once()
            except Exception:
                self._healthy = False
            await asyncio.sleep(self._settings.poll_interval_seconds)

    async def list_applications(self) -> ArgoApplicationsResponse:
        """Fetch and normalize all Argo CD applications."""

        if not self._settings.is_configured or self._client is None:
            return ArgoApplicationsResponse(
                configured=False,
                read_only=self._settings.read_only,
                argocd_web_url="",
                applications=[],
            )
        payload = await self._request_json("GET", "/api/v1/applications")
        raw_items = payload.get("items")
        apps: list[ArgoApplication] = []
        cross_ns: set[str] = set()
        if isinstance(raw_items, list):
            for item in raw_items:
                parsed = _parse_application(
                    item,
                    web_base_url=self._settings.effective_web_url,
                    allow_actions=set(self._allowed_apps),
                    read_only=self._settings.read_only,
                    app_namespace=self._settings.app_namespace,
                )
                if (
                    parsed.meta_namespace
                    and parsed.meta_namespace != self._settings.app_namespace
                    and parsed.app.name
                ):
                    cross_ns.add(parsed.app.name)
                apps.append(parsed.app)
        self._cross_namespace_apps = cross_ns
        self._last_app_count = len(apps)
        self._healthy = True
        return ArgoApplicationsResponse(
            configured=True,
            read_only=self._settings.read_only,
            argocd_web_url=self._settings.effective_web_url,
            applications=apps,
        )

    async def _fetch_resource_tree_nodes(self, app_name: str) -> list[dict[str, Any]]:
        assert self._client is not None
        try:
            response = await self._client.get(
                f"/api/v1/applications/{quote(app_name, safe='')}/resource-tree",
                params={"appNamespace": self._settings.app_namespace},
            )
        except httpx.HTTPError:
            return []
        if not (200 <= response.status_code < 300):
            return []
        try:
            payload = _as_dict(response.json())
        except ValueError:
            return []
        raw_nodes = payload.get("nodes")
        if not isinstance(raw_nodes, list):
            return []
        return [_as_dict(node) for node in raw_nodes if isinstance(node, Mapping)]

    async def get_application(self, name: str) -> ArgoApplicationDetailResponse:
        """Fetch one Argo CD application, its resource tree, and deployment history."""

        app_name = _validate_app_name(name)
        self._require_configured()
        payload = await self._request_json(
            "GET",
            f"/api/v1/applications/{quote(app_name, safe='')}",
            params={"appNamespace": self._settings.app_namespace},
            not_found_detail=f"Argo CD application not found: {app_name}",
        )
        parsed = _parse_application(
            payload,
            web_base_url=self._settings.effective_web_url,
            allow_actions=set(self._allowed_apps),
            read_only=self._settings.read_only,
            app_namespace=self._settings.app_namespace,
        )
        if parsed.meta_namespace and parsed.meta_namespace != self._settings.app_namespace:
            self._cross_namespace_apps.add(app_name)
        else:
            self._cross_namespace_apps.discard(app_name)
        tree_nodes = await self._fetch_resource_tree_nodes(app_name)
        resources = (
            _build_resource_tree(tree_nodes, parsed.resources) if tree_nodes else parsed.resources
        )
        self._healthy = True
        return ArgoApplicationDetailResponse(
            **parsed.app.model_dump(),
            resources=resources,
            auto_sync=parsed.auto_sync,
            rollback_blocked_reason=parsed.rollback_blocked_reason,
            history=parsed.history,
        )

    async def get_application_diff(self, name: str) -> ArgoApplicationDiffResponse:
        """Fetch managed resources and compute redacted live-vs-desired unified diffs."""

        app_name = _validate_app_name(name)
        self._require_configured()
        await self._verify_app_namespace(app_name)
        payload = await self._request_json(
            "GET",
            f"/api/v1/applications/{quote(app_name, safe='')}/managed-resources",
            params={"appNamespace": self._settings.app_namespace},
            not_found_detail=f"Argo CD application not found: {app_name}",
        )
        raw_items = payload.get("items")
        items = raw_items if isinstance(raw_items, list) else []
        diffs: list[ArgoResourceDiff] = []
        for item in items:
            diff = _build_resource_diff(_as_dict(item))
            if diff is not None:
                diffs.append(diff)
        self._healthy = True
        return ArgoApplicationDiffResponse(
            name=app_name,
            has_diff=bool(diffs),
            total_resources=len(items),
            changed_resources=len(diffs),
            diffs=diffs,
        )

    async def get_summary(self) -> dict[str, int | bool]:
        """Capability method consumed by infra_overview (argocd.applications)."""

        if not self._settings.is_configured or self._client is None:
            return {"configured": False, "total": 0, "synced": 0, "healthy": 0}
        inventory = await self.list_applications()
        apps = inventory.applications
        return {
            "configured": True,
            "total": len(apps),
            "synced": sum(1 for app in apps if app.sync_status == "Synced"),
            "healthy": sum(1 for app in apps if app.health_status == "Healthy"),
        }

    async def preview_action(
        self,
        *,
        name: str,
        action: ArgoAction,
        actor: str,
        plugin: object,
        revision_id: int | None = None,
    ) -> ArgoActionPreviewResponse:
        """Validate policies and issue a single-use confirmation intent."""

        app_name = _validate_app_name(name)
        recorder = self._enforce_write_policy(app_name, plugin)
        app_payload = await self._verify_app_namespace(app_name)

        risk = _action_risk(action)
        if action == "rollback":
            matched = await self._validate_rollback_preconditions(
                app_name=app_name,
                app_payload=app_payload,
                revision_id=revision_id,
                actor=actor,
                recorder=recorder,
            )
            intent_payload: dict[str, Any] = {
                "app": app_name,
                "action": action,
                "revision_id": revision_id,
            }
            warnings = [
                f"Rollback reverts '{app_name}' to history ID {revision_id} "
                f"({matched.revision or 'unknown'}) with prune=false."
            ]
            summary = f"Rollback Argo CD application '{app_name}' to revision {revision_id}"
            stored_revision_id: int | None = revision_id
        else:
            intent_payload = {"app": app_name, "action": action}
            warnings = self._non_rollback_warnings(action)
            summary = f"Run Argo CD '{action}' on application '{app_name}'"
            stored_revision_id = None

        intent = self._intents.issue(
            actor=actor,
            plugin_id="gitops_argocd",
            action_id=action,
            target=app_name,
            risk=risk,
            payload=intent_payload,
        )
        if len(self._pending_actions) >= 1024:
            oldest = next(iter(self._pending_actions))
            self._pending_actions.pop(oldest, None)
        self._pending_actions[intent.token] = (app_name, action, stored_revision_id)
        return ArgoActionPreviewResponse(
            token=intent.token,
            action_id=action,
            target=app_name,
            risk=risk,
            summary=summary,
            warnings=warnings,
            expires_at=intent.expires_at_utc,
        )

    @staticmethod
    def _non_rollback_warnings(action: ArgoAction) -> list[str]:
        if action == "sync":
            return ["Sync executes with prune=false; orphaned resources are preserved."]
        if action == "hard_refresh":
            return ["Hard refresh invalidates Argo CD manifest cache."]
        return []

    async def execute_action(
        self,
        *,
        name: str,
        token: str,
        actor: str,
        plugin: object,
    ) -> ArgoActionExecuteResponse:
        """Re-validate policy, consume intent once, execute with prune=false, and audit."""

        app_name = _validate_app_name(name)
        recorder = self._enforce_write_policy(app_name, plugin)
        app_payload = await self._verify_app_namespace(app_name)
        pending = self._pending_actions.pop(token, None)
        if pending is None:
            raise ArgoCdServiceError(
                status.HTTP_404_NOT_FOUND,
                "Confirmation intent was not found or already used",
            )
        _, action, revision_id = pending
        risk = _action_risk(action)
        intent_payload: dict[str, Any] = (
            {"app": app_name, "action": action, "revision_id": revision_id}
            if action == "rollback"
            else {"app": app_name, "action": action}
        )
        try:
            self._intents.consume(
                token,
                actor=actor,
                plugin_id="gitops_argocd",
                action_id=action,
                target=app_name,
                payload=intent_payload,
            )
        except IntentNotFoundError as exc:
            raise ArgoCdServiceError(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        except IntentExpiredError as exc:
            raise ArgoCdServiceError(status.HTTP_410_GONE, str(exc)) from exc
        except (IntentMismatchError, IntentRejectedError) as exc:
            raise ArgoCdServiceError(status.HTTP_403_FORBIDDEN, str(exc)) from exc

        if action == "rollback":
            await self._validate_rollback_preconditions(
                app_name=app_name,
                app_payload=app_payload,
                revision_id=revision_id,
                actor=actor,
                recorder=recorder,
            )

        return await self._perform_upstream_action(
            app_name=app_name,
            action=action,
            risk=risk,
            actor=actor,
            recorder=recorder,
            revision_id=revision_id,
        )

    async def _validate_rollback_preconditions(
        self,
        *,
        app_name: str,
        app_payload: Mapping[str, Any],
        revision_id: int | None,
        actor: str,
        recorder: AuditRecorderProtocol,
    ) -> ArgoRevisionHistoryItem:
        if revision_id is None:
            raise ArgoCdServiceError(
                status.HTTP_400_BAD_REQUEST,
                "revision_id is required for rollback",
            )
        auto_sync, self_heal, _ = _extract_sync_flags(_as_dict(app_payload.get("spec")))
        if auto_sync or self_heal:
            await recorder.record(
                AuditRecordInput(
                    plugin_id="gitops_argocd",
                    actor=actor,
                    action="argocd.rollback",
                    target=app_name,
                    risk=RiskLevel.SENSITIVE,
                    outcome="denied",
                    reason=_ROLLBACK_BLOCKED_REASON,
                    metadata={"prune": False, "revision_id": revision_id},
                )
            )
            raise ArgoCdServiceError(status.HTTP_409_CONFLICT, _ROLLBACK_BLOCKED_REASON)
        history = _parse_history(_as_dict(app_payload.get("status")).get("history"))
        matched = next((item for item in history if item.id == revision_id), None)
        if matched is None:
            raise ArgoCdServiceError(
                status.HTTP_400_BAD_REQUEST,
                f"Unknown rollback revision_id: {revision_id}",
            )
        return matched

    async def _send_action_request(
        self,
        *,
        app_name: str,
        action: ArgoAction,
        revision_id: int | None,
    ) -> httpx.Response:
        assert self._client is not None
        encoded_name = quote(app_name, safe="")
        if action == "rollback":
            return await self._client.post(
                f"/api/v1/applications/{encoded_name}/rollback",
                params={"appNamespace": self._settings.app_namespace},
                json={"id": revision_id, "prune": False, "dryRun": False},
            )
        if action == "sync":
            # Guardrail: sync never enables resource pruning automatically.
            return await self._client.post(
                f"/api/v1/applications/{encoded_name}/sync",
                params={"appNamespace": self._settings.app_namespace},
                json={"prune": False, "dryRun": False},
            )
        refresh_mode = "hard" if action == "hard_refresh" else "normal"
        return await self._client.get(
            f"/api/v1/applications/{encoded_name}",
            params={"refresh": refresh_mode, "appNamespace": self._settings.app_namespace},
        )

    async def _perform_upstream_action(
        self,
        *,
        app_name: str,
        action: ArgoAction,
        risk: RiskLevel,
        actor: str,
        recorder: AuditRecorderProtocol,
        revision_id: int | None = None,
    ) -> ArgoActionExecuteResponse:
        try:
            response = await self._send_action_request(
                app_name=app_name,
                action=action,
                revision_id=revision_id,
            )
        except httpx.HTTPError as exc:
            meta = _action_metadata(revision_id)
            audit_entry = await recorder.record(
                AuditRecordInput(
                    plugin_id="gitops_argocd",
                    actor=actor,
                    action=f"argocd.{action}",
                    target=app_name,
                    risk=risk,
                    outcome="failed",
                    reason=f"Upstream request failed ({type(exc).__name__})",
                    metadata=meta,
                )
            )
            return ArgoActionExecuteResponse(
                audit_id=audit_entry.id,
                action_id=action,
                target=app_name,
                status="failed",
                message=f"Argo CD {action} failed due to upstream error",
                details=meta,
            )

        if not (200 <= response.status_code < 300):
            meta = _action_metadata(revision_id, upstream_status=response.status_code)
            audit_entry = await recorder.record(
                AuditRecordInput(
                    plugin_id="gitops_argocd",
                    actor=actor,
                    action=f"argocd.{action}",
                    target=app_name,
                    risk=risk,
                    outcome="failed",
                    reason=f"Argo CD rejected {action} with HTTP {response.status_code}",
                    metadata=meta,
                )
            )
            return ArgoActionExecuteResponse(
                audit_id=audit_entry.id,
                action_id=action,
                target=app_name,
                status="failed",
                message=f"Argo CD returned HTTP {response.status_code} for {action}",
                details=meta,
            )

        success_text = self._success_message(
            app_name=app_name,
            action=action,
            revision_id=revision_id,
        )
        meta = _action_metadata(revision_id)
        audit_entry = await recorder.record(
            AuditRecordInput(
                plugin_id="gitops_argocd",
                actor=actor,
                action=f"argocd.{action}",
                target=app_name,
                risk=risk,
                outcome="succeeded",
                reason=success_text,
                metadata=meta,
            )
        )
        return ArgoActionExecuteResponse(
            audit_id=audit_entry.id,
            action_id=action,
            target=app_name,
            status="succeeded",
            message=success_text,
            details=meta,
        )

    @staticmethod
    def _success_message(
        *,
        app_name: str,
        action: ArgoAction,
        revision_id: int | None,
    ) -> str:
        if action == "rollback":
            return f"Argo CD rollback to revision {revision_id} submitted for {app_name}"
        if action == "sync":
            return f"Argo CD sync submitted asynchronously for {app_name}"
        return f"Argo CD {action} completed for {app_name}"

    def _require_configured(self) -> None:
        if not self._settings.is_configured or self._client is None:
            raise ArgoCdServiceError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Argo CD plugin is not configured",
            )

    def _enforce_write_policy(self, app_name: str, plugin: object) -> AuditRecorderProtocol:
        self._require_configured()
        if self._settings.read_only:
            raise ArgoCdServiceError(
                status.HTTP_403_FORBIDDEN,
                "GitOps Argo CD plugin is in read-only mode",
            )
        if app_name not in self._allowed_apps:
            raise ArgoCdServiceError(
                status.HTTP_403_FORBIDDEN,
                f"Application is not in allowed_action_apps: {app_name}",
            )
        if app_name in self._cross_namespace_apps:
            raise ArgoCdServiceError(
                status.HTTP_403_FORBIDDEN,
                f"Application is outside configured app_namespace: {app_name}",
            )
        recorder = require_audit_recorder(plugin, self._settings.read_only)
        if recorder is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="audit_unavailable",
            )
        return recorder

    async def _verify_app_namespace(self, app_name: str) -> dict[str, Any]:
        payload = await self._request_json(
            "GET",
            f"/api/v1/applications/{quote(app_name, safe='')}",
            params={"appNamespace": self._settings.app_namespace},
            not_found_detail=f"Argo CD application not found: {app_name}",
        )
        metadata = _as_dict(payload.get("metadata"))
        raw_ns = metadata.get("namespace")
        meta_ns = raw_ns.strip() if isinstance(raw_ns, str) else ""
        if meta_ns and meta_ns != self._settings.app_namespace:
            self._cross_namespace_apps.add(app_name)
            raise ArgoCdServiceError(
                status.HTTP_403_FORBIDDEN,
                f"Application is outside configured app_namespace: {app_name}",
            )
        self._cross_namespace_apps.discard(app_name)
        return payload

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        not_found_detail: str = "Argo CD resource not found",
    ) -> dict[str, Any]:
        assert self._client is not None
        try:
            response = await self._client.request(method, path, params=params)
        except httpx.HTTPError as exc:
            self._healthy = False
            raise ArgoCdServiceError(
                status.HTTP_502_BAD_GATEWAY,
                f"Argo CD upstream request failed ({type(exc).__name__})",
            ) from exc
        if response.status_code == status.HTTP_404_NOT_FOUND:
            raise ArgoCdServiceError(status.HTTP_404_NOT_FOUND, not_found_detail)
        if not (200 <= response.status_code < 300):
            self._healthy = False
            raise ArgoCdServiceError(
                status.HTTP_502_BAD_GATEWAY,
                f"Argo CD returned upstream status {response.status_code}",
            )
        try:
            data = response.json()
        except ValueError as exc:
            self._healthy = False
            raise ArgoCdServiceError(
                status.HTTP_502_BAD_GATEWAY,
                "Argo CD returned invalid JSON payload",
            ) from exc
        return _as_dict(data)
