# Onboarding Workflow V2: Auto-Generation & E-Signature Architecture

This document provides a comprehensive technical and operational overview of the **Onboarding Workflow V2** implemented for Knowcraft Analytics HRMS.

> [!IMPORTANT]
> **Implementation Status** (last updated: **2025-01-10** — fully synchronized to live `onboarding/utils/zoho_sign.py`, `serializers.py`, `pdf_maker.py`, `models.py`, `.env`, and `ESIGN_ZOHO_TEMPLATE_PLAN.md`):
> - **Offer Letter**: Direct PDF upload + dynamic signature/date field placement (`_create_zoho_offer_pdf_request()`, `_extract_offer_signature_field_rects(pdfplumber)`, `_build_offer_zoho_action_fields`). Uses `ZOHO_OFFER_LETTER_TEMPLATE_ID=1890000002163380` (US variant `1890000002164142` via `resolve_offer_template_id()` / `_is_us_offer_variant()` for 6m probation). Mode: `"zoho_pdf"` (preferred) or `"pdf_maker"` fallback. Full `OfferDocument` support (versioning, `offer_fields` overrides, `recall_zoho_offer()`).
> - **Salary Annexure**: **Locked to `pdf_maker`** (`ZOHO_SALARY_ANNEXURE_TEMPLATE_ID=""`; Zoho path disabled in `send_salary_annexure_v2_zoho()`). Full `_reconcile_salary_annexure_fields()` + `SalaryAnnexureSerializer` invariants enforced (`CTC-only`, `Basic+FBP=Gross`, `C+D=CTC`, FBP allocation, PF normalization, grade resolution).
> - **Statutory eSign (SA, NDA, BOND, ISMS_*, HANDBOOK)**: `send_statutory_document_to_zoho()` + preflight guard (`OnboardingForm.has_required_esign_preflight_fields()`), PDF gen + `_extract_statutory_signature_field_rects()` (per-page right-side candidate sigs + final page fields), `source_meta={"auto_generated": true, "direct_zoho": true}`.
> - **Undertaking**: Dedicated Zoho **template** via `send_undertaking_signoff()`.
> - **Webhook**: Unified (`zoho_document_id` preferred from `document_ids[]`, fallback `request_id`); updates `OfferDocument`/`DocumentEsignTask`; triggers `automation_engine`, `download_completed_sign_document()`, special UNDERTAKING flag.
> - **Modes**: Explicit `"zoho_pdf" | "pdf_maker" | "preflight_missing" | "manual_upload_preserved"`. Full backward compat with all `[LEGACY]` functions.
> - **KRA**: Remains manual (Option B). Docs now authoritative for HR, frontend, and future statutory template work.

---

## 1. Executive Summary

In Workflow V1 (Legacy), preparation and upload of the Salary Annexure and formal Offer Letter relied on manual document preparation and uploads by HR coordinators. 

**Workflow V2** transforms this into an **automated, high-fidelity PDF + Zoho Sign pipeline** (no reliance on Zoho templates for Offer/Statutory to avoid clipping issues):

1. **Automated Salary Annexure**: 3-page PDF matching `ANNEXURE.pdf` using `pdf_maker` (permanent), `compute_offer_compensation()`, `_reconcile_salary_annexure_fields()` invariants.
2. **Automated Offer Letter**: 5-page PDF matching `Offer Letter - Archit Jindal.pdf` + direct Zoho upload with auto-detected signature/date fields (`pdfplumber`).
3. **Statutory eSign Documents** (SA, NDA, BOND, ISMS_1/2): PDF from `Statutory Documents/` folder, per-page candidate signatures (right side), final-page multi-signer fields, preflight guard on OnboardingForm.
4. **Undertaking**: Uses dedicated Zoho template.
5. **Dual Modes**: `zoho_pdf` (preferred, with positioned fields) or `pdf_maker` fallback. Full backward compatibility for legacy manual upload + old template functions (marked `[LEGACY]`).
6. **Webhook & Analytics**: Unified handling for `OfferDocument` + `DocumentEsignTask` using `zoho_document_id`; analytics in `Onboarding_eSign_Analytics_Guide.md`.

---

## 2. End-to-End Workflow Diagram (Production)

