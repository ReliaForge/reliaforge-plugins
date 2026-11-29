"""Unit tests for Prometheus Top-N, PromQL explore, targets, and rules helpers."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from reliaforge_plugins.plugins.observability.prom_explore import (
    PrometheusRuleItem,
    PromqlExploreMode,
    PromqlExploreRange,
    PromqlExploreSeries,
    ScrapeTargetItem,
    TopConsumerItem,
    execute_promql_explore,
    fetch_prometheus_rules,
    fetch_scrape_targets,
    fetch_top_consumers,
    sanitize_endpoint_url,
)


def test_models_are_frozen_and_forbid_extra() -> None:
    item = TopConsumerItem(
        rank=1,
        namespace="monitoring",
        target="prom-0",
        value=100.0,
        display_value="100.0 MiB",
        bar_ratio=1.5,
    )
    assert item.bar_ratio == 1.0

    low_item = TopConsumerItem(
        rank=2,
        namespace="monitoring",
        target="prom-1",
        value=0.0,
        display_value="0.0 MiB",
        bar_ratio=-0.5,
    )
    assert low_item.bar_ratio == 0.0

    with pytest.raises(ValidationError):
        TopConsumerItem(
            rank=1,
            namespace="default",
            target="web-0",
            value=1.0,
            display_value="1",
            bar_ratio=float("nan"),
        )

    with pytest.raises(ValidationError):
        TopConsumerItem(
            rank=1,
            namespace="default",
            target="web-0",
            value=1.0,
            display_value="1",
            bar_ratio=0.5,
            extra_field="nope",  # type: ignore[call-arg]
        )

    with pytest.raises(ValidationError):
        item.rank = 2  # type: ignore[misc]

    series = PromqlExploreSeries(name="up", labels={"__name__": "up"}, points=[])
    assert series.instant_value is None

    target = ScrapeTargetItem(
        job="node",
        instance="203.0.113.10:9100",
        endpoint="https://prometheus.example.com/metrics",
        state="up",
        last_scrape_duration_ms=12.5,
        last_error="",
    )
    assert target.state == "up"

    rule = PrometheusRuleItem(
        group="alerts",
        name="HighLoad",
        kind="alerting",
        state="inactive",
        severity="warning",
        duration_seconds=300,
        active_count=0,
        expr="up == 0",
        summary="target down",
        health="ok",
        evaluation_ms=1.2,
    )
    assert rule.kind == "alerting"


def test_sanitize_endpoint_url_strips_userinfo_query_fragment_and_handles_ipv6() -> None:
    assert sanitize_endpoint_url("") == ""
    assert sanitize_endpoint_url("   ") == ""
    assert sanitize_endpoint_url("not-a-url") == ""
    assert sanitize_endpoint_url("http://[::1") == ""
    assert sanitize_endpoint_url("http://:9090/metrics") == ""

    assert (
        sanitize_endpoint_url(
            "https://svc:example-token-placeholder@example.com:9090/metrics?a=1#frag"
        )
        == "https://example.com:9090/metrics"
    )
    assert (
        sanitize_endpoint_url("https://prometheus.example.com:9090/metrics?a=1#frag")
        == "https://prometheus.example.com:9090/metrics"
    )
    assert (
        sanitize_endpoint_url(
            "http://admin:example-pass-placeholder@[2001:db8::1]:9100/metrics?x=2"
        )
        == "http://[2001:db8::1]:9100/metrics"
    )
    assert (
        sanitize_endpoint_url("http://[2001:db8::2]/metrics#top") == "http://[2001:db8::2]/metrics"
    )
    assert sanitize_endpoint_url("https://203.0.113.20") == "https://203.0.113.20"
    assert (
        sanitize_endpoint_url("http://user:example-pass-placeholder@203.0.113.21:badport/metrics")
        == "http://203.0.113.21:badport/metrics"
    )


async def test_fetch_top_consumers_queries_formats_sorts_and_clamps() -> None:
    calls: list[tuple[str, dict[str, str] | None]] = []

    async def fake_request(path: str, params: dict[str, str] | None) -> dict[str, Any]:
        calls.append((path, params))
        query = (params or {}).get("query", "")
        if "container_memory_working_set_bytes" in query:
            return {
                "status": "success",
                "data": {
                    "result": [
                        {
                            "metric": {"namespace": "app", "pod": "api-0"},
                            "value": [100, "402653184"],
                        },
                        {
                            "metric": {"namespace": "db", "pod": "pg-0"},
                            "value": [100, "1524713390"],
                        },
                        {"metric": {"namespace": "bad", "pod": "neg"}, "value": [100, "-10"]},
                        {"metric": {"namespace": "bad", "pod": "nan"}, "value": [100, "NaN"]},
                        {"metric": {"namespace": "bad", "pod": "inf"}, "value": [100, "+Inf"]},
                        {"metric": {"namespace": "bad", "pod": "bool"}, "value": [100, True]},
                        {"metric": {"namespace": "bad", "pod": "short"}, "value": [100]},
                    ]
                },
            }
        if "container_cpu_usage_seconds_total" in query:
            return {
                "status": "success",
                "data": {
                    "result": [
                        {"metric": {"namespace": "app", "pod": "worker-0"}, "value": [100, "0.25"]},
                        {"metric": {"namespace": "app", "pod": "ml-0"}, "value": [100, "1.5"]},
                    ]
                },
            }
        if "kube_pod_container_status_restarts_total" in query:
            return {
                "status": "success",
                "data": {
                    "result": [
                        {"metric": {"namespace": "zero", "pod": "p0"}, "value": [100, "0"]},
                        {"metric": {"namespace": "zero", "pod": "p1"}, "value": [100, "0"]},
                    ]
                },
            }
        return {
            "status": "success",
            "data": {
                "result": [
                    {
                        "metric": {
                            "nodename": "node-a",
                            "mountpoint": "/var/lib/data",
                            "instance": "203.0.113.5:9100",
                        },
                        "value": [100, "82.34"],
                    },
                    {
                        "metric": {"instance": "203.0.113.6:9100", "device": "/dev/sda1"},
                        "value": [100, "120.0"],
                    },
                    {
                        "metric": {},
                        "value": [100, "15.0"],
                    },
                ]
            },
        }

    resp = await fetch_top_consumers(fake_request, limit=50)
    assert resp.configured is True
    assert resp.limit == 25
    assert len(calls) == 4
    assert all(path == "/api/v1/query" for path, _ in calls)
    assert all("topk(25," in (params or {})["query"] for _, params in calls)

    assert [(i.rank, i.namespace, i.target, i.display_value) for i in resp.memory_pods] == [
        (1, "db", "pg-0", "1.42 GiB"),
        (2, "app", "api-0", "384.0 MiB"),
    ]
    assert resp.memory_pods[0].bar_ratio == 1.0
    assert resp.memory_pods[1].bar_ratio == pytest.approx(402653184 / 1524713390)

    assert [(i.rank, i.target, i.display_value) for i in resp.cpu_pods] == [
        (1, "ml-0", "1.50 cores"),
        (2, "worker-0", "250m"),
    ]
    assert resp.cpu_pods[0].bar_ratio == 1.0
    assert resp.cpu_pods[1].bar_ratio == pytest.approx(0.25 / 1.5)

    assert [(i.rank, i.target, i.display_value, i.bar_ratio) for i in resp.pod_restarts_24h] == [
        (1, "p0", "0", 0.0),
        (2, "p1", "0", 0.0),
    ]

    assert [
        (i.rank, i.namespace, i.target, i.display_value, i.bar_ratio) for i in resp.filesystem_usage
    ] == [
        (1, "203.0.113.6:9100", "/dev/sda1", "120.0%", 1.0),
        (2, "node-a", "/var/lib/data", "82.3%", pytest.approx(0.8234)),
        (3, "node", "/", "15.0%", pytest.approx(0.15)),
    ]


async def test_fetch_top_consumers_clamps_low_limit_and_handles_empty_results() -> None:
    async def empty_request(path: str, params: dict[str, str] | None) -> dict[str, Any]:
        _ = (path, params)
        return {"status": "success", "data": {"result": "invalid"}}

    resp = await fetch_top_consumers(empty_request, limit=0)
    assert resp.limit == 1
    assert resp.memory_pods == []
    assert resp.cpu_pods == []
    assert resp.pod_restarts_24h == []
    assert resp.filesystem_usage == []


async def test_execute_promql_explore_validation_and_modes() -> None:
    async def never_called(path: str, params: dict[str, str] | None) -> dict[str, Any]:
        raise AssertionError(f"Unexpected call: {path} {params}")

    with pytest.raises(ValueError, match="PromQL query must not be empty"):
        await execute_promql_explore(never_called, query="   ")

    with pytest.raises(ValueError, match="PromQL query exceeds 1000 characters"):
        await execute_promql_explore(never_called, query="u" * 1001)

    bad_mode: PromqlExploreMode = "invalid"  # type: ignore[assignment]
    with pytest.raises(ValueError, match="Unsupported PromQL explore mode"):
        await execute_promql_explore(never_called, query="up", mode=bad_mode)

    bad_range: PromqlExploreRange = "7d"  # type: ignore[assignment]
    with pytest.raises(ValueError, match="Unsupported PromQL explore range"):
        await execute_promql_explore(never_called, query="up", time_range=bad_range)

    range_calls: list[tuple[str, dict[str, str] | None]] = []

    async def range_request(path: str, params: dict[str, str] | None) -> dict[str, Any]:
        range_calls.append((path, params))
        return {
            "status": "success",
            "data": {
                "resultType": "matrix",
                "result": [
                    {
                        "metric": {
                            "__name__": "http_requests_total",
                            "status": "200",
                            "method": "GET",
                        },
                        "values": [
                            [1732708500, "10.0"],
                            [1732708560, "NaN"],
                            [1732708620, "20.5"],
                            ["bad", "1.0"],
                            [1732708680],
                        ],
                    },
                    {
                        "metric": {"namespace": "default"},
                        "values": [[1732708500, "bad"]],
                    },
                    {
                        "metric": {},
                        "values": "not-a-list",
                    },
                ],
            },
        }

    range_res = await execute_promql_explore(
        range_request,
        query="  up  ",
        mode="range",
        time_range="15m",
    )
    assert range_res.configured is True
    assert range_res.query == "up"
    assert range_res.mode == "range"
    assert range_res.range == "15m"
    assert range_res.result_type == "matrix"
    assert range_res.truncated is False
    assert range_res.duration_ms >= 0.0
    assert range_calls[0][0] == "/api/v1/query_range"
    assert range_calls[0][1] is not None and range_calls[0][1]["step"] == "15"
    assert len(range_res.series) == 3

    s0 = range_res.series[0]
    assert s0.name == 'http_requests_total{method="GET",status="200"}'
    assert len(s0.points) == 2
    assert s0.instant_value is None
    assert s0.min_value == 10.0
    assert s0.max_value == 20.5
    assert s0.last_value == 20.5

    s1 = range_res.series[1]
    assert s1.name == '{namespace="default"}'
    assert s1.points == []
    assert s1.min_value is None

    s2 = range_res.series[2]
    assert s2.name == "series"
    assert s2.points == []


async def test_execute_promql_explore_truncation_and_instant_variants() -> None:
    async def many_series_request(path: str, params: dict[str, str] | None) -> dict[str, Any]:
        _ = (path, params)
        return {
            "status": "success",
            "data": {
                "resultType": "matrix",
                "result": [
                    {
                        "metric": {"__name__": "up", "id": f"{idx:02d}"},
                        "values": [[1732700000 + pt * 15, str(float(pt))] for pt in range(150)],
                    }
                    for idx in range(25)
                ],
            },
        }

    trunc_res = await execute_promql_explore(
        many_series_request,
        query="up",
        mode="range",
        time_range="24h",
    )
    assert trunc_res.truncated is True
    assert len(trunc_res.series) == 20
    assert len(trunc_res.series[0].points) == 120
    assert trunc_res.series[0].points[0].time == 1732700000
    assert trunc_res.series[0].points[-1].time == 1732700000 + 149 * 15
    assert trunc_res.series[0].last_value == 149.0

    async def instant_vector_request(path: str, params: dict[str, str] | None) -> dict[str, Any]:
        assert path == "/api/v1/query"
        assert params == {"query": "up"}
        return {
            "status": "success",
            "data": {
                "resultType": "vector",
                "result": [
                    {"metric": {"__name__": "up"}, "value": [1732708800, "1"]},
                    {"metric": {"__name__": "up", "job": "down"}, "value": [1732708800, "NaN"]},
                ],
            },
        }

    vec_res = await execute_promql_explore(instant_vector_request, query="up", mode="instant")
    assert vec_res.result_type == "vector"
    assert vec_res.truncated is False
    assert vec_res.series[0].name == "up"
    assert vec_res.series[0].instant_value == 1.0
    assert vec_res.series[0].points == []
    assert vec_res.series[1].instant_value is None

    async def instant_scalar_request(path: str, params: dict[str, str] | None) -> dict[str, Any]:
        _ = (path, params)
        return {
            "status": "success",
            "data": {"resultType": "scalar", "result": [1732708800, "42.5"]},
        }

    scalar_res = await execute_promql_explore(instant_scalar_request, query="42.5", mode="instant")
    assert scalar_res.result_type == "scalar"
    assert len(scalar_res.series) == 1
    assert scalar_res.series[0].name == "scalar"
    assert scalar_res.series[0].instant_value == 42.5

    async def instant_matrix_request(path: str, params: dict[str, str] | None) -> dict[str, Any]:
        _ = (path, params)
        return {
            "status": "success",
            "data": {
                "resultType": "matrix",
                "result": [{"metric": {"__name__": "up"}, "values": [[1732708800, "3.0"]]}],
            },
        }

    mat_instant = await execute_promql_explore(
        instant_matrix_request,
        query="up[5m]",
        mode="instant",
    )
    assert mat_instant.series[0].instant_value == 3.0

    async def weird_result_request(path: str, params: dict[str, str] | None) -> dict[str, Any]:
        _ = (path, params)
        return {"status": "success", "data": {"resultType": "string", "result": [1732708800, "hi"]}}

    weird_res = await execute_promql_explore(weird_result_request, query='"hi"', mode="instant")
    assert weird_res.series == []

    async def malformed_results_request(path: str, params: dict[str, str] | None) -> dict[str, Any]:
        _ = (path, params)
        return {"status": "success", "data": {"resultType": "vector", "result": "bad"}}

    bad_vec = await execute_promql_explore(malformed_results_request, query="up", mode="instant")
    assert bad_vec.series == []

    async def bad_scalar_request(path: str, params: dict[str, str] | None) -> dict[str, Any]:
        _ = (path, params)
        return {"status": "success", "data": {"resultType": "scalar", "result": "bad"}}

    bad_scalar = await execute_promql_explore(bad_scalar_request, query="1", mode="instant")
    assert bad_scalar.series == []

    async def bad_matrix_request(path: str, params: dict[str, str] | None) -> dict[str, Any]:
        _ = (path, params)
        return {"status": "success", "data": {"resultType": "matrix", "result": "bad"}}

    bad_matrix = await execute_promql_explore(bad_matrix_request, query="up", mode="range")
    assert bad_matrix.series == []


async def test_fetch_scrape_targets_normalizes_and_sorts_down_first() -> None:
    calls: list[tuple[str, dict[str, str] | None]] = []

    async def fake_request(path: str, params: dict[str, str] | None) -> dict[str, Any]:
        calls.append((path, params))
        return {
            "status": "success",
            "data": {
                "activeTargets": [
                    "skip-non-mapping",
                    {
                        "labels": {"job": "kubelet", "instance": "203.0.113.11:10250"},
                        "scrapePool": "kubelet-pool",
                        "scrapeUrl": (
                            "https://sa:example-token-placeholder@203.0.113.11:10250"
                            "/metrics/cadvisor?format=prom#x"
                        ),
                        "health": "up",
                        "lastScrapeDuration": 0.01234,
                        "lastError": "",
                    },
                    {
                        "labels": {"instance": "203.0.113.12:9100"},
                        "scrapePool": "node-exporter",
                        "scrapeUrl": "http://203.0.113.12:9100/metrics",
                        "health": "down",
                        "lastScrapeDuration": 0.5,
                        "lastError": "connection refused",
                    },
                    {
                        "labels": {"job": "blackbox", "instance": "203.0.113.13:9115"},
                        "scrapeUrl": "http://[2001:db8::5]:9115/probe?target=a",
                        "health": "starting",
                        "lastScrapeDuration": -1.0,
                        "lastError": None,
                    },
                ]
            },
        }

    resp = await fetch_scrape_targets(fake_request)
    assert calls == [("/api/v1/targets", {"state": "active"})]
    assert resp.configured is True
    assert resp.total == 3
    assert resp.up == 1
    assert resp.down == 1
    assert [t.state for t in resp.targets] == ["down", "unknown", "up"]
    assert resp.targets[0].job == "node-exporter"
    assert resp.targets[0].last_scrape_duration_ms == 500.0
    assert resp.targets[0].last_error == "connection refused"
    assert resp.targets[1].endpoint == "http://[2001:db8::5]:9115/probe"
    assert resp.targets[1].last_scrape_duration_ms == 0.0
    assert resp.targets[2].endpoint == "https://203.0.113.11:10250/metrics/cadvisor"
    assert resp.targets[2].last_scrape_duration_ms == 12.34


async def test_fetch_prometheus_rules_parses_sorts_and_counts() -> None:
    calls: list[tuple[str, dict[str, str] | None]] = []

    async def fake_request(path: str, params: dict[str, str] | None) -> dict[str, Any]:
        calls.append((path, params))
        return {
            "status": "success",
            "data": {
                "groups": [
                    "skip-group",
                    {
                        "name": "k8s-rules",
                        "rules": [
                            "skip-rule",
                            {
                                "type": "recording",
                                "name": "namespace:cpu:sum",
                                "query": "sum by (namespace) (rate(cpu[5m]))",
                                "health": "ok",
                                "evaluationTime": 0.0042,
                                "labels": {"severity": "ignored"},
                            },
                            {
                                "type": "alerting",
                                "name": "TargetDown",
                                "state": "inactive",
                                "query": "up == 0",
                                "duration": -5,
                                "labels": "not-a-mapping",
                                "annotations": {"description": "Target unreachable"},
                                "alerts": [],
                                "health": "ok",
                                "evaluationTime": 0.002,
                            },
                            {
                                "type": "alerting",
                                "name": "HighLatency",
                                "state": "pending",
                                "query": "p95 > 1",
                                "duration": "120",
                                "labels": {"severity": "warning"},
                                "annotations": {"summary": "Latency elevated"},
                                "alerts": [{"state": "pending"}],
                                "health": "ok",
                                "evaluationTime": 0.0055,
                            },
                            {
                                "type": "alerting",
                                "name": "PodCrashLoop",
                                "state": "firing",
                                "query": "restarts > 0",
                                "duration": 60,
                                "labels": {"severity": "critical"},
                                "annotations": {"summary": "Pod restarting"},
                                "alerts": [{"state": "firing"}, {"state": "firing"}],
                                "health": "ok",
                                "evaluationTime": 0.011,
                            },
                            {
                                "type": "unknown",
                                "name": "IgnoredRule",
                            },
                        ],
                    },
                    {"name": "empty-group", "rules": "invalid"},
                ]
            },
        }

    resp = await fetch_prometheus_rules(fake_request)
    assert calls == [("/api/v1/rules", None)]
    assert resp.configured is True
    assert resp.groups_count == 2
    assert resp.firing_count == 1
    assert resp.pending_count == 1
    assert resp.healthy_count == 1
    assert resp.recording_count == 1
    assert [r.state for r in resp.rules] == ["firing", "pending", "inactive", "recording"]

    firing, pending, healthy, recording = resp.rules
    assert (firing.name, firing.severity, firing.active_count, firing.evaluation_ms) == (
        "PodCrashLoop",
        "critical",
        2,
        11.0,
    )
    assert (pending.duration_seconds, pending.summary) == (120, "Latency elevated")
    assert (healthy.severity, healthy.duration_seconds, healthy.summary) == (
        "none",
        0,
        "Target unreachable",
    )
    assert (recording.kind, recording.severity, recording.duration_seconds, recording.summary) == (
        "recording",
        "",
        0,
        "",
    )


async def test_fetch_prometheus_rules_and_targets_handle_missing_lists() -> None:
    async def fake_request(path: str, params: dict[str, str] | None) -> dict[str, Any]:
        _ = (path, params)
        return {"status": "success", "data": {}}

    rules_resp = await fetch_prometheus_rules(fake_request)
    assert rules_resp.groups_count == 0
    assert rules_resp.rules == []
    assert rules_resp.firing_count == 0
    assert rules_resp.healthy_count == 0

    targets_resp = await fetch_scrape_targets(fake_request)
    assert targets_resp.configured is True
    assert targets_resp.total == 0
    assert targets_resp.up == 0
    assert targets_resp.down == 0
    assert targets_resp.targets == []
