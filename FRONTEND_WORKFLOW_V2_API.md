# Workflow V2 API Handoff for Frontend

Complete frontend integration reference for the **Knowcraft HRMS Workflow V2** covering:
1. CTC, Designation & Department-based Salary Annexure Calculation
2. Customizable Annexure Notes & PDF Preview
3. Draft Save, **Option 1** Candidate Portal Approve/Reject & Revision Loop, and HR Review
4. **Option 2** Direct Offer Letter Drafts, Full Field Editing, Versioning & Zoho Sign Dispatch
5. Onboarding eSign Document Management (Manual Upload vs. Opt-In Auto Statutory Dispatch)
6. Onboarding Journey Milestones & Webhooks

All endpoints below are mounted under `/api` (via `hrms_knowcraft/urls.py` → `onboarding.urls`).

---

## Authentication and Identifiers

- **Protected endpoints**: `Authorization: Bearer <token>` (`IsAuthenticated`).
- **Public portal/preview routes**: Candidate Portal (`/api/candidate-annexure/{token}/...`) and PDF previews (`AllowAny` in current backend; avoid exposing internal preview URLs publicly).
- `{applicationId}`: `JobApplication` UUID.
- `{annexureId}`: `SalaryAnnexure` UUID (serialized as `annexure_id`).
- `{offerId}`: `OfferDocument` UUID (`id`).
- `{taskId}`: `DocumentEsignTask` UUID (`id`).
- `{token}`: `SalaryAnnexure.candidate_portal_token` (`64`-char secure URL token).
- Use `Content-Type: application/json` unless noted (`multipart/form-data` for eSign file uploads; binary `application/pdf` for preview routes).

---

## End-to-End Flow Summary

```text
1. Select Candidate & Calculate Breakup from CTC + Designation + Department
   POST /api/application/calculate-annexure/
        │
2. Save / Edit Salary Annexure + Customize Notes + Preview PDF
   POST /api/salary-annexures/  |  PATCH /api/salary-annexures/{annexureId}/
   GET/PATCH/POST /api/salary-annexures/{annexureId}/notes/
   GET /api/application/{applicationId}/salary-annexure/preview/
        │
   ┌────┴────────────────────────────────────────────────────────┐
   ▼ (Option 1: Send Annexure to Candidate)                      ▼ (Option 2: Direct Offer Letter)
3A. POST /api/salary-annexures/{annexureId}/send-to-candidate/  4. GET/POST /api/application/{applicationId}/offer-letter/draft/
3B. Candidate opens Portal: GET /api/candidate-annexure/{token}/    Edit ALL fields & save versions:
    └─ POST /api/candidate-annexure/{token}/decision/               GET/PATCH /api/offer-letters/{offerId}/
       ├─ reject (reason mandatory) → HR notified                   POST /api/offer-letters/{offerId}/save-version/
       │    → HR revises: POST /api/salary-annexures/{id}/revise/   GET /api/offer-letters/{offerId}/preview/
       └─ approve → HR notified → Keep Approved OR Create Offer     POST /api/offer-letters/{offerId}/send/ (recalls prior sent offer)
        │
5. Offer Accepted → DOJ-0 eSign Documents:
   - Manual upload flow (default, unaffected by auto eSign): bulk-upload / PATCH / send-to-zoho / send-all-to-zoho
   - Direct Statutory auto eSign (opt-in): POST /api/application/{applicationId}/send-statutory-esign/ or /api/esign-docs/send-statutory/
        │
6. Onboarding Journey: GET /api/application/{applicationId}/journey/ ("Day +90 — Onboarding Process Completed")
```

---

## Step 1: Load Candidate & Calculate CTC / Designation / Department Breakup

### 1.1 Load Application & Existing Annexure

```http
GET /api/applications/{applicationId}/
GET /api/salary-annexures/?candidate_id={applicationId}
```

