route:
  receiver: investigations
  group_by: [alertname, channel, scope, source]
  group_wait: $ALERT_GROUP_WAIT
  group_interval: $ALERT_GROUP_INTERVAL
  repeat_interval: $ALERT_REPEAT_INTERVAL
receivers:
  - name: investigations
    webhook_configs:
      - url: http://receiver:8081/events
        send_resolved: true
        http_config:
          authorization:
            type: Bearer
            credentials_file: /run/secrets/receiver_token
