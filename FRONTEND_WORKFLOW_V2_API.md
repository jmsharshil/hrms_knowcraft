# Workflow V2 API Handoff for Frontend (Annexure-from-CTC Focus)

**Primary focus**: Annexure creation from CTC for frontend. All salary payloads route through `SalaryAnnexureSerializer` + `_reconcile_salary_annexure_fields()` (CTC-only path preferred). PDF always uses `pdf_maker` (Zoho template disabled). Offer uses `zoho_pdf` (direct upload).

Frontend integration notes for salary annexure review → offer letter flow. All endpoints relative to API base (`/api`).

## Authentication and identifiers

- Send the authenticated user's token on protected endpoints:
  `Authorization: Bearer <token>`.
- `{applicationId}` is the Job Application UUID.
- `{annexureId}` is the Salary Annexure UUID returned as `annexure_id`.
- Use JSON request bodies and `Content-Type: application/json`, except PDF
  preview responses, which are binary `application/pdf`.
- The backend applies its existing application privacy permissions. A user's
  access to a candidate may affect which annexure records they can retrieve.

## UI flow

### 1. Load the candidate and any existing annexure

Fetch the application for candidate details, status and joining date:

```http
GET /api/applications/{applicationId}/
```

Fetch an existing annexure before showing the create form:

```http
GET /api/salary-annexures/?candidate_id={applicationId}
```

The annexure endpoint is a list endpoint; when a record exists, use its
`annexure_id` for subsequent actions. A Job Application can have only one
Salary Annexure record.

### 2. Annexure from CTC (Primary Frontend Flow)

**Recommended path for frontend**: Use minimal CTC payload. The backend's `SalaryAnnexureSerializer` + `_reconcile_salary_annexure_fields()` **automatically** computes everything else via the **CTC-only path** (`calculate_salary_annexure_from_ctc()`).

### Create Annexure from CTC (POST)

```http
POST /api/salary-annexures/
```

**Minimal CTC payload** (frontend form should collect these):

```json
{
  "candidate_id": "APPLICATION_UUID_HERE",
  "designation": "Associate",
  "department": "Engineering",
  "grade": "A2",                  // optional — auto-resolved from CTC
  "pf_mode": "standard",          // "standard", "reduced_12k", "none"
  "effective_from": "2025-01-15",
  "ctc_annual": 1200000,
  "notes": "Standard package for frontend-submitted CTC"
}
```

**What backend does automatically** (`_reconcile_salary_annexure_fields()` invariants — production-enforced):
- **CTC-only calculation**: Derives Gross, Basic+FBP, statutory totals, employer/employee contributions.
- `Basic + FBP = Gross`, `C (Fixed) + D (Variable) = CTC`.
- Auto-allocates FBP components (`allocate_fbp_components()`) if `basket_allowances` implied.
- Normalizes `pf_mode`, resolves grade if omitted (`resolve_grade_from_ctc()`).
- Recomputes **all** derived fields: `gross_monthly`, `net_monthly`, `basic_da`, `hra`, `special_allowance`, `employer_pf` (12%), `employer_esic`, `employee_pf`, `employee_pt`, totals, etc.
- Builds `components[]` array (earnings, statutory, deductions) with proper `order`.
- Generates PDF immediately via `pdf_maker` (permanent mode — `ZOHO_SALARY_ANNEXURE_TEMPLATE_ID=""` disabled).
- Triggers `automation_engine(...)` → `salary_annexure_review` status, logs history, sends HR notification.
- Returns full reconciled data + `effective_notes`, `portal_url`, `mode: "pdf_maker"`.

**Full response example**:
```json
{
  "id": "ANNEXURE_UUID",
  "candidate_id": "APPLICATION_UUID",
  "ctc_annual": 1200000,
  "gross_monthly": 90000,
  "basic_da": 45000,
  "hra": 18000,
  "special_allowance": 27000,
  // ... all reconciled fields
  "components": [ /* ordered array */ ],
  "status": "salary_annexure_review",
  "effective_notes": "...",
  "portal_url": "https://.../candidate-portal/annexure/...",
  "transition_ok": true,
  "result": {
    "status": "success",
    "mode": "pdf_maker",
    "file_url": "..."
  }
}
```

**Error cases**:
- Duplicate annexure for candidate → 400 (query existing first via `GET /api/salary-annexures/?candidate_id=...`).
- Invalid CTC/grade/pf_mode → validation errors with details from serializer.
- Always refetch after create.

