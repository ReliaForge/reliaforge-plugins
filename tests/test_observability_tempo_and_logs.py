"""Unit tests for Tempo TraceQL/OTLP parsing and Loki log enrichment helpers."""

from __future__ import annotations

import base64
from typing import Any

import pytest
from pydantic import ValidationError

from reliaforge_plugins.plugins.observability.log_enrich import (
    LogVolumeBucket,
    bucket_log_entries,
    build_loki_volume_query,
    extract_log_level,
    extract_trace_id,
    normalize_log_level,
    parse_loki_volume_matrix,
)
from reliaforge_plugins.plugins.observability.tempo import (
    TraceDetailResponse,
    TraceSearchResponse,
    TraceServicesResponse,
    TraceSpanItem,
    TraceSummaryItem,
    build_tempo_search_params,
    decode_otlp_id,
    parse_tempo_search,
    parse_tempo_services,
    parse_tempo_trace,
    validate_trace_id,
)


def _b64(hex_str: str) -> str:
    return base64.b64encode(bytes.fromhex(hex_str)).decode("ascii")


def _b64_url(hex_str: str) -> str:
    return base64.urlsafe_b64encode(bytes.fromhex(hex_str)).decode("ascii")


def test_models_are_frozen_and_forbid_extra() -> None:
    svc = TraceServicesResponse(configured=True, services=["api"])
    summary = TraceSummaryItem(
        trace_id="0123456789abcdef0123456789abcdef",
        root_service="api",
        root_operation="GET /items",
        start_time="2026-11-28T12:00:00.000Z",
        duration_ms=12.5,
        span_count=2,
        error_count=0,
    )
    search_resp = TraceSearchResponse(configured=True, traces=[summary])
    span = TraceSpanItem(
        span_id="0123456789abcdef",
        parent_span_id=None,
        depth=0,
        service_name="api",
        operation_name="GET /items",
        start_offset_ms=0.0,
        duration_ms=12.5,
        status="ok",
        status_message="",
        attributes={"http.method": "GET"},
    )
    detail = TraceDetailResponse(
        trace_id="0123456789abcdef0123456789abcdef",
        start_time="2026-11-28T12:00:00.000Z",
        duration_ms=12.5,
        span_count=1,
        error_count=0,
        services=["api"],
        spans=[span],
    )
    bucket = LogVolumeBucket(timestamp=1700000000, total=5, error=1, warn=1, info=3)

    assert span.k8s_namespace is None
    assert span.k8s_pod is None
    assert search_resp.traces[0].root_service == "api"
    assert detail.spans[0].span_id == "0123456789abcdef"

    with pytest.raises(ValidationError):
        svc.configured = False  # type: ignore[misc]
    with pytest.raises(ValidationError):
        TraceServicesResponse(configured=True, services=[], extra_field="bad")  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        bucket.total = 9  # type: ignore[misc]
    with pytest.raises(ValidationError):
        LogVolumeBucket(timestamp=1, total=0, error=0, warn=0, info=0, bad=1)  # type: ignore[call-arg]


def test_parse_tempo_services_supports_v1_v2_and_invalid() -> None:
    v1 = {"tagValues": ["svc-b", "svc-a", " ", "svc-a", 123]}
    assert parse_tempo_services(v1) == ["svc-a", "svc-b"]

    v2 = {
        "tagValues": [
            {"type": "string", "value": "web"},
            {"type": "string", "value": "api"},
            {"type": "string", "value": "  "},
            {"type": "string", "value": None},
        ]
    }
    assert parse_tempo_services(v2) == ["api", "web"]
    assert parse_tempo_services({}) == []
    assert parse_tempo_services({"tagValues": "not-a-list"}) == []


