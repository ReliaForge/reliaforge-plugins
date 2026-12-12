"""Publish the smoke-tested suite from a serialized GitHub tag job."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tomllib
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

IMAGE = "ghcr.io/reliaforge/reliaforge"
REGISTRY = "https://ghcr.io/v2/reliaforge/reliaforge"
TOKEN_URL = "https://ghcr.io/token?service=ghcr.io&scope=repository:reliaforge/reliaforge:pull"
MANIFESTS = ", ".join(
    (
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
    )
)
STABLE = re.compile(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}")


def release_version() -> str:
    root = Path(__file__).resolve().parents[1]
    version = str(tomllib.loads((root / "pyproject.toml").read_text("utf-8"))["project"]["version"])
    if not STABLE.fullmatch(version):
        raise ValueError("Expected a stable X.Y.Z release")
    for path in [
        root / "package.json",
        *root.glob("src/reliaforge_plugins/plugins/*/ui/package.json"),
    ]:
        if json.loads(path.read_text("utf-8"))["version"] != version:
            raise ValueError(f"{path} must match suite version {version}")
    return version


def digest(tag: str, token: str) -> str | None:
    """Check the public pull path. Only a missing manifest means a tag is free."""
    request = Request(
        f"{REGISTRY}/manifests/{tag}",
        headers={"Authorization": f"Bearer {token}", "Accept": MANIFESTS},
    )
    try:
        with urlopen(request, timeout=30) as response:
            expected = "sha256:" + hashlib.sha256(response.read()).hexdigest()
            if response.status != 200 or response.headers.get("Docker-Content-Digest") != expected:
                raise RuntimeError(f"Invalid manifest for {tag}")
            return expected
    except HTTPError as exc:
        if exc.code == 404 and json.load(exc)["errors"][0]["code"] == "MANIFEST_UNKNOWN":
            return None
        raise


def newest(version: str, token: str) -> bool:
    request = Request(f"{REGISTRY}/tags/list?n=1000", headers={"Authorization": f"Bearer {token}"})
    with urlopen(request, timeout=30) as response:
        if response.headers.get("Link"):
            raise RuntimeError("Incomplete registry tag list, refusing to move latest")
        tags = json.load(response)["tags"]
    releases = [str(tag).removeprefix("v") for tag in tags]
    return not any(
        tuple(map(int, tag.split("."))) > tuple(map(int, version.split(".")))
        for tag in releases
        if STABLE.fullmatch(tag)
    )


def docker(*args: str) -> str:
    return subprocess.check_output(["docker", *args], text=True).strip()


def verify_source(image: str, version: str, revision: str) -> None:
    labels = json.loads(docker("image", "inspect", "--format", "{{json .Config.Labels}}", image))
    if (
        labels.get("org.opencontainers.image.revision") != revision
        or labels.get("org.opencontainers.image.version") != version
    ):
        raise RuntimeError(f"Image source mismatch for {image}")


def publish(version: str, revision: str, token: str) -> str:
    # Publish the commit tag first. It is the recovery point after a partial push.
    anchor = f"sha-{revision[:7]}"
    target = digest(anchor, token)
    aliases = (version, f"v{version}")
    for tag in aliases:
        existing = digest(tag, token)
        if existing is not None and existing != target:
            raise RuntimeError(f"Refusing to overwrite {tag} at {existing}")
    if target is None:
        verify_source(f"{IMAGE}:smoke", version, revision)
        docker("tag", f"{IMAGE}:smoke", f"{IMAGE}:{anchor}")
        docker("push", f"{IMAGE}:{anchor}")
        target = digest(anchor, token)
        if target is None:
            raise RuntimeError(f"Missing remote digest for {anchor}")
    else:
        docker("pull", f"{IMAGE}@{target}")
        verify_source(f"{IMAGE}@{target}", version, revision)
    for tag in (*aliases, "latest"):
        if tag == "latest" and not newest(version, token):
            continue
        existing = digest(tag, token)
        if existing == target:
            continue
        if existing is not None and tag != "latest":
            raise RuntimeError(f"Refusing to overwrite {tag} at {existing}")
        docker(
            "buildx",
            "imagetools",
            "create",
            "--prefer-index=false",
            "--tag",
            f"{IMAGE}:{tag}",
            f"{IMAGE}@{target}",
        )
        if digest(tag, token) != target:
            raise RuntimeError(f"Registry verification failed for {tag}")
    return target


def main() -> None:
    version = release_version()
    revision = os.environ["GITHUB_SHA"]
    if (
        os.environ["GITHUB_EVENT_NAME"] != "push"
        or os.environ["GITHUB_REF"] != f"refs/tags/v{version}"
        or not re.fullmatch("[0-9a-f]{40}", revision)
    ):
        raise ValueError("Expected a matching release tag push")
    with urlopen(TOKEN_URL, timeout=30) as response:
        token = json.load(response)["token"]
    result = publish(version, revision, token)
    print(f"{IMAGE}:{version} -> {result}")
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
        summary.write(f"Verified `{IMAGE}:{version}` and `v{version}` at `{IMAGE}@{result}`\n")


if __name__ == "__main__":
    main()