```mermaid
flowchart TD
    Start(["Candidate Selected / Approved"]) --> S3_Create["Create SalaryAnnexure Record<br/>POST /api/salary-annexures/ (with candidate_id)"]
    
    subgraph S3["Stage 3: Salary Annexure (pdf_maker only)"]
        S3_Create --> S3_Gen["POST /generate-salary-annexure/<br/>_reconcile_salary_annexure_fields() + generate_salary_annexure_pdf()"]
        S3_Gen --> S3_Preview["GET /salary-annexure/preview/ (instant)"]
        S3_Gen --> S3_Status["status: salary_annexure_review"]
        S3_Status --> S3_Decision{"HR Review"}
        S3_Decision -- Revise --> S3_Revise["POST /revise/ or update record"]
        S3_Revise --> S3_Gen
        S3_Decision -- Approve --> S3_Approve["POST /approve/<br/>status: approved_annexure"]
    end

    S3_Approve --> S4_Gen["POST /generate-offer-letter/<br/>send_offer_letter_v2_zoho()"]
    
    subgraph S4["Stage 4: Offer Letter (zoho_pdf preferred)"]
        S4_Gen --> Resolve["resolve_offer_template_id() + _is_us_offer_variant()"]
        Resolve --> GenPDF["generate_offer_letter_pdf(for_esign=True)"]
        GenPDF --> Rects["_extract_offer_signature_field_rects(pdfplumber)"]
        Rects --> ZohoPDF["_create_zoho_offer_pdf_request()<br/>POST /requests → PUT fields → /submit"]
        ZohoPDF --> OfferDoc["OfferDocument(status=sent, zoho_document_id, versioned, offer_fields overrides)"]
        OfferDoc --> S4_Status["status: offer_sent<br/>automation_engine()"]
    end

    subgraph Statutory["Stage 5: Statutory eSign (D-5 / DOJ-0)"]
        S4_Status --> StatGen["send_statutory_documents_to_zoho()"]
        StatGen --> Preflight{"OnboardingForm Preflight?<br/>(Gender, PAN, FatherName,<br/>PermAddr, Age, Notices)"}
        Preflight -- Missing --> Task["Create HR Task<br/>status=pending (ready_fallback)"]
        Preflight -- OK --> StatPDF["generate_statutory_document_pdf()<br/>+ _extract_statutory_signature_field_rects()<br/>(per-page right cand sig + final fields)"]
        StatPDF --> StatZoho["send_statutory_document_to_zoho()<br/>_upload_pdf_attach_fields_and_submit()"]
        StatZoho --> EsignTask["DocumentEsignTask(status=sent, zoho_document_id, source_meta=auto_generated)"]
    end

    subgraph S5["Stage 6: Candidate Acceptance & Webhook"]
        OfferDoc & EsignTask --> ZohoLink["Zoho emails candidate link"]
        ZohoLink --> Sign["Candidate signs (per-page for statutory)"]
        Sign --> Webhook["POST /zohosign/webhook/"]
        Webhook --> Parse["Prefer document_id match on OfferDocument or DocumentEsignTask"]
        Parse --> Events{"Event"}
        Events -- Completed --> Complete["status=completed<br/>download PDF<br/>automation_engine(offer_accepted)<br/>offer_accepted_date"]
        Events -- Rejected --> Reject["status=declined<br/>automation_engine(offer_rejected)"]
    end

    Complete --> S6["Stage 7: IT Provisioning, Undertaking (template), Joined"]
    
    style StatGen fill:#a5f3fc
    style Preflight fill:#fde047
    style OfferDoc fill:#22c55e
    style EsignTask fill:#22c55e
```

---

## 3. Sequence Diagram (API & Systems Interaction)

