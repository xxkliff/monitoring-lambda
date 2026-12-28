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
