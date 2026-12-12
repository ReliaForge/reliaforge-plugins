"""Regression checks for GHCR release and retry behavior, without Docker or network I/O."""

import io
import json
from email.message import Message
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

import pytest
import yaml

from scripts import release_image as release

VERSION = "1.2.3"
REVISION = "ab" * 20
ANCHOR = f"sha-{REVISION[:7]}"
DIGEST = "sha256:" + "a" * 64
OTHER = "sha256:" + "b" * 64


def test_workflow_only_publishes_tested_tags() -> None:
    root = Path(__file__).resolve().parents[1]
    workflow = yaml.safe_load((root / ".github/workflows/ci-and-publish.yml").read_text("utf-8"))
    assert workflow["permissions"] == {"contents": "read"}
    publisher = workflow["jobs"]["publish-ghcr"]
    assert publisher["if"] == "github.event_name == 'push' && github.ref_type == 'tag'"
    assert set(publisher["needs"]) == {"image", "quality"}
    assert publisher["concurrency"]["cancel-in-progress"] is False
    for name in ("quality", "image"):
        steps = workflow["jobs"][name]["steps"]
        for index, source in enumerate(("BACKEND_SHA", "FRONTEND_SHA")):
            assert steps[index]["with"]["ref"] == "${{ env." + source + " }}"
            assert len(workflow["env"][source]) == 40
    assert release.release_version()


@pytest.mark.parametrize(
    ("event", "ref"),
    [
        ("push", "refs/heads/main"),
        ("workflow_dispatch", "refs/tags/v1.2.3"),
        ("push", "refs/tags/v1.2.4"),
        ("pull_request", "refs/pull/1/merge"),
    ],
)
def test_reject_unmatched_events(event: str, ref: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_SHA", REVISION)
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    monkeypatch.setenv("GITHUB_REF", ref)
    with patch.object(release, "release_version", return_value=VERSION), pytest.raises(ValueError):
        release.main()


def test_only_missing_manifest_is_safe_to_create() -> None:
    for status, code in [(403, "DENIED"), (404, "NAME_UNKNOWN"), (500, "MANIFEST_UNKNOWN")]:
        body = io.BytesIO(json.dumps({"errors": [{"code": code}]}).encode())
        error = HTTPError("https://example.com", status, code, Message(), body)
        with patch.object(release, "urlopen", side_effect=error), pytest.raises(HTTPError):
            release.digest(VERSION, "test")
    missing = io.BytesIO(b'{"errors":[{"code":"MANIFEST_UNKNOWN"}]}')
    with patch.object(release, "urlopen", side_effect=HTTPError("", 404, "", Message(), missing)):
        assert release.digest(VERSION, "test") is None


@pytest.mark.parametrize("prereleased", [False, True])
def test_publish_resume_and_rerun(prereleased: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    tags = {"latest": OTHER, "1.2.2": OTHER}
    if prereleased:
        tags.update({ANCHOR: DIGEST, VERSION: DIGEST})
    writes: list[str] = []

    def docker(*args: str) -> str:
        if args[0] == "push":
            assert args[1] == f"{release.IMAGE}:{ANCHOR}"
            writes.append(ANCHOR)
            tags[ANCHOR] = DIGEST
        elif args[0] == "buildx":
            assert args[-1] == f"{release.IMAGE}@{DIGEST}"
            tag = args[-2].split(":")[-1]
            writes.append(tag)
            tags[tag] = DIGEST
        elif args[0] == "image":
            return json.dumps(
                {
                    "org.opencontainers.image.revision": REVISION,
                    "org.opencontainers.image.version": VERSION,
                }
            )
        else:
            assert args[0] in {"tag", "pull"}
        return ""

    monkeypatch.setattr(release, "docker", docker)
    monkeypatch.setattr(release, "digest", lambda tag, token: tags.get(tag))
    monkeypatch.setattr(release, "newest", lambda version, token: True)
    assert release.publish(VERSION, REVISION, "test") == DIGEST
    assert writes == ([] if prereleased else [ANCHOR, VERSION]) + ["v1.2.3", "latest"]
    assert tags["1.2.2"] == OTHER
    writes.clear()
    assert release.publish(VERSION, REVISION, "test") == DIGEST
    assert writes == []
    tags["latest"] = OTHER
    monkeypatch.setattr(release, "newest", lambda version, token: False)
    assert release.publish(VERSION, REVISION, "test") == DIGEST
    assert writes == []


@pytest.mark.parametrize("anchor", [None, DIGEST])
def test_conflicting_version_stops_before_any_push(anchor: str | None) -> None:
    with (
        patch.object(release, "digest", side_effect=[anchor, None, OTHER]),
        patch.object(release, "docker") as docker,
        pytest.raises(RuntimeError, match="overwrite"),
    ):
        release.publish(VERSION, REVISION, "test")
    docker.assert_not_called()


def test_reject_commit_prefix_collision() -> None:
    with (
        patch.object(release, "digest", return_value=DIGEST),
        patch.object(release, "docker", return_value="{}"),
        pytest.raises(RuntimeError, match="source mismatch"),
    ):
        release.publish(VERSION, REVISION, "test")


def test_older_release_cannot_roll_back_latest() -> None:
    response = MagicMock()
    response.headers = {}
    response.read.return_value = b'{"tags":["latest","v1.10.0","1.2.3","sha-abc1234"]}'
    with patch.object(release, "urlopen") as request:
        request.return_value.__enter__.return_value = response
        assert not release.newest("1.2.3", "test")
        assert release.newest("1.10.0", "test")