- Only one `SalaryAnnexure` record exists per `JobApplication` (`OneToOneField`). Always check `GET /api/salary-annexures/?candidate_id={applicationId}` before calling `POST /api/salary-annexures/`.

### 1.2 Stateless Annexure Calculator (No DB Write)

Compute the full Structure.xlsx Grade A–E & Department-aware salary breakdown live in the UI when HR enters CTC, Designation, Department, Grade, or PF mode:

```http
POST /api/application/calculate-annexure/
```

**Request Body Parameters:**

| Parameter | Type | Required | Description |
|---|---|---|---|
| `offered_ctc` (or `ctc_annual`) | number | **Yes** | Annual CTC in INR (e.g. `1200000`). |
| `grade` | string | No | `"auto"` (default), `"A"`, `"B"`, `"C"`, `"D"`, or `"E"`. When omitted or `"auto"`, resolved from CTC. |
| `designation` | string | No | Drives variable bonus % (`8%` default; `15%` for `Senior Manager`; `20%` for `Associate Vice President`/`AVP`/`Senior Associate Vice President`/`SAVP`). |
| `department` | string | No | Department name. Teams matching `US Accounts` / `US Taxation` (`tax`, `taxation`, `us accounts`) resolve `variant="us_accounts"` (`6 months` probation, US working hours); others resolve `variant="general"` (`3 months` probation). |
| `pf_mode` | string | No | `"pf_1800"` (default ₹1,800/mo cap), `"pf_25k"` (₹3,000/mo cap; aliases `"pf"`, `"structure"`, `"3000"`), `"full_pf"` (12% of Basic uncapped; alias `"full"`), `"no_pf"` (disabled; aliases `"none"`, `"off"`, `"0"`, `"false"`). |
| `include_pf` | boolean | No | Default `true`. When `false`, forces `pf_mode="no_pf"`. |
| `include_pt` | boolean | No | Default `true`. Applies ₹200/mo Professional Tax when `gross_monthly >= 12000`. |

**Grade Resolution & FBP Caps (Auto-selected when `grade="auto"` or omitted):**

| Grade | Annual CTC Range | HRA Cap | Child Edu | Internet/Tel | LTA | Meal |
|---|---|---|---|---|---|---|
| `A` | `< ₹6,00,100` | 50% of Basic | ₹0 | ₹0 | 0% | ₹0 |
| `B` | `₹6,00,100 – ₹12,50,099` | 50% of Basic | ₹3,000 | ₹500 | 8% of Basic | ₹0 |
| `C` | `₹12,50,100 – ₹25,00,099` | 50% of Basic | ₹3,000 | ₹1,000 | 8% of Basic | ₹8,000 |
| `D` | `₹25,00,100 – ₹40,00,099` | 50% of Basic | ₹3,000 | ₹1,500 | 8% of Basic | ₹8,000 |
| `E` | `>= ₹40,00,100` | 50% of Basic | ₹3,000 | ₹2,500 | 8% of Basic | ₹8,000 |

*(Remaining FBP balance allocates Conveyance up to ₹10,000/mo and then Special / Self-Education Allowance.)*

**Response `200 OK`:**