def test_decode_otlp_id_hex_base64_urlsafe_and_fallback() -> None:
    hex32 = "00112233445566778899aabbccddeeff"
    hex16 = "ffeeddccbbaa9988"

    assert decode_otlp_id(None) == ""
    assert decode_otlp_id("   ") == ""
    assert decode_otlp_id(hex32.upper()) == hex32
    assert decode_otlp_id(hex16.upper()) == hex16
    assert decode_otlp_id(_b64(hex32)) == hex32
    assert decode_otlp_id(_b64(hex16)) == hex16
    assert decode_otlp_id(_b64_url("fbffefdfcfbfaf9f8f7f6f5f4f3f2f1f")) == (
        "fbffefdfcfbfaf9f8f7f6f5f4f3f2f1f"
    )
    assert decode_otlp_id(_b64_url("fbfefdfcfbfaf9f8")) == "fbfefdfcfbfaf9f8"
    # Mixed standard + urlsafe chars or wrong decoded byte length fall back cleanly
    assert decode_otlp_id("AQIDBA==") == "AQIDBA=="
    assert decode_otlp_id("abc+def-ghi=") == "abc+def-ghi="
    assert decode_otlp_id(" not-base64! ") == "not-base64!"
    assert decode_otlp_id(12345) == "12345"


def test_validate_trace_id() -> None:
    assert validate_trace_id("  0123456789ABCDEF0123456789ABCDEF ") == (
        "0123456789abcdef0123456789abcdef"
    )
    assert validate_trace_id("0123456789abcdef") == "0123456789abcdef"
    for invalid in ("", "   ", "0123456789abcde", "0" * 33, "0123456789abcdeg"):
        with pytest.raises(ValueError, match="Invalid trace_id format"):
            validate_trace_id(invalid)


def test_build_tempo_search_params() -> None:
    base = build_tempo_search_params(now_seconds=1_700_003_600)
    assert base == {"start": "1700000000", "end": "1700003600", "limit": "20"}

    filtered = build_tempo_search_params(
        service='svc-"a"\\b',
        status_filter="error",
        min_duration_ms=50,
        max_duration_ms=500,
        time_range="24h",
        limit=500,
        now_seconds=1_700_086_400,
    )
    assert filtered["start"] == "1700000000"
    assert filtered["end"] == "1700086400"
    assert filtered["limit"] == "100"
    assert filtered["minDuration"] == "50ms"
    assert filtered["maxDuration"] == "500ms"
    assert filtered["q"] == r'{ resource.service.name="svc-\"a\"\\b" && status=error }'

    ok_params = build_tempo_search_params(
        service="   ",
        status_filter="ok",
        min_duration_ms=-5,
        max_duration_ms=0,
        time_range="15m",
        limit=0,
        now_seconds=1_700_000_900,
    )
    assert ok_params["start"] == "1700000000"
    assert ok_params["limit"] == "1"
    assert "minDuration" not in ok_params
    assert ok_params["maxDuration"] == "0ms"
    assert ok_params["q"] == "{ status!=error }"

    live_now = build_tempo_search_params(time_range="6h")
    assert int(live_now["end"]) - int(live_now["start"]) == 6 * 3600

    with pytest.raises(ValueError, match="Unsupported trace time_range"):
        build_tempo_search_params(time_range="7d")  # type: ignore[arg-type]


def test_parse_tempo_search_handles_spansets_and_fallbacks() -> None:
    payload: dict[str, Any] = {
        "traces": [
            "skip-non-mapping",
            {"rootServiceName": "missing-id"},
            {
                "traceID": "0123456789ABCDEF0123456789ABCDEF",
                "rootServiceName": "api",
                "rootTraceName": "GET /health",
                "startTimeUnixNano": "1732708800123000000",
                "durationMs": 42,
            },
            {
                "traceID": _b64("aaaabbbbccccdddd1111222233334444"),
                "rootServiceName": "checkout",
                "rootTraceName": "POST /pay",
                "startTimeUnixNano": 1732708800000000000,
                "durationMs": 125.5,
                "spanSets": [
                    {
                        "matched": 4,
                        "spans": [
                            {"spanID": "1111111111111111", "status": "error"},
                            {
                                "spanID": "2222222222222222",
                                "attributes": [
                                    {"key": "error", "value": {"boolValue": True}},
                                ],
                            },
                        ],
                    },
                    {
                        "matched": 1,
                        "spans": [
                            "ignore-bad",
                            {"spanID": "1111111111111111", "status": {"code": 2}},
                            {"spanID": "3333333333333333", "status": {"code": "STATUS_CODE_OK"}},
                        ],
                    },
                ],
            },
            {
                "traceID": "9999888877776666",
                "rootServiceName": "worker",
                "rootTraceName": "job",
                "startTimeUnixNano": "not-an-int",
                "durationMs": True,
                "spanSet": {"matched": 0, "spans": []},
            },
        ]
    }

    items = parse_tempo_search(payload)
    assert len(items) == 3
    assert items[0].trace_id == "0123456789abcdef0123456789abcdef"
    assert items[0].start_time == "2024-11-27T12:00:00.123Z"
    assert items[0].span_count == 1
    assert items[0].error_count == 0

    assert items[1].trace_id == "aaaabbbbccccdddd1111222233334444"
    assert items[1].span_count == 5
    assert items[1].error_count == 2

    assert items[2].start_time == ""
    assert items[2].duration_ms == 0.0
    assert items[2].span_count == 1
    assert parse_tempo_search({}) == []


