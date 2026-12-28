groups:
  - name: mai-detectors
    interval: $EVALUATION_INTERVAL
    rules:
      - alert: MaiTrafficSpike
        expr: sum(rate(mai_http_requests_total{job="mai-agent"}[$TRAFFIC_WINDOW])) > $TRAFFIC_RPS_THRESHOLD
        for: $TRAFFIC_DURATION
        labels:
          severity: warning
        annotations:
          summary: "HTTP traffic above $TRAFFIC_RPS_THRESHOLD requests per second"
      - alert: MaiHighErrorRate
        expr: |
          (sum(rate(mai_http_errors_total{job="mai-agent"}[$ERROR_WINDOW]))
            / sum(rate(mai_http_requests_total{job="mai-agent"}[$ERROR_WINDOW])) > $ERROR_RATE_THRESHOLD)
          and sum(increase(mai_http_requests_total{job="mai-agent"}[$ERROR_WINDOW])) >= $ERROR_MIN_REQUESTS
        for: $ERROR_DURATION
        labels:
          severity: critical
        annotations:
          summary: "HTTP 5xx ratio above $ERROR_PERCENT percent"
      - alert: MaiToolLoop
        expr: sum(increase(mai_tool_loops_total{job="mai-agent"}[$TOOL_LOOP_WINDOW])) $TOOL_LOOP_CONDITION
        labels:
          severity: warning
        annotations:
          summary: "Repeated identical tool calls detected"
      - alert: MaiChatRateLimited
        expr: sum by (channel) (increase(mai_messages_rate_limited_total{job="mai-agent"}[$SPAM_WINDOW])) $SPAM_CONDITION
        labels:
          severity: warning
        annotations:
          summary: "Chat message limit reached"
      - alert: MaiTokenBudgetExceeded
        expr: sum by (scope) (increase(mai_token_budget_exceeded_total{job="mai-agent"}[$TOKEN_BUDGET_WINDOW])) $TOKEN_BUDGET_CONDITION
        labels:
          severity: warning
        annotations:
          summary: "Token budget exceeded"
      - alert: MaiSessionTerminated
        expr: sum by (channel) (increase(mai_moderation_actions_total{job="mai-agent",action="terminate"}[$TERMINATION_WINDOW])) $TERMINATION_CONDITION
        labels:
          severity: warning
        annotations:
          summary: "Chat closed by moderation"
      - alert: MaiAgentDown
        expr: up{job="mai-agent"} == 0 or absent(up{job="mai-agent"})
        for: $AGENT_DOWN_DURATION
        labels:
          severity: critical
        annotations:
          summary: "MAI-Agent metrics unavailable"
      - alert: MaiLLMHighLatency
        expr: |
          histogram_quantile(0.95, sum by (source, le) (rate(mai_llm_request_duration_seconds_bucket{job="mai-agent"}[$PERF_WINDOW]))) > $LLM_P95_SECONDS
          and sum by (source) (increase(mai_llm_requests_total{job="mai-agent"}[$PERF_WINDOW])) >= $LLM_MIN_REQUESTS
        for: $PERF_DURATION
        labels: {severity: warning}
        annotations: {summary: "LLM p95 latency above threshold"}
      - alert: MaiLLMErrorRate
        expr: |
          (sum by (source) (rate(mai_llm_errors_total{job="mai-agent",reason!="cancelled"}[$PERF_WINDOW]))
          / sum by (source) (rate(mai_llm_requests_total{job="mai-agent"}[$PERF_WINDOW])) > $LLM_ERROR_RATE_THRESHOLD)
          and sum by (source) (increase(mai_llm_requests_total{job="mai-agent"}[$PERF_WINDOW])) >= $LLM_MIN_REQUESTS
          unless sum by (source) (increase(mai_llm_errors_total{job="mai-agent",reason!="cancelled"}[$PERF_WINDOW]))
          >= sum by (source) (increase(mai_llm_requests_total{job="mai-agent"}[$PERF_WINDOW]))
        for: $PERF_DURATION
        labels: {severity: warning}
        annotations: {summary: "Elevated LLM failure ratio"}
      - alert: MaiLLMUnavailable
        expr: |
          sum by (source) (increase(mai_llm_errors_total{job="mai-agent",reason!="cancelled"}[$PERF_WINDOW]))
          >= sum by (source) (increase(mai_llm_requests_total{job="mai-agent"}[$PERF_WINDOW]))
          and sum by (source) (increase(mai_llm_requests_total{job="mai-agent"}[$PERF_WINDOW])) >= $LLM_DOWN_MIN_REQUESTS
        for: $PERF_DURATION
        labels: {severity: critical}
        annotations: {summary: "All observed LLM attempts failed"}
      - alert: MaiHTTPHighLatency
        expr: |
          histogram_quantile(0.95, sum by (le) (rate(mai_http_request_duration_seconds_bucket{job="mai-agent"}[$PERF_WINDOW]))) > $HTTP_P95_SECONDS
          and sum(increase(mai_http_request_duration_seconds_count{job="mai-agent"}[$PERF_WINDOW])) >= $HTTP_MIN_REQUESTS
        for: $PERF_DURATION
        labels: {severity: warning}
        annotations: {summary: "HTTP p95 latency above threshold"}
      - alert: MaiHTTPOverload
        expr: max(mai_http_requests_in_progress{job="mai-agent"}) > $HTTP_INFLIGHT_THRESHOLD
        for: $PERF_DURATION
        labels: {severity: warning}
        annotations: {summary: "Too many concurrent HTTP requests"}
      - alert: MaiToolErrorRate
        expr: |
          (sum(increase(mai_tool_errors_total{job="mai-agent"}[5m]))
          / clamp_min(sum(increase(mai_tool_calls_total{job="mai-agent"}[5m])), 1) > 0.10)
          and sum(increase(mai_tool_calls_total{job="mai-agent"}[5m])) >= 30
        for: 2m
        labels: {severity: warning}
        annotations: {summary: "Hermes tool error ratio above 10 percent"}
      - alert: MaiModerationDegraded
        expr: |
          (sum by (channel) (increase(mai_moderation_total{job="mai-agent",result=~"error|limited"}[10m]))
          / clamp_min(sum by (channel) (increase(mai_moderation_total{job="mai-agent"}[10m])), 1) > 0.10)
          and sum by (channel) (increase(mai_moderation_total{job="mai-agent"}[10m])) >= 50
        for: 1m
        labels: {severity: warning}
        annotations: {summary: "Text moderation error or queue limit ratio above 10 percent"}
      - alert: MaiContainerHighMemory
        expr: |
          container_memory_working_set_bytes{name!=""} / 1073741824 > 1.5
        for: 2m
        labels: {severity: warning}
        annotations: {summary: "Container memory usage above 1.5 GiB"}
      - alert: MaiModerationWarnSpike
        expr: |
          sum by (channel) (increase(mai_moderation_actions_total{job="mai-agent",action="warn"}[10m])) >= 10
        for: 1m
        labels: {severity: warning}
        annotations: {summary: "Elevated moderation warning count"}
      - alert: MaiCadvisorDown
        expr: up{job="cadvisor"} == 0
        for: 2m
        labels: {severity: warning}
        annotations: {summary: "Container resource metrics collector unavailable"}
      - alert: MaiSessionCreationSpike
        expr: |
          sum by (channel) (increase(mai_sessions_created_total{job="mai-agent"}[5m])) >= 200
        for: 1m
        labels: {severity: warning}
        annotations: {summary: "Unusual surge in new chat sessions"}
      - alert: MaiAccessDeniedSpike
        expr: |
          sum(increase(mai_access_requests_total{result="denied"}[5m])) >= 10
        for: 1m
        labels: {severity: warning}
        annotations: {summary: "Repeated access denials on monitoring Access API"}
      - alert: MaiHolmesDLPBlocked
        expr: |
          sum(increase(mai_holmes_dlp_blocked_total[5m])) > 0
        labels: {severity: warning}
        annotations: {summary: "HolmesGPT prompt blocked by DLP secret/PII filter"}