```json
{
  "success": true,
  "offered_ctc": 1200000,
  "grade": "B",
  "designation": "Senior Analyst",
  "department": "US Accounts",
  "variant": "us_accounts",
  "probation_period": "6 months",
  "bonus_rate": 0.08,
  "pf_mode": "pf_1800",
  "breakdown": {
    "ctc_annual": 1200000,
    "ctc_monthly": 100000,
    "basic_da": 45041,
    "hra": 22520,
    "children_education_allowance": 3000,
    "telephone_internet_allowance": 500,
    "leave_travel_allowance": 3603,
    "meals_allowance": 0,
    "conveyance_allowance": 10000,
    "special_allowance": 6724,
    "books_periodicals": 0,
    "medical_allowance": 0,
    "uniform_allowance": 0,
    "driver_salary": 0,
    "car_maintenance": 0,
    "basket_allowances": 46347,
    "gross_monthly": 91388,
    "employer_pf": 1800,
    "employer_esic": 0,
    "employer_insurance": 300,
    "employer_variable_component": 7407,
    "employer_gratuity": 2166,
    "employer_total": 11673,
    "employee_pf": 1800,
    "employee_pt": 200,
    "employee_esic": 0,
    "employee_total": 2000,
    "net_monthly": 89388
  },
  "readable": {
    "ctc_annual": "₹12,00,000",
    "ctc_monthly": "₹1,00,000",
    "gross_monthly": "₹91,388",
    "net_monthly": "₹89,388",
    "basic_da": "₹45,041",
    "hra": "₹22,520",
    "special_allowance": "₹6,724",
    "employer_pf": "₹1,800",
    "employee_pf": "₹1,800"
  },
  "default_notes": {
    "salary_annexure": { "main_notes": ["..."], "fbp_notes": ["..."], "separation_note": "..." },
    "offer": { "main_notes": ["..."], "fbp_notes": ["..."] }
  },
  "message": "Annexure calculated from CTC, designation, and department using Structure.xlsx & department rules"
}
```

---

## Step 2: Save / Edit Salary Annexure, Customize Notes & Preview PDF

### 2.1 Create Salary Annexure (`POST /api/salary-annexures/`)

Supports **CTC-only minimal payload** OR **full edited salary components**, plus optional `save_as_draft` or `send_to_candidate`:

```http
POST /api/salary-annexures/
```

**Request Body Parameters (`SalaryAnnexureSerializer`):**

| Parameter | Type | Required | Description |
|---|---|---|---|
| `candidate_id` | UUID | **Yes** | `JobApplication` UUID. |
| `designation` | string | **Yes** | Role title. |
| `effective_from` | date | **Yes** | `YYYY-MM-DD`. |
| `ctc_annual` | decimal | **Yes** | Annual CTC. If `basic_da`, `gross_monthly`, and `net_monthly` are omitted, backend runs `calculate_salary_annexure_from_ctc()` automatically. |
| `department` | string | No | Auto-filled from `job.department.name` or `job.mrf.department.name` if omitted. |
| `grade` | string | No | `"A"`–`"E"`; auto-resolved from `ctc_annual` if omitted. |
| `pf_mode` | string | No | `"pf_1800"` \| `"pf_25k"` \| `"full_pf"` \| `"no_pf"`. |
| `gross_monthly`, `net_monthly`, `basic_da`, `basket_allowances` | decimal | No | Optional when using CTC-only calculation; required together when submitting custom breakdown values (`Basic+FBP=Gross`, `Gross+Employer=CTC/12` enforced). |
| `hra`, `children_education_allowance`, `telephone_internet_allowance`, `leave_travel_allowance`, `meals_allowance`, `conveyance_allowance`, `books_periodicals`, `special_allowance`, `medical_allowance`, `uniform_allowance`, `driver_salary`, `car_maintenance` | decimal | No | Monthly FBP allowances. |
| `employer_pf`, `employer_insurance`, `employer_variable_component`, `employer_gratuity`, `employer_esic`, `employer_total` | decimal | No | Monthly employer costs. |
| `employee_pf`, `employee_pt`, `employee_esic`, `employee_total` | decimal | No | Monthly employee deductions. |
| `notes` | string | No | Freeform additional remarks printed under Annexure Notes. |
| `custom_annexure_notes` | object | No | `{ "main_notes": [...], "fbp_notes": [...], "extra_notes": [...], "separation_note": "..." }`. |
| `components` | array | No | Optional `SalaryComponent` rows: `{name, component_type, monthly_amount, annual_amount, is_statutory, order}`. |
| `save_as_draft` / `action` | bool / string | No | Pass `save_as_draft: true` or `action: "draft"` to keep status `"draft"` (`salary_annexure_prep`). Pass `send_to_candidate: true` or `action: "send_to_candidate"` to immediately email the Option 1 candidate portal link. |

