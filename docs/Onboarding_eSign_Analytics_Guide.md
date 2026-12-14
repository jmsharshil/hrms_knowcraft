# Onboarding eSign & Analytics Guide

**Version:** 2.1  
**Prepared for:** Clients, HR, and Engineering Stakeholders  
**Prepared by:** HRMS Development Team  

**Note:** Synchronized with live `calc_esign_analytics()` (`dashboard/utils.py`), `DocumentEsignTaskViewSet` (`onboarding/views.py`), `esign_tasks.py`, `onboarding_tasks.py`, and `zoho_sign.py`.

---

## Executive Summary

This guide explains:
1. How **manual eSign document upload** and **opt-in statutory auto-eSign generation** safely coexist without affecting working flows.
2. How the **Onboarding eSign Analytics** (`esign_stats`) and pipeline metrics are calculated across the HRMS Dashboard (`GET /api/dashboard/` and role analytics endpoints).

---

## 1. Onboarding eSign Flows (Manual Upload vs. Opt-In Auto Statutory)

### Document Types (`DocumentEsignTask.DOC_TYPE_CHOICES`)

| Code | Display Name | Statutory Auto-eSign? | Preflight Required? | Notes |
|---|---|---|---|---|
| `SA` | Service Agreement | Opt-in / Yes | Yes (auto mode) | Dual signer (HR → Candidate) + per-page sigs |
| `NDA` | Non-Disclosure Agreement | Opt-in / Yes | Yes (auto mode) | Dual signer (HR → Candidate) + per-page sigs |
| `BOND` | Employment Bond | Opt-in / Conditional | Yes (auto mode) | Only if `bond_required=True` or non-empty InterviewFeedback bond |
| `ISMS_1` | ISMS Policy Part 1 | Opt-in / Yes | Yes (auto mode) | Candidate signer + per-page sigs |
| `ISMS_2` | ISMS Policy Part 2 | Opt-in / Yes | Yes (auto mode) | Candidate signer + per-page sigs |
| `FORM_2`, `NOMINATION_INS`, `KRA`, `FORM_F`, `FORM_11`, `IT_ASSET` | Onboarding Forms / KRA / IT Asset | **No (Manual upload)** | No | HR uploads PDF manually via UI / `/api/esign-docs/bulk-upload/` |
| `UNDERTAKING` | Undertaking Sign-off Document | Template (`DOJ+5`) | No | Sent via `send_undertaking_signoff()` template or manual upload |
| `HANDBOOK` | Employee Handbook | **No (Excluded)** | No | Excluded from auto-eSign (`STATUTORY_DIRECT_DOC_TYPES`) |

### Manual Upload Protection & Isolation

To guarantee that auto-eSign generation **never disrupts or overwrites** manual eSign uploads:
- **DOJ-0 Scheduled Automation (`onboarding_tasks.py`)**: Calls `generate_esign_documents(app, auto_send_statutory=False)` and `send_documents_for_esign(app, auto_send_statutory=False)`, creating `pending` rows + HR upload tasks without auto-generating or blocking manual flows.
- **Manual Upload Tagging (`mark_manual_esign_upload_meta`)**: Uploading any `source_file` via `POST /api/esign-docs/`, `PATCH / PUT /api/esign-docs/{id}/`, or `POST /api/esign-docs/bulk-upload/` sets `source_meta = {"manual_upload": true, "auto_generated": false, "direct_zoho": false}` while preserving non-auto keys (such as `IT_ASSET` serial/model).
- **`send-to-zoho` & `send-all-to-zoho`**:
  - `POST /api/esign-docs/{id}/send-to-zoho/` always dispatches manually uploaded PDFs via `send_document_to_zoho_sign()`. Pending statutory tasks without an uploaded file require explicit `auto_generate: true` (otherwise returning `400`).
  - `POST /api/esign-docs/send-all-to-zoho/` sends **only** uploaded `status="ready"` documents by default. Pending statutory tasks are only auto-generated when `include_auto_statutory: true` (or `auto_generate: true`) is explicitly passed.
