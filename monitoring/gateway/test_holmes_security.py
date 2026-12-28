"""Unit tests for HolmesGPT DLP scrubber, sanitizing proxy policies, and AI caps."""
from collections import deque
import unittest

import dlp


class DLPTests(unittest.TestCase):
    def test_allows_clean_monitoring_question(self):
        self.assertEqual(
            dlp.detect_sensitive("Покажи p95 задержки LLM за последние 15 минут на mai-overview"),
            [],
        )

    def test_detects_secrets_and_pii(self):
        jwt_sample = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.signaturevalue12345"  # gitleaks:allow
        self.assertIn("jwt", dlp.detect_sensitive(f"Проверь токен {jwt_sample}"))
        self.assertIn("api_key_prefix", dlp.detect_sensitive("Ключ sk-1234567890abcdef1234"))  # gitleaks:allow
        self.assertIn("email", dlp.detect_sensitive("Абитуриент ivanov@example.com"))
        self.assertIn("ru_phone", dlp.detect_sensitive("Телефон +7 (999) 123-45-67"))
        self.assertIn("snils", dlp.detect_sensitive("СНИЛС 123-456-789 01"))

    def test_redacts_secrets_in_output(self):
        text = "Found Bearer abcdef1234567890abcdef in trace"  # gitleaks:allow
        redacted = dlp.redact_secrets(text)
        self.assertNotIn("abcdef1234567890abcdef", redacted)
        self.assertIn("[REDACTED:bearer_token]", redacted)


class HolmesProxyPolicyTests(unittest.TestCase):
    def test_promql_allowlist_and_denylist(self):
        try:
            import holmes_proxy
            from fastapi import HTTPException
        except ImportError:
            self.skipTest("fastapi/httpx not installed in local test environment")

        holmes_proxy.validate_promql('sum by (channel) (increase(mai_messages_rate_limited_total{job="mai-agent"}[5m]))')
        holmes_proxy.validate_promql('histogram_quantile(0.95, sum by (source, le) (rate(mai_llm_request_duration_seconds_bucket[5m])))')
        holmes_proxy.validate_promql('up{job="mai-agent"}')

        for bad in (
            "",
            '{__name__=~".+"}',
            'secret_internal_metric{job="vault"}',
            '{job="mai-agent"}',
            '{__name__="private"}',
            'mai_http_requests_total{email="a@b.ru"}',
            'mai_http_requests_total{token="abc"}',
        ):
            with self.subTest(bad=bad), self.assertRaises(HTTPException):
                holmes_proxy.validate_promql(bad)

    def test_grafana_path_allowlist_blocks_loki_and_admin(self):
        try:
            import holmes_proxy
            from fastapi import HTTPException
        except ImportError:
            self.skipTest("fastapi/httpx not installed in local test environment")

        holmes_proxy.validate_grafana_path("/api/access-control/user/permissions", "GET")
        holmes_proxy.validate_grafana_path("/api/search", "GET")
        holmes_proxy.validate_grafana_path("/api/dashboards/uid/mai-security", "GET")

        for method, path in (
            ("POST", "/api/ds/query"),
            ("GET", "/api/datasources/proxy/uid/loki/loki/api/v1/query"),
            ("GET", "/api/datasources"),
            ("GET", "/api/users"),
            ("GET", "/api/admin/settings"),
            ("GET", "/api/dashboards/uid/other-secret-board"),
            ("POST", "/api/dashboards/db"),
        ):
            with self.subTest(method=method, path=path), self.assertRaises(HTTPException):
                holmes_proxy.validate_grafana_path(path, method)

    def test_prometheus_requires_token_and_bounds_query_range(self):
        try:
            import holmes_proxy
            from fastapi import HTTPException
            from fastapi.testclient import TestClient
            from unittest.mock import patch
        except ImportError:
            self.skipTest("fastapi/httpx not installed in local test environment")

        token = "p" * 32
        with patch.object(holmes_proxy.Path, "read_text", return_value=token):
            client = TestClient(holmes_proxy.app)
            # Missing token must return 401 on /prometheus/*
            r = client.get("/prometheus/api/v1/query", params={"query": "up"})
            self.assertEqual(r.status_code, 401)

        holmes_proxy.validate_query_range({"start": "1700000000", "end": "1700003600", "step": "30s"})
        for bad in (
            {"start": "1700000000", "end": "1700200000", "step": "60s"},  # > 24h
            {"start": "1700000000", "end": "1700003600", "step": "5s"},   # < 15s
            {"start": "1700003600", "end": "1700000000", "step": "30s"},  # negative span
        ):
            with self.subTest(bad=bad), self.assertRaises(HTTPException):
                holmes_proxy.validate_query_range(bad)


class AutoInvestigationCapTests(unittest.TestCase):
    def test_hourly_cap(self):
        try:
            import receiver
        except ImportError:
            self.skipTest("fastapi not installed in local test environment")

        hist = deque([100.0, 200.0])
        self.assertTrue(receiver.can_investigate(hist, 300.0, max_per_hour=3))
        hist.append(300.0)
        self.assertFalse(receiver.can_investigate(hist, 350.0, max_per_hour=3))
        self.assertTrue(receiver.can_investigate(hist, 3701.0, max_per_hour=3))