### 2.2 Update Existing Draft or Rejected Annexure (`PATCH /api/salary-annexures/{annexureId}/`)

- Allowed when `status` is `"draft"` or `"rejected"`. Accepts any editable field above.

### 2.3 Generate / Save / Dispatch via Application Endpoint (`POST /api/application/{applicationId}/generate-salary-annexure/`)

All body parameters are optional if an annexure already exists; `offered_ctc` is required only when creating a record for the first time:

| Parameter | Type | Description |
|---|---|---|
| `offered_ctc` | number | Creates a new annexure if missing, or recalculates when `recalculate: true` (or `status` in `"draft"`, `"rejected"`). |
| `joining_date` | date | Updates `JobApplication.joining_date` (`YYYY-MM-DD`). |
| `designation`, `department`, `grade`, `pf_mode` | string | Overrides used during CTC calculation. |
| `recalculate` | boolean | Force recalculation of an existing annexure from `offered_ctc`. |
| `action` / `save_as_draft` / `send_to_candidate` | string / bool | `"draft"` (`save_as_draft: true`) saves as Draft; `"send_to_candidate"` (`send_to_candidate: true`) sends Option 1 portal email; default sends to HR review (`salary_annexure_review`). |
| `notes`, `custom_annexure_notes`, `main_notes`, `annexure_notes`, `fbp_notes`, `extra_notes`, `separation_note`, `reset` | various | Optional note overrides/reset applied before generating PDF (`mode: "pdf_maker"`). |

### 2.4 Customize Annexure Notes Endpoints

```http
GET /api/salary-annexures/default-notes/
GET / PATCH / POST /api/salary-annexures/{annexureId}/notes/
```

**Request Parameters for `PATCH` / `POST /api/salary-annexures/{annexureId}/notes/`:**

| Parameter | Type | Description |
|---|---|---|
| `custom_annexure_notes` | object | `{ "main_notes": ["..."], "fbp_notes": ["..."], "extra_notes": ["..."], "separation_note": "..." }`. Any omitted key preserves existing override/default; pass `[]` or `""` where needed. |
| `main_notes` / `annexure_notes` / `main` | string[] \| string \| null | Shorthand to set/clear just main numbered notes (`null` reverts to default). |
| `fbp_notes` / `fbp` | string[] \| string \| null | Shorthand to set/clear just FBP notes (`null` reverts to default). |
| `extra_notes` | string[] \| string \| null | Additional bullet points appended after numbered notes. |
| `separation_note` | string \| null | Custom separation clause displayed on the Salary Annexure. |
| `notes` | string \| null | Free-text remark shown below notes. |
| `reset` | boolean | Set `true` to reset `custom_annexure_notes = null` and `notes = ""` back to defaults. |

**`GET /api/salary-annexures/{annexureId}/notes/` Response:** returns `annexure_id`, `status`, `notes`, `custom_annexure_notes`, `effective_notes` (`{salary_annexure, offer}`), and `defaults`.

### 2.5 Live PDF Preview of Salary Annexure

```http
GET /api/application/{applicationId}/salary-annexure/preview/
```

- **Query parameters (all optional, non-mutating live preview overrides)**:
  `main_notes`, `annexure_notes`, `fbp_notes`, `extra_notes`, `separation_note`, `notes`, `joining_bonus`.
- Returns inline `application/pdf`.

---

## Step 3: Option 1 — Candidate Annexure Review Portal & Revision Loop (or HR Review)

### 3.1 Send Annexure to Candidate Portal

```http
POST /api/salary-annexures/{annexureId}/send-to-candidate/
```
*(Or `POST /api/salary-annexures/{annexureId}/send/` with `{"target": "candidate"}`.)*