def test_parse_tempo_trace_empty_and_otlp_batches_with_redaction() -> None:
    empty = parse_tempo_trace("0123456789ABCDEF", {"batches": []})
    assert empty.trace_id == "0123456789abcdef"
    assert empty.span_count == 0
    assert empty.services == []
    assert empty.spans == []

    trace_hex = "0123456789abcdef0123456789abcdef"
    root_id = "1111111111111111"
    child_a = "2222222222222222"
    child_b = "3333333333333333"
    grand_id = "4444444444444444"

    many_attrs: list[dict[str, Any]] = [
        {
            "key": "http.request.header.authorization",
            "value": {"stringValue": "example-bearer-placeholder"},
        },
        {"key": "http.cookie", "value": {"stringValue": "example-cookie-placeholder"}},
        {"key": "auth.token", "value": {"stringValue": "example-token-placeholder"}},
        {"key": "db.password", "value": {"stringValue": "example-password-placeholder"}},
        {"key": "app.secret", "value": {"stringValue": "example-secret-placeholder"}},
        {"key": "x-api-key", "value": {"stringValue": "example-apikey-placeholder"}},
        {"key": "long.value", "value": {"stringValue": "x" * 300}},
        {"key": "status.int", "value": {"intValue": "200"}},
        {"key": "latency.double", "value": {"doubleValue": 1.25}},
        {"key": "cache.hit", "value": {"boolValue": False}},
        {
            "key": "tags",
            "value": {"arrayValue": {"values": [{"stringValue": "a"}, {"intValue": 2}]}},
        },
        {
            "key": "meta",
            "value": {
                "kvlistValue": {"values": [{"key": "region", "value": {"stringValue": "us-east"}}]}
            },
        },
    ]
    for i in range(60):
        many_attrs.append({"key": f"extra.k{i}", "value": {"stringValue": f"v{i}"}})

    payload: dict[str, Any] = {
        "batches": [
            {
                "resource": {
                    "attributes": [
                        {"key": "service.name", "value": {"stringValue": "edge-gw"}},
                        {"key": "k8s.namespace.name", "value": {"stringValue": "prod"}},
                        {"key": "k8s.pod.name", "value": {"stringValue": "edge-gw-0"}},
                    ]
                },
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "traceId": _b64(trace_hex),
                                "spanId": _b64(child_b),
                                "parentSpanId": _b64(root_id),
                                "name": "db.query",
                                "startTimeUnixNano": "1732708800050000000",
                                "endTimeUnixNano": "1732708800080000000",
                                "status": {"code": "STATUS_CODE_ERROR", "message": "timeout"},
                                "attributes": many_attrs,
                            },
                            {
                                "traceId": _b64(trace_hex),
                                "spanId": _b64(root_id),
                                "name": "HTTP GET",
                                "startTimeUnixNano": "1732708800000000000",
                                "endTimeUnixNano": "1732708800100000000",
                                "status": {"code": 1},
                                "attributes": [],
                            },
                        ]
                    }
                ],
            },
            {
                "resource": {
                    "attributes": [
                        {"key": "service.name", "value": {"stringValue": "orders"}},
                        {"key": "service.namespace", "value": {"stringValue": "shop"}},
                    ]
                },
                "instrumentationLibrarySpans": [
                    {
                        "spans": [
                            {
                                "traceId": _b64(trace_hex),
                                "spanId": _b64(grand_id),
                                "parentSpanId": _b64(child_a),
                                "name": "inventory.reserve",
                                "startTimeUnixNano": "1732708800020000000",
                                "endTimeUnixNano": "1732708800040000000",
                                "status": {},
                            },
                            {
                                "traceId": _b64(trace_hex),
                                "spanId": _b64(child_a),
                                "parentSpanId": _b64(root_id),
                                "name": "orders.create",
                                "startTimeUnixNano": "1732708800010000000",
                                "endTimeUnixNano": "1732708800045000000",
                                "status": {"code": "OK"},
                            },
                        ]
                    }
                ],
            },
        ]
    }

    detail = parse_tempo_trace(trace_hex, payload)
    assert detail.trace_id == trace_hex
    assert detail.start_time == "2024-11-27T12:00:00.000Z"
    assert detail.duration_ms == 100.0
    assert detail.span_count == 4
    assert detail.error_count == 1
    assert detail.services == ["edge-gw", "orders"]

    # Depth-first order with siblings sorted by start_ns: root -> child_a -> grand_id -> child_b
    assert [(s.span_id, s.depth) for s in detail.spans] == [
        (root_id, 0),
        (child_a, 1),
        (grand_id, 2),
        (child_b, 1),
    ]
    assert detail.spans[0].status == "ok"
    assert detail.spans[0].k8s_namespace == "prod"
    assert detail.spans[0].k8s_pod == "edge-gw-0"
    assert detail.spans[1].k8s_namespace == "shop"
    assert detail.spans[1].k8s_pod is None
    assert detail.spans[2].status == "unset"
    assert detail.spans[2].start_offset_ms == 20.0

    err_span = detail.spans[3]
    assert err_span.status == "error"
    assert err_span.status_message == "timeout"
    assert len(err_span.attributes) == 64
    assert err_span.attributes["http.request.header.authorization"] == "[REDACTED]"
    assert err_span.attributes["http.cookie"] == "[REDACTED]"
    assert err_span.attributes["auth.token"] == "[REDACTED]"
    assert err_span.attributes["db.password"] == "[REDACTED]"
    assert err_span.attributes["app.secret"] == "[REDACTED]"
    assert err_span.attributes["x-api-key"] == "[REDACTED]"
    assert len(err_span.attributes["long.value"]) == 256
    assert err_span.attributes["status.int"] == "200"
    assert err_span.attributes["latency.double"] == "1.25"
    assert err_span.attributes["cache.hit"] == "false"
    assert err_span.attributes["tags"] == '["a", "2"]'
    assert err_span.attributes["meta"] == '{"region": "us-east"}'


