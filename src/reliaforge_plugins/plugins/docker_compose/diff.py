"""Safe Compose YAML discovery, secret redaction, normalization, and unified diff."""

from __future__ import annotations

import difflib
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from .models import DockerStackDiffResponse

_COMPOSE_FILENAMES = (
    "compose.yaml",
    "compose.yml",
    "docker-compose.yaml",
    "docker-compose.yml",
)
_PROJECT_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SENSITIVE_KEY_PATTERN = re.compile(
    r"(?i)(?:secret|token|password|passwd|api_?key|private_?key|credential|key)"
)


class ComposeDiffError(Exception):
    """Domain error raised during compose file resolution or YAML parsing."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def validate_compose_project_name(project: str) -> str:
    """Validate a Compose project segment, rejecting blank names and traversal."""

    cleaned = project.strip()
    if not cleaned or ".." in cleaned or _PROJECT_NAME_PATTERN.fullmatch(cleaned) is None:
        raise ComposeDiffError(400, "Invalid Compose project name")
    return cleaned


def resolve_compose_file(projects_dir: str | None, project: str) -> tuple[Path, str]:
    """Safely resolve a Compose file under projects_dir without traversal or symlink escape."""

    safe_project = validate_compose_project_name(project)
    if not projects_dir:
        raise ComposeDiffError(404, "compose_projects_dir is not configured")

    root = Path(projects_dir).resolve()
    if not root.is_dir():
        raise ComposeDiffError(404, "compose_projects_dir does not exist")

    project_dir_raw = root / safe_project
    if not project_dir_raw.exists():
        raise ComposeDiffError(404, f"Compose project directory not found: {safe_project}")

    project_dir = project_dir_raw.resolve()
    if not project_dir.is_relative_to(root) or not project_dir.is_dir():
        raise ComposeDiffError(403, f"Compose project path escapes root directory: {safe_project}")

    for filename in _COMPOSE_FILENAMES:
        candidate_raw = project_dir / filename
        if not candidate_raw.exists():
            continue
        candidate = candidate_raw.resolve()
        if not candidate.is_relative_to(root) or not candidate.is_relative_to(project_dir):
            raise ComposeDiffError(403, f"Compose file symlink escapes root directory: {filename}")
        if candidate.is_file():
            return candidate, f"{safe_project}/{filename}"

    raise ComposeDiffError(404, f"No compose file found for project: {safe_project}")


def has_compose_file(projects_dir: str | None, project: str) -> bool:
    """Return whether a safe Compose YAML file exists for project."""

    try:
        resolve_compose_file(projects_dir, project)
        return True
    except ComposeDiffError:
        return False


def _is_sensitive_env_key(key: str) -> bool:
    return bool(_SENSITIVE_KEY_PATTERN.search(key))


def redact_env_value(key: str, value: object) -> str:
    """Redact secret-like environment variable values while keeping key names."""

    if _is_sensitive_env_key(key):
        return "[REDACTED]"
    return "" if value is None else str(value)


def _normalize_env_mapping(raw_env: object) -> dict[str, str]:
    normalized: dict[str, str] = {}
    if isinstance(raw_env, Mapping):
        for key, value in raw_env.items():
            key_str = str(key).strip()
            if key_str:
                normalized[key_str] = redact_env_value(key_str, value)
    elif isinstance(raw_env, list):
        for item in raw_env:
            text = str(item)
            if "=" in text:
                key_str, val_str = text.split("=", 1)
                key_clean = key_str.strip()
                if key_clean:
                    normalized[key_clean] = redact_env_value(key_clean, val_str)
            elif text.strip():
                normalized[text.strip()] = ""
    return dict(sorted(normalized.items()))


def _normalize_port_entry(entry: object) -> str:
    if isinstance(entry, Mapping):
        published = str(entry.get("published") or "").strip()
        target = str(entry.get("target") or "").strip()
        protocol = str(entry.get("protocol") or "tcp").strip()
        if published and target:
            return f"{published}:{target}/{protocol}"
        return target or published
    text = str(entry).strip()
    if "/" not in text and text:
        return f"{text}/tcp"
    return text


def _normalize_volume_entry(entry: object) -> str:
    if isinstance(entry, Mapping):
        source = str(entry.get("source") or "").strip()
        target = str(entry.get("target") or "").strip()
        read_only = bool(entry.get("read_only", False))
        suffix = ":ro" if read_only else ""
        return f"{source}:{target}{suffix}" if source else target
    text = str(entry).strip()
    return text.removesuffix(":rw")


def _normalize_desired_service(raw_svc: object) -> dict[str, Any]:
    svc = dict(raw_svc) if isinstance(raw_svc, Mapping) else {}
    ports = sorted({_normalize_port_entry(p) for p in (svc.get("ports") or []) if p is not None})
    volumes = sorted(
        {_normalize_volume_entry(v) for v in (svc.get("volumes") or []) if v is not None}
    )
    out: dict[str, Any] = {
        "image": str(svc.get("image") or ""),
        "environment": _normalize_env_mapping(svc.get("environment")),
        "ports": ports,
        "volumes": volumes,
    }
    if svc.get("restart") is not None:
        out["restart"] = str(svc["restart"])
    return out


def _extract_running_ports(inspect_doc: Mapping[str, Any]) -> list[str]:
    host_cfg = inspect_doc.get("HostConfig")
    bindings = host_cfg.get("PortBindings") if isinstance(host_cfg, Mapping) else None
    if not isinstance(bindings, Mapping):
        return []
    ports: set[str] = set()
    for container_port, host_entries in bindings.items():
        if not isinstance(host_entries, list):
            continue
        for entry in host_entries:
            if not isinstance(entry, Mapping):
                continue
            host_port = str(entry.get("HostPort") or "").strip()
            c_port = str(container_port).strip()
            if "/" not in c_port:
                c_port = f"{c_port}/tcp"
            if host_port:
                ports.add(f"{host_port}:{c_port}")
    return sorted(ports)


def _extract_running_volumes(inspect_doc: Mapping[str, Any]) -> list[str]:
    host_cfg = inspect_doc.get("HostConfig")
    binds = host_cfg.get("Binds") if isinstance(host_cfg, Mapping) else None
    if isinstance(binds, list) and binds:
        return sorted(_normalize_volume_entry(b) for b in binds if b)
    mounts = inspect_doc.get("Mounts")
    if not isinstance(mounts, list):
        return []
    vols: set[str] = set()
    for mount in mounts:
        if not isinstance(mount, Mapping):
            continue
        src = str(mount.get("Source") or "").strip()
        dst = str(mount.get("Destination") or "").strip()
        rw = bool(mount.get("RW", True))
        if src and dst:
            vols.add(f"{src}:{dst}{'' if rw else ':ro'}")
    return sorted(vols)


def normalize_running_service(inspect_doc: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize one inspected Docker container into Compose-comparable YAML structure."""

    config = inspect_doc.get("Config")
    cfg = dict(config) if isinstance(config, Mapping) else {}
    host_cfg = inspect_doc.get("HostConfig")
    host = dict(host_cfg) if isinstance(host_cfg, Mapping) else {}
    restart_policy = host.get("RestartPolicy")
    restart_name = (
        str(restart_policy.get("Name") or "").strip() if isinstance(restart_policy, Mapping) else ""
    )

    out: dict[str, Any] = {
        "image": str(cfg.get("Image") or ""),
        "environment": _normalize_env_mapping(cfg.get("Env")),
        "ports": _extract_running_ports(inspect_doc),
        "volumes": _extract_running_volumes(inspect_doc),
    }
    if restart_name and restart_name != "no":
        out["restart"] = restart_name
    return out