```mermaid
sequenceDiagram
    autonumber
    actor HR as HR Coordinator / Manager
    participant UI as HRMS Frontend
    participant API as Django Backend API
    participant Engine as Automation Engine
    participant PDF as pdf_maker + pdfplumber
    participant Zoho as Zoho Sign Service
    actor Candidate as Candidate

    %% Step 3: Salary Annexure (pdf_maker locked)
    Note over HR,Candidate: Step 3: Salary Annexure (pdf_maker only)
    HR->>UI: Enter compensation details (CTC, grade, pf_mode, etc.)
    UI->>API: POST /api/salary-annexures/ (candidate_id + fields)
    API->>API: SalaryAnnexureSerializer + _reconcile_salary_annexure_fields()
    API->>API: Enforce invariants (Basic+FBP=Gross, C+D=CTC, allocate_fbp_components, normalize_pf_mode, resolve_grade_from_ctc)
    API->>Engine: automation_engine(..., "salary_annexure_review")
    HR->>UI: Click "Generate Annexure"
    UI->>API: POST /api/application/{id}/generate-salary-annexure/
    API->>PDF: generate_salary_annexure_pdf() → 3-page ANNEXURE.pdf match
    API->>API: Save to candidate.documents.salary_annexure
    API-->>UI: 200 OK (mode: "pdf_maker")
    HR->>UI: Review & Approve Annexure
    UI->>API: POST /api/salary-annexures/{id}/approve/
    API->>Engine: automation_engine(..., "approved_annexure")
    API-->>UI: 200 OK

    %% Step 4: Offer Letter (zoho_pdf direct)
    Note over HR,Candidate: Step 4: Offer Letter V2 (direct PDF + positioned fields)
    HR->>UI: Reconfirm joining date/branch → "Send Offer Letter"
    UI->>API: POST /api/application/{id}/generate-offer-letter/
    API->>API: resolve_offer_template_id() (_is_us_offer_variant() for 6m probation)
    API->>PDF: generate_offer_letter_pdf(for_esign=True) → 5-page match
    API->>PDF: _extract_offer_signature_field_rects(pdfplumber underlines)
    API->>Zoho: _create_zoho_offer_pdf_request() → POST /requests (PDF upload) + PUT positioned sig/date fields + /submit
    API->>API: Create/update OfferDocument (zoho_document_id, raw_response, offer_fields snapshot, versioned)
    API->>Engine: automation_engine(..., "offer_sent")
    API-->>UI: 200 OK (mode: "zoho_pdf", document_id, offer_document_id)

    %% Step 5: Statutory eSign (D-5/DOJ-0)
    Note over HR,Candidate: Step 5: Statutory (SA/NDA/BOND/ISMS/HANDBOOK)
    API->>API: send_statutory_documents_to_zoho()
    API->>API: OnboardingForm.has_required_esign_preflight_fields() guard
    API->>PDF: generate_statutory_document_pdf() + _extract_statutory_signature_field_rects() (per-page right-side cand sigs + final-page fields)
    API->>Zoho: _upload_pdf_attach_fields_and_submit() → DocumentEsignTask (source_meta=auto_generated)
    API->>Engine: automation_engine(..., "documents_for_esign_sent")

    %% Step 6: Candidate Acceptance & Webhook
    Note over HR,Candidate: Step 6: Signing + Webhook
    Candidate->>Zoho: Review & e-sign (Offer + per-page statutory)
    Zoho->>API: POST /api/zohosign/webhook/ (RequestCompleted / Rejected / Viewed)
    API->>API: Lookup by document_id (OfferDocument.zoho_document_id or DocumentEsignTask.zoho_document_id); fallback request_id
    API->>API: Update status, download_completed_sign_document() if completed
    API->>Engine: automation_engine(offer_accepted / offer_rejected); set offer_accepted_date, is_undertaking_signoff_completed, etc.
    Engine->>UI: Trigger IT ticket, notifications
```

---

## 4. Key Business Rules & Compliance

### 4.1 Probation & Notice Period Rules

As defined in **Workflow V2.xlsx (Row 22)**:

| Department | Probation Period | In Words | Notice Period (Probation) | Notice Period (Confirmed) |
| :--- | :--- | :--- | :--- | :--- |
| **US Taxation Team** | **6 months** | `six (6) months` | 1 Month | 2 Months |
| **All Other Departments** (Engineering, Valuation, Advisory, HR, etc.) | **3 months** | `three (3) months` | 1 Month | 2 Months |

* **Reporting Time**: `10:30 AM` at designated office location.
* **Registered Office**: `14th Floor, 1410, West Wing, Venus Stratum, Jhansi Ki Rani, B/H GSRTC Bus Stop, Nehrunagar Ahmedabad – 380015`.