**Frontend tips**:
- Form: CTC slider/input, designation, dept, effective date, pf_mode dropdown, optional notes/grade.
- On submit: send minimal payload above. Display loading; show success with preview link.
- No need to send individual allowances on create — reconciliation handles it.
- For revisions after HR reject, see section 5.

This is the **production path** synchronized with `WORKFLOW_V2.md` and `ESIGN_ZOHO_TEMPLATE_PLAN.md`.

---

### 3. Preview the salary annexure

```http
GET /api/application/{applicationId}/salary-annexure/preview/
```

Returns an inline PDF (`Content-Type: application/pdf`). Open the response in
a browser PDF viewer or download it as a blob. The route allows unauthenticated
access in the current backend; the frontend should still use the authenticated
application flow and avoid exposing candidate links publicly.

### Regenerate Annexure from CTC (Alternative / Re-render)

```http
POST /api/application/{applicationId}/generate-salary-annexure/
```

**Minimal body** (triggers CTC path if no record exists):

```json
{
  "offered_ctc": 1200000,
  "joining_date": "2025-01-15",
  "pf_mode": "standard"
}
```

- Uses **existing** `SalaryAnnexure` (post-reconciliation) or creates one via serializer (CTC-only path preferred).
- Always `mode: "pdf_maker"` (Zoho template permanently disabled).
- Returns `transition_ok`, `result` with `file_url` + reconciled data.
- **Frontend recommendation**: Prefer the dedicated `/salary-annexures/` POST for initial creation (full form + history). Use this for quick re-renders after minor changes.

See section 2 for full CTC reconciliation details.

### 4. HR approves or rejects the annexure

Approve:

```http
POST /api/salary-annexures/{annexureId}/approve/
```

Body: `{}`.

Success response:

```json
{ "message": "Salary annexure approved" }
```

Reject:

```http
POST /api/salary-annexures/{annexureId}/reject/
```

Body:

```json
{ "reason": "Please correct the monthly allowance breakdown." }
```

`reason` is required. After either action, refresh the application and
annexure data to show the new workflow/record status.

### 5. Revise a rejected annexure

```http
POST /api/salary-annexures/{annexureId}/revise/
```

The backend accepts these top-level fields for revision:
`designation`, `effective_from`, `gross_monthly`, `ctc_annual`, `net_monthly`,
`notes`, and `components`.

Example:

```json
{
  "designation": "Associate",
  "effective_from": "2026-12-01",
  "gross_monthly": 90000,
  "ctc_annual": 1200000,
  "net_monthly": 80000,
  "notes": "Updated after HR feedback.",
  "components": [
    {
      "name": "Basic + DA",
      "component_type": "earning",
      "monthly_amount": 45000,
      "annual_amount": 540000,
      "is_statutory": false,
      "order": 1
    }
  ]
}
```

The current revision endpoint does **not** accept the named allowance and
employer/employee contribution fields in the main create payload. It also
requires at least one editable top-level field; sending only `components`
returns a validation error. The endpoint automatically resets and re-sends the
annexure for review, regenerates the PDF, and sends the HR notification.
Coordinate with backend before building a revision UI that edits the full
salary breakdown.

### 6. Show annexure history (optional)

```http
GET /api/salary-annexure-history/?annexure_id={annexureId}
```

Alternatively, filter by application:

```http
GET /api/salary-annexure-history/?job_application_id={applicationId}
```

This is a read-only endpoint.

### 7. Preview the offer letter

```http
GET /api/application/{applicationId}/offer-letter/preview/
```

Optional query parameter: `branch_address`.

```http
GET /api/application/{applicationId}/offer-letter/preview/?branch_address=Ahmedabad
```

Returns an inline PDF. An annexure is used when present.

### 8. Generate and dispatch the offer letter (after Annexure Approval)

Show **only after** `approved_annexure` status (post-CT C annexure approval). Uses reconciled annexure data for Remuneration (page 5).

```http
POST /api/application/{applicationId}/generate-offer-letter/
```

**Body** (all optional; pulls from annexure + application):

```json
{
  "joining_date": "2025-01-15",
  "branch_address": "Ahmedabad",
  "department": "Engineering",
  "variant": "us_taxation"
}
```

