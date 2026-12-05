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

Example request:

```json
{
  "candidate_id": "APPLICATION_UUID",
  "designation": "Associate",
  "effective_from": "2026-12-01",
  "gross_monthly": 90000,
  "ctc_annual": 1200000,
  "net_monthly": 80000,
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

Required form values include `candidate_id`, `designation`, `effective_from`,
`gross_monthly`, `ctc_annual`, and `net_monthly`. Monetary values should be sent
as numbers (or decimal strings); the example values above are illustrative and
must be calculated/entered according to the compensation offer.

**Important current behavior:** Creation immediately marks the annexure `sent`
and attempts the application transition to `salary_annexure_review`. If that
transition succeeds, the backend generates and stores the PDF using the local
PDF generator and sends an HR approval notification. There is no
create-as-draft option in this flow. The create response is serializer data;
refresh the annexure list by `candidate_id` if the UI needs the persisted
`annexure_id` or latest status.

If creation returns an error because an annexure already exists, reload it
instead of retrying the create request.

### 3. Preview the salary annexure

```http
GET /api/application/{applicationId}/salary-annexure/preview/
```

Returns an inline PDF (`Content-Type: application/pdf`). Open the response in
a browser PDF viewer or download it as a blob. The route allows unauthenticated
access in the current backend; the frontend should still use the authenticated
application flow and avoid exposing candidate links publicly.

Optional: regenerate/re-render and re-send for review:

```http
POST /api/application/{applicationId}/generate-salary-annexure/
```

Body (both fields optional):

```json
{
  "offered_ctc": 1200000,
  "joining_date": "2026-12-01"
}
```

Prefer omitting `offered_ctc` when a complete annexure record already exists.
If there is no record, this endpoint can create one from `offered_ctc` using
backend-generated default estimates; it does not accept a full component
breakdown. Do not use those estimates as a substitute for the salary form.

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

Show this action after the annexure has been approved. The endpoint dispatches
the offer; it is not just a preview/generation operation.

```http
POST /api/application/{applicationId}/generate-offer-letter/
```

Body:

```json
{
  "joining_date": "2026-12-01",
  "branch_address": "Ahmedabad"
}
```

Both fields are optional. `joining_date` defaults to the application's saved
joining date; when provided, the backend saves it. `branch_address` is an
optional offer-letter prefill value.

When Zoho Sign is configured and the candidate has an email, the backend sends
the document through Zoho Sign. Otherwise it generates a local PDF. The
response's `result.mode` identifies the path:

```json
{
  "message": "Offer letter auto-generated and dispatched successfully via V2 workflow",
  "result": {
    "status": "success",
    "mode": "zoho_template",
    "request_id": "ZOHO_REQUEST_ID",
    "document_id": "ZOHO_DOCUMENT_ID",
    "offer_document_id": "OFFER_DOCUMENT_UUID"
  }
}
```

Local PDF response:

```json
{
  "message": "Offer letter auto-generated and dispatched successfully via V2 workflow",
  "result": {
    "status": "success",
    "mode": "pdf_maker",
    "offer_document_id": "OFFER_DOCUMENT_UUID",
    "file_url": "https://..."
  }
}
```

After dispatch, refresh the application status and show the resulting offer
state. Zoho Sign completion/rejection is reflected asynchronously by the
backend webhook.

## Annexure fields

| Field | Type | Notes |
|---|---|---|
| `candidate_id` | UUID | Required on create; Job Application UUID |
| `designation` | string | Required |
| `effective_from` | date | Required; `YYYY-MM-DD` |
| `gross_monthly` | decimal | Required |
| `ctc_annual` | decimal | Required |
| `net_monthly` | decimal | Required |
| `notes` | string | Optional |
| `basic_da`, `basket_allowances`, `hra`, `medical_allowance`, `leave_travel_allowance`, `telephone_internet_allowance`, `books_periodicals`, `uniform_allowance`, `driver_salary`, `car_maintenance`, `meals_allowance`, `special_allowance`, `children_education_allowance`, `conveyance_allowance` | decimal | Monthly compensation inputs |
| `employer_pf`, `employer_insurance`, `employer_variable_component`, `employer_gratuity`, `employer_esic`, `employer_total` | decimal | Employer cost inputs |
| `employee_pf`, `employee_pt`, `employee_esic`, `employee_total` | decimal | Employee deductions inputs |
| `components` | array | Optional component rows; `name`, `component_type`, `monthly_amount`, `annual_amount`, `is_statutory`, `order` |

## UI/error handling notes

- Disable repeat submissions while create, approve/reject, revise, or offer
  dispatch requests are pending.
- After workflow actions, refetch application, annexure, and (if displayed)
  annexure history. Do not infer the final application status solely from the
  annexure record's `status`.
- Display API validation responses and the backend's `error` message; do not
  treat an HTTP 200 response as proof that a state transition succeeded unless
  `transition_ok` is true when that field is present.
- Current backend transitions and side effects run as part of these requests.
  Avoid calling the separate `/send/` action after create or revise.
- Annexure record statuses: `draft`, `sent`, `approved`, `rejected`.
- Main application workflow statuses include `salary_annexure_review`,
  `approved_annexure`, `rejected_annexure`, and `offer_sent`.