- **Overwrite Guard in Direct Statutory Dispatch**: `POST /api/application/{id}/send-statutory-esign/` and `POST /api/esign-docs/send-statutory/` return `"status": "skipped_manual_upload"` for any task that already has a manually uploaded `source_file` unless `force_regenerate: true` is passed.

### Preflight Requirements (Auto Statutory Mode Only)

Before auto-generating a statutory PDF (`SA`, `NDA`, `BOND`, `ISMS_1`, `ISMS_2`), `OnboardingForm.has_required_esign_preflight_fields()` verifies:
1. `gender`
2. `permanent_address_aadhar`
3. `pan_number`
4. `father_name`
5. `age`
6. `notice_period_probation`
7. `notice_period_confirmation`

If any field is empty, auto-dispatch returns `"status": "ready_fallback"`, `"mode": "preflight_missing"` and creates an HR task instead of dispatching blank statutory PDFs. Manual PDF uploads bypass this check completely.

---

## 2. How to Access Analytics

- **Main Dashboard API**: `GET /api/dashboard/`
- Supports role-based filters: date range, department, job, recruiter, and company scoping (`is_active=True`, soft-delete aware).

---

## 3. Key Onboarding & eSign Metrics Explained

### 3.1 Pipeline Stage Pass-Through Rates

Tracks conversion across recruitment and onboarding stages (`Offer Sent → Offer Accepted`, `Docs Pending → Docs Approved`, `Joining Pending → Joined`):

```json
"stage_passthrough_rates": {
  "total_applications": 245,
  "stages": [
    {
      "from_stage_display": "Offer Sent",
      "to_stage_display": "Offer Accepted",
      "prior_count": 87,
      "advanced_count": 72,
      "rate_percent": 82.76
    }
  ]
}
```

### 3.2 Joining Turnaround Time (TAT) & Offer-to-Join Ratio

- **Partial Joining TAT**: Days from job creation to offer acceptance.
- **Final Joining TAT**: Days from job creation to actual joining date.
- **Offer-to-Join Ratio**: `(Joined or joining / Total offers released) × 100`.
- **Day +90 Journey Milestone**: Shown in `GET /api/application/{id}/journey/` under key `"it_ticket_closed"` as `"Day +90 — Onboarding Process Completed"`.

### 3.3 eSign Document Statistics (`calc_esign_analytics()`)

Status flow on `DocumentEsignTask`:
`pending` (file not uploaded) → `ready` (uploaded / fallback PDF prepared) → `sent` → `viewed` → `signed` → `completed` (or `declined` / `expired` / `reminded`).

**Live `esign_stats` Response Structure (`dashboard/utils.py`):**

```json
"esign_stats": {
  "total_documents": 456,
  "total_applications": 95,
  "completion_rate": 91.2,
  "preflight_success_rate": 84.0,
  "avg_completion_days": 2.4,
  "bond_required_count": 23,
  "bond_completion_rate": 73.9,
  "by_type": [
    {
      "type": "SA",
      "type_display": "Service Agreement",
      "sent": 89,
      "completed": 85,
      "total": 95,
      "completion_rate": 95.51
    },
    {
      "type": "BOND",
      "type_display": "Employment Bond",
      "sent": 23,
      "completed": 17,
      "total": 25,
      "completion_rate": 73.91
    }
  ],
  "status_breakdown": [
    { "status": "completed", "count": 410, "percent": 89.9 },
    { "status": "sent", "count": 30, "percent": 6.6 },
    { "status": "pending", "count": 16, "percent": 3.5 }
  ],
  "insights": [],
  "note": "HANDBOOK documents are excluded from auto eSign dispatch and preflight checks (manual process only). All metrics respect is_active/soft-delete filters."
}
```

---

## 4. Technical Safeguards

- **Soft Delete & `is_active` Filtering**: All analytics queries filter `is_active=True`.
- **Idempotency**: Duplicate dispatches for `sent` / `reminded` / `viewed` / `signed` / `completed` tasks are skipped unless `force_resend=true`.
- **Unified Webhook Resolution**: `POST /api/zohosign/webhook/` matches `zoho_document_id` first (`document_ids[0].document_id`), falling back to `zoho_request_id` for `DocumentEsignTask`.
- **Day +90 Journey Status**: Returns `"Day +90 — Onboarding Process Completed"` once completed.