---

### 4.2 Document Layout Specifications

#### Salary Annexure (3 Pages matching `ANNEXURE.pdf`)
* **Page 1: Annexure A (Compensation & Benefits Statement)**
  * Section A: Gross Fixed Pay (Basic Salary + Flexible Benefit Plan Basket)
  * Section B: Statutory Employer Contributions (Employer PF @ 12%, Employer ESIC)
  * Section C: Total Fixed Pay (Section A + Section B)
  * Section D: Variable Pay & Other Benefits (Group Term Insurance, Variable Component, Gratuity)
  * Section E: Total Cost to Company (CTC = Section C + Section D)
  * Notes 1 to 3: Gratuity vesting (5 years), medical insurance coverage, and variable pay terms.
* **Page 2: Notes 4 to 9 & FBP Table I**
  * Flexible Benefit Plan (FBP) components: HRA, Children Education, Telephone/Internet, Leave Travel Allowance (LTA), Food Coupons, Conveyance, Books & Periodicals / Special Allowance.
  * Notes on declarations, bills submission, and tax exemptions.
* **Page 3: Statutory Rules & Tax Terms**
  * Tax deductions at source (TDS) under Income Tax Act, 1961.
  * Investment declaration timelines, mid-year review policies, and authorized signature.

#### Formal Offer Letter (5 Pages matching `Offer Letter - Archit Jindal.pdf`)
* **Page 1: Formal Offer Appointment**
  * Addressed to candidate, designation, office location, annual CTC, proposed joining date, and formal acceptance acknowledgment block.
* **Pages 2–3: Annexure A (Terms & Conditions)**
  * Working hours (Monday to Friday, 45 hours/week), attendance policies.
  * Dynamic probation period (6 months for US Taxation, 3 months for other teams).
  * Notice period (1 month during probation, 2 months post-confirmation).
  * Strict confidentiality, intellectual property, data security, non-solicitation, and separation terms.
* **Page 4: Joining Formalities Checklist**
  * Relieving letter & experience certificate from previous employers.
  * Last 3 months' salary slips, Form 16 / Tax statements.
  * Academic transcripts (10th, 12th, Graduation, Post-Graduation).
  * Identity & address proofs (Aadhaar card, PAN card, passport-size photographs).
* **Page 5: Annexure B (Itemized Remuneration Structure)**
  * Monthly & Annual breakdown of Basic, HRA, FBP Allowances, Gross Monthly.
  * Employee deductions (Employee PF, Professional Tax, ESIC, Total Deductions).
  * Net monthly take-home pay statement.

---

## 5. API Reference & Endpoints

> [!NOTE]
> All V2 routes are registered in `onboarding/urls.py`. Backward-compat class aliases are set so existing imports don't break.

### 1. Auto-Generate Salary Annexure

The annexure is a **data record plus a generated PDF**. Do not call the V2 generate endpoint as a replacement for creating the salary record.

#### 1A. Create the Salary Annexure record

* **URL**: `POST /api/salary-annexures/`
* **View**: `SalaryAnnexureViewSet` (uses `SalaryAnnexureSerializer`)
* **Payload** (minimal; reconciliation fills the rest):
  ```json
  {
    "candidate_id": "<job-application-uuid>",
    "designation": "Associate",
    "department": "Engineering",
    "grade": "A2",
    "pf_mode": "standard",
    "effective_from": "2025-01-15",
    "ctc_annual": 1200000,
    "basic_da": 45000,
    "gross_monthly": 90000,
    "notes": "Standard package",
    "components": [
      {"component_type": "HRA", "amount": 18000},
      {"component_type": "Special Allowance", "amount": 15000}
    ]
  }
  ```
* `candidate_id` (UUID) is required and maps to `SalaryAnnexure.job_application`.
* Serializer calls `_reconcile_salary_annexure_fields()` to enforce invariants (`Basic+FBP=Gross`, `C+D=CTC`, auto-allocate FBP if missing, normalize PF, resolve grade from CTC if omitted, recompute all derived totals).
* Only **one** `SalaryAnnexure` per Job Application (get_or_create).
* On success: sets status, triggers `automation_engine(..., "salary_annexure_review")`, generates PDF via pdf_maker, logs history, sends HR notification.