- Fails with `400` if `annexure.status == "approved"`.
- Generates/rotates `candidate_portal_token`, renders latest Salary Annexure PDF (`pdf_maker`), moves application to `salary_annexure_review`, emails the candidate a secure link to the portal, and logs `SalaryAnnexureHistory`.
- **Response `200 OK`:**
  ```json
  {
    "message": "Salary annexure sent to candidate with secure portal link",
    "annexure_id": "...",
    "status": "sent",
    "version": 1,
    "portal_url": "https://<frontend>/annexure-review/<token>",
    "token": "<token>",
    "result": { "status": "success", "mode": "pdf_maker", "file_url": "..." }
  }
  ```

### 3.2 Candidate Portal Endpoints (Separate Public Page, Token-Authorized)

| Action | Method & URL | Auth | Parameters | Response Highlights |
|---|---|---|---|---|
| Load annexure data | `GET /api/candidate-annexure/{token}/` | `AllowAny` | Path `token` | Candidate info, `status`, `version`, `can_respond`, `ctc_annual`, `ctc_monthly`, `gross_monthly`, `net_monthly`, `breakup`, `effective_notes`, `pdf_url` |
| View/Download PDF | `GET /api/candidate-annexure/{token}/pdf/` | `AllowAny` | Path `token` | Inline `application/pdf` stream |
| Candidate decision | `POST /api/candidate-annexure/{token}/decision/` | `AllowAny` | `decision` (`"approve"` \| `"reject"`, alias `action`), `reason` (alias `rejection_reason`, **mandatory when `reject`**) | On `reject`: status → `rejected`, app → `rejected_annexure`, emails HR notification. On `approve`: status → `approved`, app → `approved_annexure`, emails HR notification, returns `next_actions: ["keep_approved_annexure", "create_offer_letter"]` |

### 3.3 Revise Annexure After Rejection or Draft (`POST /api/salary-annexures/{annexureId}/revise/`)

Allowed when `annexure.status` is `"rejected"`, `"draft"`, or `"sent"`.

```http
POST /api/salary-annexures/{annexureId}/revise/
```

**Accepted Request Parameters (at least one editable field or note/CTC change required):**
- Top-level: `designation`, `department`, `grade`, `pf_mode`, `effective_from`, `offered_ctc`, `ctc_annual`, `gross_monthly`, `net_monthly`.
- All 22 individual breakup fields: `basic_da`, `basket_allowances`, `hra`, `medical_allowance`, `leave_travel_allowance`, `telephone_internet_allowance`, `books_periodicals`, `uniform_allowance`, `driver_salary`, `car_maintenance`, `meals_allowance`, `special_allowance`, `children_education_allowance`, `conveyance_allowance`, `employer_pf`, `employer_insurance`, `employer_variable_component`, `employer_gratuity`, `employer_esic`, `employee_pf`, `employee_pt`, `employee_esic`.
- Notes: `notes`, `custom_annexure_notes`, `main_notes`, `annexure_notes`, `fbp_notes`, `extra_notes`, `separation_note`, `reset`.
- Optional component rows: `components`.
- Next step action: `save_as_draft` / `action: "draft"` (save new version as draft), `send_to_candidate` / `action: "send_to_candidate"` (immediately resend portal link to candidate), or omit both to move to `salary_annexure_review` and notify HR.
- If `offered_ctc` or `ctc_annual` is updated without component overrides, the backend recalculates the complete structure automatically; otherwise `reconcile_salary_annexure_instance()` keeps totals consistent.

### 3.4 Internal HR Approve / Reject & History

- `POST /api/salary-annexures/{annexureId}/approve/`
  - Optional body: `{ "create_offer": false }` (or `"auto_send_offer": false`) keeps the annexure approved (`approved_annexure`) without automatically dispatching an Offer Letter. Otherwise dispatches Offer Letter via Zoho Sign (`branch_address`/`office_location`, `joining_date` optional).
- `POST /api/salary-annexures/{annexureId}/reject/`
  - Body: `{ "reason": "..." }` (`reason` **required**).
- `GET /api/salary-annexure-history/?annexure_id={annexureId}` or `?job_application_id={applicationId}` (read-only audit trail).