- `joining_date` updates `JobApplication`.
- Department/variant selects 6m probation (US Taxation) via `resolve_offer_template_id()` / `_is_us_offer_variant()`.
- **Production mode**: `"zoho_pdf"` (preferred — direct PDF upload + auto-positioned signature/date fields via pdfplumber + `_create_zoho_offer_pdf_request()`) or `"pdf_maker"` fallback.
- Creates/updates `OfferDocument` (versioned, `zoho_document_id`, `raw_response`, `offer_fields` snapshot).

**Success response** (`zoho_pdf`):
```json
{
  "message": "Offer letter auto-generated and dispatched successfully via V2 workflow",
  "result": {
    "status": "success",
    "mode": "zoho_pdf",
    "document_id": "...",
    "offer_document_id": "OFFER_DOCUMENT_UUID",
    "version": 1
  }
}
```

After dispatch: refresh application (`offer_sent` status). Webhook (`/zohosign/webhook/`) uses `zoho_document_id` (from `document_ids[]` or fallback `request_id`) for `RequestCompleted` (`offer_accepted`, `offer_accepted_date`, IT ticket) or `RequestRejected`.

See `WORKFLOW_V2.md` for full V2 sequence (PDF-direct, no template clipping).

## Annexure fields table (from `SalaryAnnexureSerializer.Meta.fields`)

| Field | Type | Notes |
|---|---|---|
| `candidate_id` | UUID | Write-only on create; maps to `job_application` (JobApplication UUID) |
| `annexure_id` | UUID | Read-only alias for `id` |
| `designation`, `department`, `grade` | string | Required/reconciled; `grade` auto-resolved from CTC via `resolve_grade_from_ctc()` if omitted |
| `pf_mode` | string | Normalized via `normalize_pf_mode()` ("standard", "reduced_12k", etc.) |
| `effective_from` | date | `YYYY-MM-DD`; required |
| `gross_monthly`, `ctc_annual`, `net_monthly` | decimal | Core invariants enforced by `_reconcile_salary_annexure_fields()` |
| `basic_da`, `basket_allowances`, `hra`, ... (all FBP + statutory) | decimal | Full list in serializer; FBP components auto-allocated if basket > 0 and individual=0 |
| `employer_*`, `employee_*`, `*_total` | decimal | Recomputed automatically (A+B=C, C+D=CTC=12*gross+employer) |
| `notes`, `custom_annexure_notes` | string | `custom_annexure_notes` normalized; `effective_notes` computed for salary/offer variants |
| `components` | array | `SalaryComponentSerializer`; saved separately, ordering by `order` |
| `status`, `revision_count`, `rejection_reason` | — | Read-only; managed by state machine |
| `effective_notes`, `portal_url` | computed | Method fields; includes candidate portal link for annexure review |

## UI/Error Handling Notes (Annexure-from-CTC)

- **Core**: **Always** send minimal CTC payload on create (see section 2). `_reconcile_salary_annexure_fields()` enforces production invariants (`Basic+FBP=Gross`, `C+D=CTC`, auto-FBP allocation, PF normalization, grade resolution from CTC, stale payload fixes). See `onboarding/serializers.py` + `WORKFLOW_V2.md`.
- **Modes**: Annexure = `"pdf_maker"` (locked). Offer = `"zoho_pdf"` (direct PDF + positioned fields) or fallback.
- Disable duplicate submissions with loading states on create/generate/approve/reject/revise.
- **Always refetch** after any action: application status, annexure record, history, OfferDocument list.
- Check `transition_ok`, `result.mode`, `result.file_url`. Surface `error` / `transition_reason` / validation messages.
- Side effects (PDF generation via `pdf_maker`, `automation_engine`, history, HR notifications, preflight for statutory) are **inline** — no extra calls.
- Webhook is backend-only; frontend should poll application status or use real-time updates for `offer_accepted` / `offer_rejected`.
- Legacy statuses mapped; new flow: `salary_annexure_review` → `approved_annexure` → `offer_sent`.
- Cross-reference: `WORKFLOW_V2.md` (full diagrams), `ESIGN_ZOHO_TEMPLATE_PLAN.md` (field mappings, modes, webhook), `Onboarding_eSign_Analytics_Guide.md` (queries/TAT/NPS).

**Last synced**: 2025-01-10 with production (`zoho_sign.py` V2, serializer, PDF-direct architecture).
