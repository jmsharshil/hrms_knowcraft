# Wasender Session Monitoring (new Django app)

This change adds an isolated `wasender` app. It does not alter the existing WhatsApp message sender in `onboarding/utils/sender.py`.

## 1. Environment variables

Add these to the same Azure App Service configuration used by Django:

```env
WASENDER_MONITORING_ENABLED=true
WASENDER_API_KEY=<existing Wasender bearer token>
WASENDER_API_BASE=https://www.wasenderapi.com
WASENDER_SESSION_ID=<numeric WhatsApp session ID from Wasender dashboard>
WASENDER_WEBHOOK_SECRET=<webhook signing secret shown by Wasender>
WASENDER_ALERT_EMAILS=first@example.com,second@example.com,third@example.com
WASENDER_PUBLIC_BASE_URL=https://<your-public-django-backend-host>
WASENDER_RECONNECT_TOKEN_EXPIRY=86400
WASENDER_HEALTH_CHECK_INTERVAL=180
```

`WASENDER_SESSION_ID` is the session's numeric dashboard ID used in the connect/QR endpoints. It is not necessarily the API bearer token. `WASENDER_PUBLIC_BASE_URL` must be the publicly reachable HTTPS backend host (no trailing slash). Use the same three recipient mailboxes agreed for operational alerts. Existing SMTP settings (`EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`) are reused.

## 2. Database migration

Run:

```bash
python manage.py migrate wasender
```

## 3. Configure Wasender webhook

In Wasender dashboard, open the existing WhatsApp session settings and configure its webhook URL to:

`https://<your-public-django-backend-host>/api/wasender/webhook/`

Enable the `session.status` event. Use the webhook signing secret configured for this session as `WASENDER_WEBHOOK_SECRET`. The endpoint compares `X-Webhook-Signature` directly with the configured webhook secret using a constant-time comparison, matching Wasender’s documented verification example. Do not use the API bearer token as the webhook secret.

## 4. Periodic fallback health check (important)

Webhook delivery is the immediate path. The project already has a persistent database-backed `TaskScheduler`; this change registers `wasender_health_check` there and automatically schedules it every `WASENDER_HEALTH_CHECK_INTERVAL` seconds (180 seconds by default). It runs through the existing scheduler poller, so no separate cron process is required. Set `WASENDER_MONITORING_ENABLED=true` to enable it. You can also run the management command manually:

```bash
python manage.py check_wasender_session
```

The management command is for manual checks only; the recurring task is the production fallback. Do not schedule both unless you intentionally want duplicate API polling.

## 5. Reconnection experience

A disconnection email links to `/api/wasender/reconnect/<signed-token>/`. The recipient clicks **Generate connection QR code**, scans it in WhatsApp > Linked devices, and the page checks the session until Wasender reports `connected`. The signed link expires after the configured period. The QR code is generated locally; it is not sent to an external QR service.

## 6. API endpoints

- `POST /api/wasender/webhook/` — Wasender `session.status` webhook (signature required).
- `GET /api/wasender/reconnect/<token>/` — secure QR connection page.
- `POST /api/wasender/reconnect/<token>/start/` — initiate QR connection.
- `GET /api/wasender/reconnect/<token>/status/` — connection status for that signed link.

## 7. Notification behavior

One alert is sent per disconnection incident, even if Wasender repeats the same status event. A `connected` event clears the incident so a future disconnection sends a new alert. A recovery email is not currently sent. Email failures are recorded on the session state and retried by a later health check. Temporary Wasender API errors are logged and do not stop the recurring monitor.

## 8. Verify before production

1. Confirm `WASENDER_SESSION_ID` and API key correspond to the same Wasender account/session.
2. Confirm the dashboard webhook signature algorithm/header against a real test delivery.
3. Trigger a test disconnect and verify all three recipients receive the email.
4. Click the link and scan QR; verify status returns to connected.
5. Stop webhook delivery temporarily and verify the scheduled health check still detects a disconnect.