---

## Step 4: Option 2 — Direct Offer Letter Draft, Full Field Editing, Versioning & Send/Resend

HR can create an Offer Letter **directly** (bypassing Candidate Annexure approval) OR **after** Candidate/HR Annexure approval.

### 4.1 Get Populated Fields or Save New Direct Offer Draft

```http
GET /api/application/{applicationId}/offer-letter/draft/
POST /api/application/{applicationId}/offer-letter/draft/
```

- **`GET` Response `200 OK`**: returns `application_id`, `candidate_name`, `application_status`, `latest_offer`, `offer_fields` (pre-populated defaults + latest edits), and `versions` (all `OfferDocument` versions sorted newest first).
- **`POST` Request Parameters** (pass fields either at top level or inside `"offer_fields": { ... }`):

  | Parameter Group | Parameters |
  |---|---|
  | Candidate & Dates | `salutation` (`"Mr."`/`"Ms."`/`"Dr."`), `candidate_name`, `candidate_email`, `candidate_address`, `offer_date`, `joining_date` |
  | Role, Branch & Variant | `designation`, `department`, `branch_location`, `branch_address`, `registered_office_address`, `variant` (`"general"` \| `"us_accounts"`) |
  | Terms & Schedule | `probation_period`, `probation_words`, `notice_period_probation`, `notice_period_confirmation`, `reporting_time`, `working_hours_text`, `joining_bonus` |
  | Compensation Overrides | `offered_ctc`, `salary_breakdown` (object of any `SalaryAnnexure` numeric keys: `basic_da`, `hra`, `gross_monthly`, `net_monthly`, `employer_*`, `employee_*`, `ctc_annual`, etc.) or top-level numeric keys |
  | Notes & Flow | `notes`, `custom_annexure_notes` (or `main_notes`, `annexure_notes`, `fbp_notes`), `send_now` (`true` to recall prior active Zoho offer & send immediately) or `action: "send"` (default saves as Draft `vN` and moves app → `offer_pending`) |

### 4.2 Edit Draft, Save New Version, Preview & Send/Resend (`OfferDocumentViewSet`)

| Action | Method & URL | Parameters & Behaviour |
|---|---|---|
| List versions | `GET /api/offer-letters/?candidate_id={applicationId}` | Lists all `OfferDocument` versions (`version`, `is_latest`, `status`, `offer_fields`, `signed_file_url`, `history`) |
| Edit draft / Save new version | `PATCH /api/offer-letters/{offerId}/` | Updates in-place if `status=="draft"` and `save_new_version` is false; otherwise creates next draft version (`save_new_version: true` or `create_new_version: true`). Re-renders PDF snapshot. |
| Save explicit new version | `POST /api/offer-letters/{offerId}/save-version/` | Creates next draft `v(N+1)` with merged `offer_fields`, marks `is_latest=true`, logs `OfferLetterHistory(action="new_version")`. Returns `201 Created`. |
| Preview exact version PDF | `GET /api/offer-letters/{offerId}/preview/` | Inline `application/pdf` using this version's `offer_fields`; accepts query overrides (`main_notes`, `annexure_notes`, `fbp_notes`, `extra_notes`, `separation_note`, `notes`, `joining_bonus`). |
| Send / Recall & Resend | `POST /api/offer-letters/{offerId}/send/` | Optional inline `offer_fields` updates + `joining_date`, `branch_address`, `zoho_only`. Recalls any previously `sent`/`viewed` Zoho Sign offer for the candidate (`status="cancelled"`, logs `recalled`), dispatches this version via Zoho Sign (`zoho_pdf` mode; or `pdf_maker` offline fallback), and logs `sent` / `resent`. |

### 4.3 Quick Preview & Generate-Offer Endpoints

```http
GET /api/application/{applicationId}/offer-letter/preview/?branch_address=Ahmedabad&joining_date=2027-01-15&offer_id={offerId}
POST /api/application/{applicationId}/generate-offer-letter/
```