def load_desired_services(compose_path: Path) -> dict[str, dict[str, Any]]:
    """Load and normalize services from a Compose YAML file with secret redaction."""

    try:
        raw_text = compose_path.read_text(encoding="utf-8")
        doc = yaml.safe_load(raw_text)
    except (OSError, yaml.YAMLError) as exc:
        raise ComposeDiffError(422, f"Failed to parse compose YAML: {type(exc).__name__}") from exc

    if doc is None:
        return {}
    if not isinstance(doc, Mapping):
        raise ComposeDiffError(422, "Compose YAML root must be a mapping")
    services_raw = doc.get("services")
    if services_raw is None:
        return {}
    if not isinstance(services_raw, Mapping):
        raise ComposeDiffError(422, "Compose YAML services must be a mapping")
    return {
        str(name): _normalize_desired_service(svc)
        for name, svc in sorted(services_raw.items(), key=lambda item: str(item[0]))
    }


def _collect_redacted_env_keys(
    desired_services: Mapping[str, Mapping[str, Any]],
    running_services: Mapping[str, Mapping[str, Any]],
) -> list[str]:
    keys: set[str] = set()
    for svc_map in (desired_services, running_services):
        for svc in svc_map.values():
            env = svc.get("environment")
            if isinstance(env, Mapping):
                for key, value in env.items():
                    if value == "[REDACTED]":
                        keys.add(str(key))
    return sorted(keys)


def build_stack_diff(
    *,
    project: str,
    compose_path: Path,
    compose_label: str,
    running_inspections: list[Mapping[str, Any]],
) -> DockerStackDiffResponse:
    """Compute a secret-redacted unified diff between running containers and compose YAML."""

    desired_services = load_desired_services(compose_path)
    running_services: dict[str, dict[str, Any]] = {}
    for inspect_doc in running_inspections:
        config = inspect_doc.get("Config")
        labels = config.get("Labels") if isinstance(config, Mapping) else None
        service_name = ""
        if isinstance(labels, Mapping):
            service_name = str(labels.get("com.docker.compose.service") or "").strip()
        if not service_name:
            service_name = str(inspect_doc.get("Name") or "").lstrip("/").strip()
        if service_name:
            running_services[service_name] = normalize_running_service(inspect_doc)

    running_services = dict(sorted(running_services.items()))
    all_services = sorted(set(desired_services) | set(running_services))
    services_changed = [
        svc for svc in all_services if desired_services.get(svc) != running_services.get(svc)
    ]

    running_yaml = yaml.safe_dump({"services": running_services}, sort_keys=True)
    desired_yaml = yaml.safe_dump({"services": desired_services}, sort_keys=True)
    diff_lines = list(
        difflib.unified_diff(
            running_yaml.splitlines(),
            desired_yaml.splitlines(),
            fromfile=f"running/{project}",
            tofile=compose_label,
            lineterm="",
        )
    )
    unified_diff = "\n".join(diff_lines)
    has_changes = bool(services_changed)
    redacted_envs = _collect_redacted_env_keys(desired_services, running_services)
    summary = (
        f"{len(services_changed)} service(s) changed: {', '.join(services_changed)}"
        if has_changes
        else "No configuration drift detected"
    )
    return DockerStackDiffResponse(
        project=project,
        compose_file=compose_label,
        has_changes=has_changes,
        unified_diff=unified_diff,
        summary=summary,
        services_changed=services_changed,
        redacted_envs=redacted_envs,
    )
