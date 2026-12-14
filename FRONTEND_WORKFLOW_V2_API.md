# Workflow V2 API Handoff for Frontend

Frontend integration notes for the salary annexure review and offer letter flow.
All endpoints below are relative to the API base URL (for example, `/api`).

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

### 2. Enter salary data and submit for HR review

Create the record only when the user submits the completed salary form:

```http
POST /api/salary-annexures/
```

Example request (flat fields + components; backend reconciles):

```json
{
  "candidate_id": "APPLICATION_UUID",
  "designation": "Associate",
  "department": "Engineering",
  "grade": "A2",
  "pf_mode": "standard",
  "effective_from": "2025-01-15",
  "ctc_annual": 1200000,
  "gross_monthly": 90000,
  "net_monthly": 75000,
  "notes": "",
  "basic_da": 45000,
  "basket_allowances": 45000,
  "hra": 18000,
  "medical_allowance": 0,
  "leave_travel_allowance": 0,
  "telephone_internet_allowance": 0,
  "books_periodicals": 0,
  "uniform_allowance": 0,
  "driver_salary": 0,
  "car_maintenance": 0,
  "meals_allowance": 0,
  "special_allowance": 27000,
  "children_education_allowance": 0,
  "conveyance_allowance": 0,
  "employer_pf": 5400,
  "employer_insurance": 0,
  "employer_variable_component": 0,
  "employer_gratuity": 0,
  "employer_esic": 0,
  "employer_total": 5400,
  "employee_pf": 5400,
  "employee_pt": 200,
  "employee_esic": 0,
  "employee_total": 5600,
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

Required: `candidate_id`, `designation`, `effective_from`, salary totals. The serializer's `_reconcile_salary_annexure_fields()` **always runs** on create/update:
- CTC-only path if only `ctc_annual` + grade/pf_mode supplied (uses `calculate_salary_annexure_from_ctc()`).
- Otherwise reconciles `Basic + FBP = Gross`, `C + D = CTC`, auto-allocates FBP via `allocate_fbp_components()`, normalizes `pf_mode`, resolves `grade` from CTC, recomputes all totals/employer/employee fields.
- `components` array is saved separately to `SalaryComponent`.

**Important current behavior:** Creation immediately triggers `automation_engine(...)` to `salary_annexure_review`, generates PDF (pdf_maker mode), logs to history, sends HR notification. No draft option. Response includes serializer data + `effective_notes`, `portal_url`. If annexure exists, returns 400 — reload via query instead.

---

### 3. Preview the salary annexure

```http
GET /api/application/{applicationId}/salary-annexure/preview/
```

Returns an inline PDF (`Content-Type: application/pdf`). Open the response in
a browser PDF viewer or download it as a blob. The route allows unauthenticated
access in the current backend; the frontend should still use the authenticated
application flow and avoid exposing candidate links publicly.

Optional: regenerate/re-render and re-send for review (uses existing record or creates basic one):

```http
POST /api/application/{applicationId}/generate-salary-annexure/
```

Body (optional; `offered_ctc` triggers CTC-only reconciliation if no record):

```json
{
  "offered_ctc": 1200000,
  "joining_date": "2025-01-15",
  "pf_mode": "standard"
}
```

Prefer using full form + `/salary-annexures/` for complete data. If no record, backend creates via serializer (CTC path preferred). Always returns `mode: "pdf_maker"`, `transition_ok`, `result.file_url`.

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

### 8. Generate and dispatch the offer letter

Show this action only after annexure approval (`approved_annexure` status). The endpoint dispatches via Zoho (preferred) or PDF fallback.

```http
POST /api/application/{applicationId}/generate-offer-letter/
```

Body:

```json
{
  "joining_date": "2025-01-15",
  "branch_address": "Ahmedabad",
  "department": "Engineering"
}
```

Fields optional. `joining_date` updates the application if provided. Department influences probation (6m for US Taxation) + template (`ZOHO_OFFER_LETTER_US_TEMPLATE_ID` vs general).

**Runtime mode** (in `result.mode`): `"zoho_template"` (default, uses `1890000002163380` or US variant, `is_quicksend=True`, creates `OfferDocument` with `zoho_document_id` + `raw_response`) or `"pdf_maker"`.

Zoho response example:

```json
{
  "message": "Offer letter auto-generated and dispatched successfully via V2 workflow",
  "result": {
    "status": "success",
    "mode": "zoho_template",
    "zoho_document_id": "1890000002163380",
    "offer_document_id": "OFFER_DOCUMENT_UUID"
  }
}
```

PDF fallback similar but includes `file_url`. 

After dispatch, refresh application (`offer_sent`), OfferDocument list. Webhook (`/zohosign/webhook/`) handles `RequestCompleted` (`offer_accepted`, sets `offer_accepted_date`, triggers IT ticket) or `RequestRejected`. Lookup prefers `zoho_document_id`.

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

## UI/error handling notes

- **Reconciliation**: All salary payloads (create, update, generate) pass through `_reconcile_salary_annexure_fields()` — see `onboarding/serializers.py` for CTC-only path, stale payload fixups, statutory flags, component ordering.
- Disable repeat submissions (use loading states) for create/approve/reject/revise/generate-offer.
- **Always refetch** application + annexure + history after actions. Application status drives workflow (`salary_annexure_review`, `approved_annexure`, `offer_sent`, `offer_accepted`); annexure `status` is secondary.
- Check `transition_ok: true` and `result.mode` ("pdf_maker" | "zoho_template"). Display backend `error` / `transition_reason` on failure.
- No separate `/send/` calls needed — side effects (PDF gen, notifications, `automation_engine`, history) are inline.
- Webhook handling is server-side only; frontend polls or uses real-time for status updates.
- Legacy statuses (`salary_annexure_sent`) mapped for compat; new flow uses `salary_annexure_review` → `approved_annexure`.
- See `Onboarding_eSign_Analytics_Guide.md` for live analytics schema (`esign_stats`, preflight rates, TAT, NPS).