def test_parse_tempo_trace_resource_spans_cycle_guard_and_missing_parent() -> None:
    payload: dict[str, Any] = {
        "resourceSpans": [
            {
                "resource": {},
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "spanId": "aaaaaaaaaaaaaaaa",
                                "parentSpanId": "bbbbbbbbbbbbbbbb",
                                "name": "cycle-a",
                                "startTimeUnixNano": 200_000_000,
                                "endTimeUnixNano": 300_000_000,
                            },
                            {
                                "spanId": "bbbbbbbbbbbbbbbb",
                                "parentSpanId": "aaaaaaaaaaaaaaaa",
                                "name": "cycle-b",
                                "startTimeUnixNano": 100_000_000,
                                "endTimeUnixNano": 150_000_000,
                            },
                            {
                                "spanId": "cccccccccccccccc",
                                "parentSpanId": "9999999999999999",
                                "name": "orphan-root",
                                "startTimeUnixNano": 50_000_000,
                                "endTimeUnixNano": 40_000_000,
                                "attributes": {"custom.key": {"stringValue": "val"}},
                            },
                        ]
                    }
                ],
            }
        ]
    }

    detail = parse_tempo_trace("0123456789abcdef", payload)
    assert detail.services == ["unknown"]
    assert detail.span_count == 3
    assert [(s.operation_name, s.depth) for s in detail.spans] == [
        ("orphan-root", 0),
        ("cycle-b", 0),
        ("cycle-a", 1),
    ]
    assert detail.spans[0].duration_ms == 0.0
    assert detail.spans[0].attributes == {"custom.key": "val"}