- `PreviewOfferLetterV2PDFAPI` (`GET`): query params `branch_address`, `joining_date`, `offer_id` (uses latest `OfferDocument.offer_fields` if omitted), plus `main_notes`, `annexure_notes`, `fbp_notes`, `extra_notes`, `separation_note`, `notes`, `joining_bonus`.
- `GenerateOfferLetterV2API` (`POST`): supports `joining_date`, `branch_address`/`office_location`, `save_as_draft` / `action: "draft"`, `offer_document_id` (to send an existing draft version), plus any `_OFFER_EDITABLE_FIELDS` / note overrides. Returns `result.mode` = `"zoho_pdf"` (direct PDF + pdfplumber signature/date widget positioning; selects US Accounts 6-month vs General 3-month variant automatically) or `"pdf_maker"`.

---

## Step 5: Onboarding eSign Documents (Manual Upload Isolated from Auto Generation)

### Isolation Guarantee
The auto-eSign statutory pipeline (`send-statutory/`, `send-statutory-esign/`) **never interferes** with HR's manual upload workflow:
1. Scheduled DOJ-0 automation (`onboarding_tasks.py`) runs with `auto_send_statutory=False`, creating pending `DocumentEsignTask` rows + HR upload tasks, and only auto-sending documents HR has manually uploaded (`status="ready"`).
2. Uploading a `source_file` via `POST /api/esign-docs/`, `PATCH/PUT /api/esign-docs/{taskId}/`, or `POST /api/esign-docs/bulk-upload/` stamps `source_meta` with `{"manual_upload": true, "auto_generated": false, "direct_zoho": false}` while preserving non-auto metadata (such as `IT_ASSET` serial/model).
3. `send-to-zoho/`, `send-all-to-zoho/`, and batch `send-statutory/` / `send-statutory-esign/` **never overwrite** a manually uploaded PDF unless `force_regenerate: true` is explicitly sent.

### 5.1 Manual eSign Upload & Dispatch Endpoints (`DocumentEsignTaskViewSet`)

| Action | Method & URL | Parameters | Notes |
|---|---|---|---|
| List / Retrieve | `GET /api/esign-docs/?job_application_id={id}&status={status}`<br>`GET /api/esign-docs/{taskId}/` | Query filters `job_application_id`, `status` | Returns `work_email` & `work_email_exists` |
| Single create / upload | `POST /api/esign-docs/`<br>`PATCH / PUT /api/esign-docs/{taskId}/` | `job_application`, `doc_type`, `source_file`, `generated_at`, `source_meta` | Requires candidate `work_email`. Uploading `source_file` sets `status="ready"` & marks `manual_upload=true`. |
| Bulk multipart upload & send | `POST /api/esign-docs/bulk-upload/` | Form field `job_application` (UUID) + file fields `doc_type__<CODE>` (`SA`, `NDA`, `BOND`, `ISMS_1`, `ISMS_2`, `FORM_2`, `NOMINATION_INS`, `KRA`, `FORM_F`, `FORM_11`, `IT_ASSET`, `UNDERTAKING`) | Requires `work_email`. Clears `auto_generated`, sets `manual_upload=true`, saves `source_meta`, and immediately calls `send_document_to_zoho_sign()` (`200` all OK; `207` partial failure). |
| Send one document | `POST /api/esign-docs/{taskId}/send-to-zoho/` | Optional when triggering direct statutory: `auto_generate` (`false` default), `extra_data`, `branch_address`, `joining_date`, `role_overrides` | Manually uploaded files **always** use `send_document_to_zoho_sign()`. Pending tasks without `source_file` return `400` unless `auto_generate: true` for statutory types (`SA`, `NDA`, `BOND`, `ISMS_1`, `ISMS_2`). |
| Send all ready documents | `POST /api/esign-docs/send-all-to-zoho/` | `job_application` (**required**), `include_auto_statutory` (boolean, default `false`; alias `auto_generate`) | Requires `work_email`. By default sends **only** `status="ready"` documents with an uploaded `source_file`. Pass `include_auto_statutory: true` to also auto-generate & send `pending` statutory tasks. |