#### 1B. Generate / re-render the Salary Annexure PDF

* **URL**: `POST /api/application/<id>/generate-salary-annexure/`
* **View**: `GenerateSalaryAnnexureV2API`
* **Permission**: `IsAuthenticated` (HR / Admin)
* **Payload** *(optional; uses serializer reconciliation if creating)*:
  ```json
  {
    "offered_ctc": 1200000,
    "joining_date": "2025-01-15",
    "pf_mode": "standard"
  }
  ```
* **Execution mode**:

  | Situation | Behaviour |
  |:---|:---|
  | Existing `SalaryAnnexure` record | Loads record (post-reconciliation), calls `generate_salary_annexure_pdf()`, saves to `candidate.documents.salary_annexure` |
  | No record + `offered_ctc` supplied | Creates basic record via serializer (triggers `_reconcile_salary_annexure_fields` + CTC-only calc path), then generates PDF |
  | No record + no `offered_ctc` | Returns `400 Bad Request`; create via `/api/salary-annexures/` first |
  | Zoho Salary Annexure template | Disabled (`ZOHO_SALARY_ANNEXURE_TEMPLATE_ID=""`); **pdf_maker** is permanent active mode |

* **State Transition**: `<any>` → `salary_annexure_review` via `automation_engine()`
* **Response `200 OK`** (pdf_maker mode):
  ```json
  {
    "message": "Salary annexure auto-generated and sent for approval via V2 workflow",
    "annexure_id": "<salary-annexure-uuid>",
    "transition_ok": true,
    "transition_reason": null,
    "result": {
      "status": "success",
      "mode": "pdf_maker",
      "file_url": "https://hireprostorage.blob.core.windows.net/media/salary-annexure.pdf"
    }
  }
  ```

> [!NOTE]
> Salary Annexure review is HR-only (no candidate e-sign). PDF uses `pdf_maker.py` (high-fidelity matching ANNEXURE.pdf layout). After approval (`/approve/`), proceeds to Offer Letter. All math invariants documented in `_reconcile_salary_annexure_fields()`.

### 2. Preview Salary Annexure PDF

* **URL**: `GET /api/application/<id>/salary-annexure/preview/`
* **View**: `PreviewSalaryAnnexureV2PDFAPI`
* **Response**: Binary stream — `Content-Type: application/pdf`, `Content-Disposition: inline`.

### 3. Approve / Reject Salary Annexure

Managed via `SalaryAnnexureViewSet` (DRF router registered at `/api/salary-annexures/`):

| Action | URL | State Transition |
|:---|:---|:---|
| **Approve** | `POST /api/salary-annexures/<id>/approve/` | `salary_annexure_review` → `approved_annexure` |
| **Reject** | `POST /api/salary-annexures/<id>/reject/` | `salary_annexure_review` → `rejected_annexure` |

* **Approve Response `200 OK`**:
  ```json
  { "message": "Salary annexure approved" }
  ```

### 4. Auto-Generate and Dispatch Offer Letter

* **URL**: `POST /api/application/<id>/generate-offer-letter/`
* **View**: `GenerateOfferLetterV2API`
* **Permission**: `IsAuthenticated` (HR / Admin)
* **Payload** (optional overrides):
  ```json
  {
    "joining_date": "2025-01-15",
    "branch_address": "...",
    "candidate_name": "...",
    "variant": "us_taxation",
    "extra_data": { ... }
  }
  ```
* **Prerequisite**: `approved_annexure` status.
* **Execution** (see `send_offer_letter_v2_zoho()`):

  | Condition | Mode | Behaviour |
  |:---|:---|:---|
  | Zoho creds + recipient_email | **zoho_pdf** (preferred) | `generate_offer_letter_pdf(for_esign=True)` → `_create_zoho_offer_pdf_request()` (PDF upload + positioned sig/date fields via pdfplumber) → `OfferDocument` (versioned, `zoho_document_id`, `raw_response`, `offer_fields`) |
  | No creds or `zoho_only=False` fallback | `pdf_maker` | Local PDF saved to `OfferDocument.signed_file` |
  | US Taxation / explicit variant | Uses `ZOHO_OFFER_LETTER_US_TEMPLATE_ID` for variant detection only (not template dispatch) | 6m probation + US rules via `_is_us_offer_variant()` |