def test_normalize_and_extract_log_level() -> None:
    assert normalize_log_level(None) is None
    assert normalize_log_level("  ") is None
    assert normalize_log_level("FATAL") == "error"
    assert normalize_log_level("crit") == "error"
    assert normalize_log_level("Warning") == "warn"
    assert normalize_log_level("notice") == "info"
    assert normalize_log_level("TRACE") == "debug"
    assert normalize_log_level("other") is None

    assert extract_log_level({"level": "unknown", "detected_level": "warn"}, "ERROR") == "warn"
    assert extract_log_level({"severity": "critical"}, "info") == "error"
    assert extract_log_level({}, '\x1b[31m{"lvl":"warning","msg":"ERROR text"}\x1b[0m') == "warn"
    assert extract_log_level({}, 'ts=123 level="err" msg="ok"') == "error"
    assert extract_log_level({}, "\x1b[33m[INFO]\x1b[0m zero error count") == "info"
    assert extract_log_level({}, "2026-11-28 FATAL panic") == "error"
    assert extract_log_level({}, "2026-11-28 WARNING disk full") == "warn"
    assert extract_log_level({}, "2026-11-28 DEBUG cache") == "debug"
    assert extract_log_level({}, "[warn] retrying request") == "warn"
    assert extract_log_level({}, "error: socket closed") == "error"
    assert extract_log_level({}, "plain message with no level") is None


def test_extract_trace_id() -> None:
    tid32 = "0123456789ABCDEF0123456789abcdef"
    tid16 = "FEDCBA9876543210"

    assert extract_trace_id({"trace_id": tid32}, "") == tid32.lower()
    assert extract_trace_id({"traceId": "too-short", "traceID": tid16}, "") == tid16.lower()
    assert (
        extract_trace_id({}, f'\x1b[32m{{"traceId": "{tid32}", "msg": "hi"}}\x1b[0m')
        == tid32.lower()
    )
    assert extract_trace_id({}, f"ts=1 trace_id={tid16} msg=ok") == tid16.lower()
    assert extract_trace_id({}, f"trace-id: {tid32} completed") == tid32.lower()
    assert extract_trace_id({}, "trace_id=0123456789abcde") is None
    assert extract_trace_id({}, f"trace_id={tid32}0") is None
    assert extract_trace_id({}, "no trace here") is None


def test_loki_volume_query_matrix_and_fallback_bucketer() -> None:
    assert build_loki_volume_query(' {namespace="default"} |= "boom" ', step_seconds=300) == (
        'sum by (detected_level) (count_over_time({namespace="default"} |= "boom"[300s]))'
    )
    assert build_loki_volume_query('{app="api"}', step_seconds=0) == (
        'sum by (detected_level) (count_over_time({app="api"}[1s]))'
    )

    assert (
        parse_loki_volume_matrix({"data": {"resultType": "streams"}}, start_ts=0, end_ts=60) is None
    )
    assert parse_loki_volume_matrix({}, start_ts=0, end_ts=60) is None

    empty_buckets = parse_loki_volume_matrix(
        {"data": {"resultType": "matrix", "result": []}},
        start_ts=100,
        end_ts=160,
        bucket_count=6,
    )
    assert empty_buckets is not None
    assert len(empty_buckets) == 6
    assert all(b.total == 0 for b in empty_buckets)

    matrix_payload: dict[str, Any] = {
        "data": {
            "resultType": "matrix",
            "result": [
                "skip-non-mapping",
                {
                    "metric": {"detected_level": "error"},
                    "values": [[1000, "2"], [1050, "NaN"], [1050, "-1"], ["bad", "1"], "bad-pair"],
                },
                {
                    "metric": {"level": "WARN"},
                    "values": [[1100, "3"]],
                },
                {
                    "metric": {"detected_level": "debug"},
                    "values": [[1200, "4"]],
                },
                {
                    "metric": {"detected_level": "unknown"},
                    "values": [[1200, "5"]],
                },
            ],
        }
    }
    buckets = parse_loki_volume_matrix(
        matrix_payload,
        start_ts=1000,
        end_ts=1200,
        bucket_count=4,
    )
    assert buckets is not None
    assert len(buckets) == 4
    assert buckets[0] == LogVolumeBucket(timestamp=1000, total=2, error=2, warn=0, info=0)
    assert buckets[2] == LogVolumeBucket(timestamp=1100, total=3, error=0, warn=3, info=0)
    assert buckets[3] == LogVolumeBucket(timestamp=1150, total=9, error=0, warn=0, info=9)

    fallback = bucket_log_entries(
        [
            (1000 * 1_000_000_000, "fatal"),
            (1050 * 1_000_000_000, "warning"),
            (1199 * 1_000_000_000 + 500_000_000, "debug"),
            (1200 * 1_000_000_000 + 200_000_000, None),
        ],
        start_ts=1000,
        end_ts=1200,
        bucket_count=4,
    )
    assert len(fallback) == 4
    assert fallback[0] == LogVolumeBucket(timestamp=1000, total=1, error=1, warn=0, info=0)
    assert fallback[1] == LogVolumeBucket(timestamp=1050, total=1, error=0, warn=1, info=0)
    assert fallback[3] == LogVolumeBucket(timestamp=1150, total=2, error=0, warn=0, info=2)

    degenerate = bucket_log_entries([(500, "error")], start_ts=10, end_ts=10, bucket_count=1)
    assert degenerate == [LogVolumeBucket(timestamp=10, total=1, error=1, warn=0, info=0)]