### 5.2 Opt-In Direct Statutory Auto-eSign Endpoints (`SA`, `NDA`, `ISMS_1`, `ISMS_2`, `BOND`)

*(Note: `HANDBOOK` is excluded from auto-eSign and preflight checks.)*

```http
POST /api/application/{applicationId}/send-statutory-esign/
POST /api/esign-docs/send-statutory/
GET  /api/application/{applicationId}/statutory-esign/{doc_type}/preview/?branch_address=...&joining_date=...&use_ocr=true
```

**Body Parameters (`send-statutory/` & `send-statutory-esign/`):**

| Parameter | Type | Default | Description |
|---|---|---|---|
| `job_application` | UUID | **Required on `/esign-docs/send-statutory/`** | Candidate `JobApplication` UUID. |
| `doc_types` | string[] | `["SA","NDA","ISMS_1","ISMS_2"]` (+ `"BOND"` if bond applicable) | Subset of `SA`, `NDA`, `BOND`, `ISMS_1`, `ISMS_2`. Invalid types return `400`. |
| `include_bond` | boolean | auto (`is_bond_applicable`) | Force include/exclude `BOND`. |
| `is_quicksend` | boolean | `true` | Submit immediately in Zoho Sign (`status="sent"`). |
| `zoho_only` | boolean | `false` | Fail with `400` instead of returning `"ready_fallback"` if Zoho credentials or candidate email are missing. |
| `force_resend` | boolean | `false` | Re-generate/re-send even if status is already `sent` / `viewed` / `signed` / `completed`. |
| `force_regenerate` | boolean | `false` | Set `true` to regenerate statutory PDF even if HR manually uploaded a `source_file` (default `false` returns `"skipped_manual_upload"`). |
| `role_overrides` | list / dict | `null` | Custom signer overrides for HR / Candidate / Bond Official roles. |
| `branch_address`, `joining_date`, `extra_data` | various | `null` | Override branch address, joining date, or bond/custom fields. |

**Statutory Preflight Guard (`OnboardingForm.has_required_esign_preflight_fields()`):**
Before auto-generating a statutory PDF (unless preserved as `manual_upload`), `OnboardingForm` must have all 7 fields populated: `gender`, `permanent_address_aadhar`, `pan_number`, `father_name`, `age`, `notice_period_probation`, `notice_period_confirmation`. Missing fields return `"status": "ready_fallback"`, `"mode": "preflight_missing"` and create an HR task instead of sending blank statutory PDFs.

---

## Step 6: Onboarding Journey & Zoho Sign Webhook

- **Onboarding Journey Milestones**:
  ```http
  GET /api/application/{applicationId}/journey/
  ```
  The Day +90 milestone (`key: "it_ticket_closed"`) returns:
  `"label": "Day +90 — Onboarding Process Completed"`.

- **Zoho Sign Webhook**:
  ```http
  POST /api/zohosign/webhook/
  ```
  Accepts Zoho JSON or form-urlencoded payloads. Matches `document_ids[0].document_id` against `OfferDocument.zoho_document_id` or `DocumentEsignTask.zoho_document_id` (with fallback to `zoho_request_id` for `DocumentEsignTask`).
  - `RequestViewed` → `viewed`
  - `RequestSigningSuccess` → `signed`
  - `RequestCompleted` → `completed` (`OfferDocument`: sets `offer_accepted_date` & moves app → `offer_accepted`; `DocumentEsignTask`: downloads signed PDF & sets `is_undertaking_signoff_completed=true` when `doc_type=="UNDERTAKING"`)
  - `RequestRejected` → `declined` (`OfferDocument`: records `offer_decline_reason` & moves app → `offer_rejected`)
  - `RequestExpired` → `expired`