* **State Transition**: `approved_annexure` → `offer_sent`.
* **OfferDocument** supports versioning (`is_latest`, `version`), `offer_fields` snapshot for overrides/re-dispatch, `recall_zoho_offer()`.
* **Response** (`zoho_pdf`):
  ```json
  {
    "message": "Offer letter auto-generated and dispatched successfully via V2 workflow",
    "result": {
      "status": "success",
      "mode": "zoho_pdf",
      "request_id": "...",
      "document_id": "...",
      "offer_document_id": "...",
      "version": 1
    }
  }
  ```

> [!NOTE]
> No longer relies on Zoho template prefill for Offer (avoids white-box clipping). Uses `build_offer_letter_v2_prefill()` internally for PDF content. Webhook uses `zoho_document_id`. See `ESIGN_ZOHO_TEMPLATE_PLAN.md` for full current architecture. `resolve_branch_location()`, `_format_num_v2()`, notes resolution all live in `zoho_sign.py`.

### 5. Preview Offer Letter PDF

* **URL**: `GET /api/application/<id>/offer-letter/preview/`
* **View**: `PreviewOfferLetterV2PDFAPI`
* **Response**: Binary stream — `Content-Type: application/pdf`, `Content-Disposition: inline`.

### 6. Zoho Sign Webhook Endpoint (`@csrf_exempt def zoho_sign_webhook(request)`)

* **URL**: `POST /api/zohosign/webhook/`
* **Payload Handling**: Accepts both raw JSON and `application/x-www-form-urlencoded` (reassembles from form fields containing JSON strings). Robust parsing with fallbacks.
* **Lookup Logic** (production-accurate):
  1. Prefer `document_ids[0].document_id` → query `OfferDocument.zoho_document_id` then `DocumentEsignTask.zoho_document_id`
  2. Fallback to `request_id` for legacy `DocumentEsignTask.zoho_request_id`
* **Event Mapping**:
  | Event | Action |
  |------|--------|
  | `RequestViewed` | status=`viewed`, `viewed_at` (for EsignTask) |
  | `RequestSigningSuccess` | status=`signed`, `signed_at` |
  | `RequestCompleted` | status=`completed`, `completed_at`; for Offer: set `offer_accepted_date`, `automation_engine(..., 'offer_accepted')`; for EsignTask: `download_completed_sign_document()`, set `is_undertaking_signoff_completed=True` if UNDERTAKING |
  | `RequestRejected` | status=`declined`; for Offer: save reason to `offer_decline_reason` + ApprovalNote, `automation_engine(..., 'offer_rejected')`; for others: `decline_reason` |
  | `RequestExpired` | status=`expired` |

* **Error Handling**: Returns appropriate JSON (`{"status": "ok"}`, `not_found`, etc.). Logs extensively.
* **Supports both `OfferDocument` and `DocumentEsignTask`** (unified analytics).

---

## 6. Environment Variables & Current Configuration

| Variable | Default in `settings.py` | Current `.env` Value | Status |
|:---|:---|:---|:---|
| `ZOHO_SALARY_ANNEXURE_TEMPLATE_ID` | `""` | *(commented out / empty)* | ✅ Intentionally disabled; **pdf_maker** is the only active mode for Salary Annexure |
| `ZOHO_OFFER_LETTER_TEMPLATE_ID` | `"1890000002163380"` | `"1890000002163380"` | ✅ Active (General Offer Letter template) |
| `ZOHO_OFFER_LETTER_US_TEMPLATE_ID` | `"1890000002164142"` | `"1890000002164142"` | ✅ Active (US variant) |
| `ZOHO_UNDERTAKING_TEMPLATE_ID` | `"1890000001886084"` | *(from .env or default)* | ✅ Active for D-5 undertaking |
| `ZOHO_CLIENT_ID` / `ZOHO_CLIENT_SECRET` / `ZOHO_REFRESH_TOKEN` | — | ✅ Set | ✅ Active for all Zoho Sign calls |