def test_edge_cases_and_malformed_inputs() -> None:
    assert extract_log_level({}, "{not-valid-json") is None
    assert extract_log_level({}, '{"level": 123, "msg": "hi"}') is None
    assert extract_log_level({}, "level=custom msg=plain") is None
    assert extract_trace_id({}, '{"msg": "no trace id"}') is None

    matrix_edge = parse_loki_volume_matrix(
        {
            "data": {
                "resultType": "matrix",
                "result": [
                    {"metric": {"level": "info"}, "values": "not-a-list"},
                    {"metric": None, "values": [[True, "1"], [100, True], [100, "2"]]},
                ],
            }
        },
        start_ts=100,
        end_ts=200,
        bucket_count=2,
    )
    assert matrix_edge is not None
    assert matrix_edge[0].info == 2

    search_edge = parse_tempo_search(
        {
            "traces": [
                {
                    "traceID": "0123456789abcdef",
                    "startTimeUnixNano": -5,
                    "durationMs": None,
                    "spanSet": {
                        "spans": [
                            {"spanID": "1111111111111111", "status": {"code": 2}},
                            {
                                "spanID": "2222222222222222",
                                "attributes": [
                                    {"key": "otel.status_code", "value": {"stringValue": "ERROR"}}
                                ],
                            },
                        ]
                    },
                },
                {
                    "traceID": "fedcba9876543210",
                    "startTimeUnixNano": 99999999999999999999999999,
                    "spanSet": {"spans": "bad"},
                },
            ]
        }
    )
    assert len(search_edge) == 2
    assert search_edge[0].span_count == 2
    assert search_edge[0].error_count == 2
    assert search_edge[1].start_time == ""

    trace_edge = parse_tempo_trace(
        "0123456789abcdef",
        {
            "batches": [
                {
                    "resource": "not-a-mapping",
                    "scopeSpans": [
                        {
                            "spans": [
                                "skip-str",
                                {
                                    "name": "anon-span",
                                    "startTimeUnixNano": True,
                                    "endTimeUnixNano": "bad",
                                    "status": {"code": True},
                                    "attributes": [
                                        "bad-attr",
                                        {"key": "", "value": {"stringValue": "skip"}},
                                        {"key": "empty", "value": {}},
                                        {"key": "bad_arr", "value": {"arrayValue": "bad"}},
                                        {
                                            "key": "bad_kv",
                                            "value": {
                                                "kvlistValue": {
                                                    "values": [
                                                        "bad-entry",
                                                        {"key": "", "value": {"stringValue": "x"}},
                                                    ]
                                                }
                                            },
                                        },
                                    ],
                                },
                            ]
                        }
                    ],
                }
            ]
        },
    )
    assert trace_edge.span_count == 1
    assert trace_edge.spans[0].span_id == "span-0"
    assert trace_edge.spans[0].status == "unset"
    assert trace_edge.spans[0].attributes["bad_arr"] == "[]"
    assert trace_edge.spans[0].attributes["bad_kv"] == "{}"