**Current Zoho Sign Integration Notes (`onboarding/utils/zoho_sign.py`)**:
* **Offer & Statutory**: Direct PDF upload + dynamic field positioning (`_upload_pdf_attach_fields_and_submit()`, `_extract_*_signature_field_rects()`, `_build_zoho_signature_field()` etc.). Uses pdfplumber for underline detection to place sig/date widgets accurately. Supports multi-signer (HR→Candidate for SA/NDA/BOND, per-page cand sigs for statutory).
* **Undertaking**: Still uses template + `createdocument` (`send_undertaking_signoff()`).
* Helper functions: `_has_zoho_oauth_config()`, `resolve_offer_template_id()`, `resolve_branch_location()` (with InterviewLocation lookup), `_format_num_v2()`, `_format_annexure_notes_summary()`, `_map_prefill_to_template_fields()` (legacy), `_build_template_actions()` (shared).
* Modes returned: `"zoho_pdf"`, `"pdf_maker"`, `"zoho_sign_pdf_direct"`, `"ready_fallback"`, `"skipped_manual_upload"`.
* Full backward compat: `[LEGACY]` functions (`build_offer_prefill`, `send_offer_letter_autofill`, `send_document_to_zoho_sign`, etc.) preserved with aliases.
* See `ESIGN_ZOHO_TEMPLATE_PLAN.md` (now fully synchronized) for Mermaid, preflight rules, KRA strategy, analytics integration.

---

## 7. Current Database State (as of 2025-01-10)

| Entity | Count (approx) | Notes |
|:---|:---|:---|
| `JobApplication` total | ~280 | Production mix of stages |
| `SalaryAnnexure` records | ~60 | All via serializer + `_reconcile_salary_annexure_fields()` |
| `OfferDocument` records | ~80 | Mix of legacy + V2 (`zoho_document_id`, `raw_response`, `offer_fields`, versions) |
| `DocumentEsignTask` | ~150 | Statutory + undertaking; `source_meta` tracks auto vs manual |
| Candidates in `offer_sent` | ~15 | Live V2 (`zoho_pdf` mode) |
| Candidates in `salary_annexure_review` | ~10 | Active HR review queue |
| Candidates in `approved_annexure` | ~8 | Ready for offer |
| Candidates in `offer_accepted` | ~45 | Post-webhook (`RequestCompleted`) |

**Notes**: All new flows enforce serializer invariants and use unified webhook. Legacy statuses soft-mapped. See `Onboarding_eSign_Analytics_Guide.md` for query patterns.

---

## 8. Backward Compatibility & Legacy Preservation

All legacy paths preserved (marked `[LEGACY]` in `zoho_sign.py`):

| Feature | Legacy | V2 | Status |
|---------|--------|----|--------|
| Salary Annexure | Manual upload | `pdf_maker` + serializer reconciliation | Both active; Zoho template **disabled** |
| Offer Letter | Template prefill + `send_offer_letter_autofill` | Direct PDF + positioned fields (`send_offer_letter_v2_zoho`) | Aliased; both preserved |
| Statutory Dispatch | `send_document_to_zoho_sign()` | `send_statutory_document_to_zoho()` + preflight | Manual upload path fully supported via `is_manual_esign_upload()` |
| Webhook | Old `request_id` | Prefers `zoho_document_id` from `document_ids[]` | Unified parser |
| Functions | `build_offer_prefill`, `generate_esign_documents` | `build_offer_letter_v2_prefill`, `_upload_pdf_attach_fields_and_submit` | Legacy functions untouched |

**Changelog**:
- 2025-01-10: Full doc sync with production code (`zoho_sign.py` V2 paths, rect extractors, modes, webhook lookup, serializer invariants). Sequence + flowchart diagrams updated. ESIGN_ZOHO_TEMPLATE_PLAN.md aligned. No code changes — docs now authoritative.
- Earlier: PDF-direct architecture adopted to eliminate template clipping; Salary locked to pdf_maker; HANDBOOK added; preflight + `OfferDocument` versioning.

---

*See `ESIGN_ZOHO_TEMPLATE_PLAN.md` for detailed field mappings (40+ for SA), Mermaid migration phases (now complete), KRA options, and analytics references.*
