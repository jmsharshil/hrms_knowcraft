# E-Sign Zoho Direct PDF + Auto Field Placement Plan (V2 Statutory & Offer Documents)

> **Goal**: Fully automate e-sign for Statutory/Joining (`DocumentEsignTask`) and Offer (`OfferDocument`) using **high-fidelity PDF generation + direct Zoho Sign upload with auto-positioned signature/date fields** (pdfplumber-based). This replaces both manual HR uploads and pure Zoho templates (to avoid clipping/white-box issues). Matches live Offer and Statutory paths in `zoho_sign.py`.

> **Production Alignment Note** (last synced: **NOW**):
> - Offer: `send_offer_letter_v2_zoho()` → `generate_offer_letter_pdf(for_esign=True)` + `_create_zoho_offer_pdf_request()` (PDF upload + positioned fields). Uses `resolve_offer_template_id()` only for US variant detection. Mode=`zoho_pdf`.
> - Statutory (SA/NDA/BOND/ISMS): `send_statutory_document_to_zoho()` with preflight, `generate_statutory_document_pdf()`, `_extract_statutory_signature_field_rects()` (per-page + final), `_upload_pdf_attach_fields_and_submit()`. Mode=`zoho_sign_pdf_direct`.
> - Salary Annexure: Locked to `pdf_maker` (Zoho block disabled).
> - Undertaking: Uses Zoho template.
> - Webhook, `OfferDocument` versioning, `DocumentEsignTask.source_meta`, analytics, state machine all live and synchronized with `WORKFLOW_V2.md` and `Onboarding_eSign_Analytics_Guide.md`.

> **Production Alignment Note** (last synced: 2024-12-18):
> - Offer Letter: Fully live on Zoho template `1890000002163380` (US: `1890000002164142`), mode=`zoho_template` preferred, PDF fallback. Uses `OfferDocument.zoho_document_id` + `raw_response`.
> - Salary Annexure: **Permanently pdf_maker only** (`ZOHO_SALARY_ANNEXURE_TEMPLATE_ID` disabled per HR request). Uses `SalaryAnnexureSerializer._reconcile_salary_annexure_fields()` invariants.
> - Statutory eSign (`SA`, `NDA`, `BOND`, etc.): Still mostly legacy manual upload path. This plan documents the V2 migration.
> - State machine & webhook: See `WORKFLOW_V2.md` — `automation_engine`, `/zohosign/webhook/` matches on `zoho_document_id` (preferred) or `request_id` inside `raw_response`.
> - Serializer: `SalaryAnnexureSerializer` + `_reconcile...()` enforces `Basic+FBP=Gross`, `C+D=CTC`, CTC-only path, FBP allocation, PF normalization, grade resolution. Full logic documented in `onboarding/serializers.py`.

---

## 1. Current State vs Target State

### Current Flow (Legacy / Manual Upload)

```
DOJ-0 event
  └─► generate_esign_documents(app)
        └─► creates DocumentEsignTask rows  [status = 'pending']
              ▲
              │  HR manually uploads PDF to source_file
              │
              └─► send_document_to_zoho_sign(doc_task)
                    └─► POST /api/v1/requests   (file upload)
                          └─► Zoho sends email to candidate
                                └─► Candidate signs
                                      └─► Webhook → status='completed' → download signed PDF
```

**Pain points:**
- HR must manually upload each document PDF before it can be sent
- Prone to errors (wrong file, delays, forgotten uploads)
- Not scalable as headcount grows

### Current Production Flow (Direct PDF + Auto Field Placement — Live)

**For Offer Letter (`OfferDocument`)**:
```
approved_annexure → generate-offer-letter/
  └─► send_offer_letter_v2_zoho() [or pdf_maker fallback]
        └─► generate_offer_letter_pdf() (high-fidelity matching Offer Letter - Archit Jindal.pdf)
        └─► _create_zoho_offer_pdf_request() → POST /requests (PDF upload)
              └─► PUT /requests/{id} (auto-positioned HR/Candidate Signature + Date fields via pdfplumber detection)
              └─► /submit (is_quicksend=True)
                    └─► OfferDocument(status='sent', zoho_document_id, raw_response)
        └─► automation_engine(..., "offer_sent")
```

**For Statutory/Joining (`DocumentEsignTask`)**:
```
DOJ-0 / D-5 event
  └─► send_statutory_documents_to_zoho() or send_statutory_document_to_zoho()
        ├─ preflight check (OnboardingForm.has_required_esign_preflight_fields() for Gender, PAN, Father_Name, Address, Age, Notice periods)
        ├─ [preflight OK] → generate_statutory_document_pdf() (from Statutory Documents/ folder)
        ├─ _extract_statutory_signature_field_rects() (pdfplumber underline detection + per-page right-side candidate sig)
        └─ _upload_pdf_attach_fields_and_submit() → POST /requests → PUT fields (HR/Cand/Official signatures + dates) → /submit
              └─► DocumentEsignTask(status='sent', zoho_document_id, zoho_request_id, raw_response, source_meta={"auto_generated": true, "direct_zoho": true})
```

**Webhook (`/zohosign/webhook/`)**:
- Parses both JSON and form-urlencoded payloads
- Prefers `document_id` (from `document_ids[0].document_id`) → matches `OfferDocument.zoho_document_id` or `DocumentEsignTask.zoho_document_id`
- Falls back to `request_id` for legacy `DocumentEsignTask.zoho_request_id`
- Handles `RequestCompleted`, `RequestRejected`, `RequestViewed`, `RequestSigningSuccess`, `RequestExpired`
- For Offer: updates `offer_accepted_date`, calls `automation_engine(..., "offer_accepted" or "offer_rejected")`
- For Statutory: calls `download_completed_sign_document()`, sets `is_undertaking_signoff_completed` for UNDERTAKING
- Supports soft-delete and active flags in analytics

**Salary Annexure**: Always `pdf_maker` (Zoho disabled in `send_salary_annexure_v2_zoho()`). Uses `SalaryAnnexureSerializer._reconcile_salary_annexure_fields()` for invariants.

Zoho emails candidate automatically. No more manual HR PDF uploads for supported flows (fallback preserved for manual `source_file`).
```

**Key Production Decisions**:
- **No pure Zoho templates** for statutory (avoids field clipping/white-box issues). Uses rendered PDF + dynamic field positioning via `_extract_*_signature_field_rects()`.
- **Preflight checks** block auto-dispatch if KYC/OnboardingForm incomplete → creates HR task, status=`pending`.
- **Idempotency**: `force_regenerate`, `force_resend`, `is_manual_esign_upload()` guards.
- **HANDBOOK exclusion** in analytics and per-page sig logic.

---

## 2. Current Architecture Diagram (Production)

```mermaid
flowchart TD
    A["DOJ-0 / D-5 Event"] --> B["send_statutory_documents_to_zoho(candidate)"]
    B --> Preflight{"OnboardingForm\npreflight check\n(Gender, PAN, Address,\nFather_Name, Age, Notices)?"}

    Preflight -- Missing --> PF["status=pending\nCreate HR Task\nreturn ready_fallback"]
    Preflight -- OK --> Gen["generate_statutory_document_pdf()\n(from Statutory Documents/ folder)"]

    Gen --> Rects["_extract_statutory_signature_field_rects()\npdfplumber underline detection\n+ per-page right-side cand sig"]
    Rects --> Zoho["send_statutory_document_to_zoho()\n_upload_pdf_attach_fields_and_submit()"]

    Zoho --> Upload["POST /requests (PDF upload)"]
    Upload --> Put["PUT /requests/{id} (positioned sig/date fields)"]
    Put --> Submit["POST /submit (is_quicksend=True)"]
    Submit --> Task["DocumentEsignTask\nstatus='sent'\nzoho_document_id + raw_response saved\nsource_meta=auto_generated"]

    Zoho --> OfferPath["Offer Letter path (parallel)\nsend_offer_letter_v2_zoho()\n→ _create_zoho_offer_pdf_request()"]
    OfferPath --> OfferTask["OfferDocument\nstatus='sent'\nzoho_document_id"]

    Task --> Z["Zoho Sign emails candidate"]
    PF --> Z

    Z --> C["Candidate opens Zoho Sign link"]
    C --> Sign["Candidate Signs (per-page + final page)"]
    Sign --> WH["Webhook POST /zohosign/webhook/"]

    WH --> Parse["Parse JSON or form-urlencoded\nPrefer document_id → zoho_document_id match\nFallback request_id"]
    Parse --> Event{"Event Type"}

    Event -- RequestCompleted --> Complete["status='completed'\ndownload_completed_sign_document()\n(For Offer: automation_engine → offer_accepted)"]
    Event -- RequestRejected --> Reject["status='declined'\nautomation_engine → offer_rejected (if Offer)"]
    Event -- Other --> OtherE["viewed/signed/expired"]

    Complete --> Done["All docs complete? Notify HR / Analytics"]

    style Preflight fill:#f59e0b
    style Task fill:#22c55e,color:#fff
    style OfferTask fill:#22c55e,color:#fff
    style Complete fill:#22c55e,color:#fff
```

**Notes**: 
- Salary Annexure locked to `pdf_maker` (see `send_salary_annexure_v2_zoho()`).
- Legacy `send_document_to_zoho_sign()` + manual upload path fully preserved (`is_manual_esign_upload()` guard).
- `automation_engine`, state machine transitions, and live analytics (`calc_esign_analytics()`) synchronized.
```

---

## 3. Document Classification (Updated for Production)

---

## 3. Document Classification

### 3a. Statutory Documents

| # | File | Doc Type | Template Type | Prefill Needed | Zoho Fields | Signers |
|---|------|----------|--------------|----------------|-------------|---------|
| 1 | Service Agreement (SA) | `SA` | **Prefillable** | ✅ High (40+ fields — name, date, full salary structure, address) | Name, Joining_Date, Designation, Dept, Location, Notice periods, all salary components | Employee + Company signatory |
| 2 | NDA | `NDA` | **Prefillable** | ✅ Medium (4 fields) | Name, Joining_Date, Permanent_Address_As_per_Aadhar, PAN_Number | Employee + Nikita Kulabker |
| 3 | IT Acceptable Usage Policy | `ISMS_1` | **Static / Acknowledge** | ❌ None | Signature field only | Employee only |
| 4 | ISMS Summary Policy | `ISMS_2` | **Static / Acknowledge** | ❌ None | Signature field only | Employee only |
| 5 | Handbook 2026 | — *(new doc_type: `HANDBOOK`)* | **Static / Acknowledge** | ❌ None | Signature field only | Employee only |
| 6 | Bond | `BOND` | **Prefillable (conditional)** | ✅ Medium (9 fields) | Name, Salutation, Father_Name, Years, Work_Location, Designation, Joining_Date, Address | Employee + Nikita Kulabker |

### 3b. Joining Documents

| # | File | Doc Type | Template Type | Prefill Needed | Zoho Fields | Notes |
|---|------|----------|--------------|----------------|-------------|-------|
| 1 | Form-2 (EPF Nomination) | `FORM_2` | **Blank Fillable** | ✅ Minimal (name, date) | Signature + candidate fills form | Govt. form — candidate completes |
| 2 | Insurance Nomination | `NOMINATION_INS` | **Prefillable** | ✅ Minimal (name, crafter code) | Crafter_Name, Crafter_Code | HR knows Crafter Code from HRMS |
| 3 | PF Form 11 | `FORM_11` | **Blank Fillable** | ✅ Minimal (name) | Signature + candidate fills form | Govt. declaration form |
| 4 | Gratuity Form F | `FORM_F` | **Blank Fillable** | ✅ Minimal (name) | Signature + candidate fills form | Govt. nomination form |
| 5 | New Joinee Checklist | — | ⚠️ **Skip / Out of Scope** | — | — | `.xls` format — not suitable for Zoho Sign; HR sends via email |
| 6 | KRA | `KRA` | **HR-generated PDF** | Variable | Per-designation template | See KRA strategy below |

> [!NOTE]
> The **New Joinee Checklist** (`.xls`) cannot be a Zoho Sign template. It should remain as an HR-sent email attachment or be converted to PDF and handled manually.

---

## 4. Prefill Field Mapping

### 4a. Service Agreement (SA) — Most Complex

```python
{
    # Personal
    "Name":                       app.candidate_name,
    "Salutation":                 derive_salutation(app),   # "Mr." / "Ms."
    "Joining_Date":               joining_date.strftime("%B %d, %Y"),
    "Years":                      compute_age(bgv.dob),     # from BGV OCR

    # Job
    "Designation":                app.job.mrf.designation.name,
    "Department":                 app.job.mrf.department.name,
    "Work_Location":              app.job.mrf.location,

    # Notice
    "Notice_Period_On_Probation":        "1 month",
    "Notice_Period_After_Confirmation":  "2 months",

    # Salary (all from SalaryAnnexure V2)
    "Basic_Salary_Monthly":       fmt(annexure.basic_da),
    "Basic_Annually":             fmt(annexure.basic_da * 12),
    "Flexible_Compensation_Monthly":    fmt(annexure.flexible_compensation),
    "Flexible_Compensation_Annually":   fmt(annexure.flexible_compensation * 12),
    "GROSS_A_Monthly":            fmt(annexure.gross_a),
    "GROSS_A_Annually":           fmt(annexure.gross_a * 12),
    "PF_Employer_Monthly":        fmt(annexure.pf_employer),
    "PF_Employer_Annually":       fmt(annexure.pf_employer * 12),
    "ESIC_Employer_Monthly":      fmt(annexure.esic_employer),
    "ESIC_Employer_Annually":     fmt(annexure.esic_employer * 12),
    "PFESIC_B_Monthly":           fmt(annexure.pfesic_b),
    "PFESIC_B_Annually":          fmt(annexure.pfesic_b * 12),
    "CAB_Monthly":                fmt(annexure.cab),
    "CAB_Annually":               fmt(annexure.cab * 12),
    "Insurance_Monthly":          fmt(annexure.insurance),
    "Insurance_Annually":         fmt(annexure.insurance * 12),
    "Variable_Component_Monthly": fmt(annexure.variable_component),
    "Variable_Component_Annually":fmt(annexure.variable_component * 12),
    "Gratuity_Monthly":           fmt(annexure.gratuity),
    "Gratuity_Annually":          fmt(annexure.gratuity * 12),
    "TOTAL_D_Monthly":            fmt(annexure.total_d),
    "TOTAL_D_Annually":           fmt(annexure.total_d * 12),
    "CTC_Monthly":                fmt(annexure.ctc_monthly),
    "CTC_Annually":               fmt(annexure.ctc_annual),

    # FBP
    "HRA_Monthly":                fmt(annexure.hra),
    "HRA_Annually":               fmt(annexure.hra * 12),
    "CEA_Monthly":                fmt(annexure.cea),
    "CEA_Annually":               fmt(annexure.cea * 12),
    "Internet_Monthly":           fmt(annexure.internet),
    "Internet_Annually":          fmt(annexure.internet * 12),
    "LTA_Monthly":                fmt(annexure.lta),
    "LTA_Annually":               fmt(annexure.lta * 12),
    "Meals_Monthly":              fmt(annexure.meals),
    "Meals_Annually":             fmt(annexure.meals * 12),
    "Conveyance_Monthly":         fmt(annexure.conveyance),
    "Conveyance_Annually":        fmt(annexure.conveyance * 12),
    "SelfEducation_Monthly":      fmt(annexure.self_education),
    "SelfEducation_Annually":     fmt(annexure.self_education * 12),
    "Total_FBP_Monthly":          fmt(annexure.total_fbp),
    "Total_FBP_Annually":         fmt(annexure.total_fbp * 12),
}
```

### 4b. NDA

```python
{
    "Name":                           app.candidate_name,
    "Joining_Date":                   joining_date.strftime("%B %d, %Y"),
    "Permanent_Address_As_per_Aadhar": onboarding_form.current_address,
    "PAN_Number":                     bgv.pan_number,   # from BGV OCR
}
```

### 4c. Bond (conditional: `bond_required=True`)

```python
{
    "Name":                           app.candidate_name,
    "Salutation":                     derive_salutation(app),
    "Father_Name":                    bgv.father_name,     # from BGV OCR of PAN card
    "of_for_Bond":                    "of" / "for",        # grammatical context — confirm with HR
    "Permanent_Address_As_per_Aadhar": onboarding_form.current_address,
    "Years":                          str(bond_years),    # from InterviewFeedback.bond
    "Work_Location":                  app.job.mrf.location,
    "Designation":                    app.job.mrf.designation.name,
    "Joining_Date":                   joining_date.strftime("%B %d, %Y"),
}
```

### 4d. Static Policy Docs (IT Policy, ISMS, Handbook)

```python
{}  # No field data — only signature field placed in Zoho template
```

### 4e. Joining Forms (Form-2, Form-11, Form F)

```python
{
    "Name":        app.candidate_name,
    "Date":        joining_date.strftime("%d/%m/%Y"),
}
# Remaining fields filled by candidate in Zoho Sign
```

### 4f. Insurance / Nomination

```python
{
    "Crafter_Name": app.candidate_name,
    "Crafter_Code": onboarding_form.crafter_id,
}
```

---

## 5. KRA Strategy

KRA documents are **designation-specific** and do not have a single generic template.

**Recommended approach:**

| Option | Description | Tradeoff |
|--------|-------------|----------|
| **A (Recommended)** | HR creates one Zoho template per designation, stores template_id in DB as `DesignationKRATemplate` model | Most automation, requires HR setup per designation |
| **B (Simple fallback)** | HR still uploads KRA PDF manually → `send_document_to_zoho_sign()` legacy path | No change needed, fully manual |
| **C (Hybrid)** | `ZOHO_KRA_TEMPLATE_MAP` dict in settings keyed by designation slug | Config-only, no DB needed |

> [!TIP]
> Start with **Option B** (manual fallback) for KRA — it already works. Plan for Option A once all other templates are live. KRA complexity is out of scope for this migration.

---

## 6. Live Code Components (Synchronized to Production)

### 6a. `onboarding/utils/zoho_sign.py` (Core)

**Key Production Functions** (all live):

- `send_offer_letter_v2_zoho(candidate, ...)`: Main entry for Offer. Handles `OfferDocument` versioning, extra_data overrides, `resolve_offer_template_id()`, calls `_create_zoho_offer_pdf_request()` (PDF + fields) or pdf_maker fallback. Returns mode, request_id, document_id, offer_document_id.
- `send_statutory_document_to_zoho(candidate, doc_type, document_task=None, ...)`: Main for Statutory. Includes **preflight** (`has_required_esign_preflight_fields()`), `generate_statutory_document_pdf(for_esign=True)`, field rect extraction, `_upload_pdf_attach_fields_and_submit()`. Supports `force_regenerate`, `zoho_only`, `role_overrides`. Sets `source_meta`.
- `send_statutory_documents_to_zoho(...)`: Batch dispatcher, skips existing/sent unless forced, respects bond applicability.
- `_extract_offer_signature_field_rects(pdf_bytes)`: Uses pdfplumber to find underlines on acceptance page for HR/Cand sig + date.
- `_extract_statutory_signature_field_rects(pdf_bytes, doc_type, ...)`: Complex detection for final page (HR/Cand/Official) + **per-page right-side candidate signatures** (required for legal validity). Falls back to `_statutory_default_rects()`.
- `_upload_pdf_attach_fields_and_submit(...)`: Shared 3-step (POST requests, PUT fields with action-specific widgets, POST submit). Handles cleanup on error.
- `_resolve_statutory_signatories(...)`: Builds actions (HR→Cand for most, single for ISMS, +Official for BOND).
- `send_undertaking_signoff(app)`: **Template-based** (only remaining template use). Fetches action_id, uses `createdocument`.
- `download_completed_sign_document(document_task)`: Saves signed PDF from Zoho.
- Legacy: `send_document_to_zoho_sign()`, `build_offer_prefill()`, `send_offer_letter_autofill()` marked `[LEGACY]` with aliases.
- Helpers: `_has_zoho_oauth_config()`, `resolve_branch_location()` (DB lookup + aliases), `_format_num_v2()`, `_format_annexure_notes_summary()`, `mark_manual_esign_upload_meta()`, `is_manual_esign_upload()`.

**ZohoSignDispatchError**, `_ZOHO_SIGNATURE_FIELD_TYPE_ID`, `_build_zoho_signature_field()`, `_build_zoho_date_field()` etc. all live.

### 6b. `onboarding/models.py` & Serializers

- `OfferDocument`: version, is_latest, offer_fields (JSON for overrides), raw_response, zoho_document_id.
- `DocumentEsignTask`: source_file, source_meta (auto_generated, direct_zoho, manual_upload), zoho_*_id, status.
- `OnboardingForm.has_required_esign_preflight_fields()`: Guards statutory dispatch.
- `SalaryAnnexureSerializer` + `_reconcile_salary_annexure_fields()`: Full invariants (see WORKFLOW_V2.md).

### 6c. Integration Points

- `onboarding/views.py`: `GenerateOfferLetterV2API`, `GenerateSalaryAnnexureV2API` call the above.
- `onboarding/tasks/onboarding_tasks.py`: DOJ-0 / D-5 tasks call `send_statutory_documents_to_zoho()` + offer flow.
- `zoho_sign_webhook()`: Updated for both models, document_id preference, UNDERTAKING flag.
- Analytics: `Onboarding_eSign_Analytics_Guide.md` updated with new modes, preflight, source_meta flags.

---

## 7. Current Settings & Config (Production-Accurate)

From `.env` / `settings.py`:

```python
ZOHO_OFFER_LETTER_TEMPLATE_ID = "1890000002163380"
ZOHO_OFFER_LETTER_US_TEMPLATE_ID = "1890000002164142"
ZOHO_SALARY_ANNEXURE_TEMPLATE_ID = ""  # intentionally empty → forces pdf_maker in send_salary_annexure_v2_zoho()
ZOHO_UNDERTAKING_TEMPLATE_ID = "1890000001886084"  # only remaining template use
# No additional ZOHO_*_TEMPLATE_ID for SA/NDA/BOND/ISMS — they use direct PDF + positioned fields
```

**No `DOC_TYPE_TEMPLATE_MAP` needed** (superseded by PDF direct path). 

`ZOHO_HR_SIGNATORY_NAME/EMAIL`, `ZOHO_BOND_OFFICIAL_SIGNATORY_*` used in `_resolve_statutory_signatories()` and `_resolve_offer_signatory_and_settings()`.

All other creds (CLIENT_ID, REFRESH_TOKEN etc.) active for OAuth.

---

## 8. Preflight, Idempotency & Analytics

- **Preflight**: `OnboardingForm.has_required_esign_preflight_fields()` (Gender, Permanent Address as per Aadhar, PAN, Father Name, Age, Notice Probation/Confirmation). Blocks PDF gen + Zoho dispatch for statutory; creates HR task, sets `pending`.
- **Manual Upload Guard**: `is_manual_esign_upload(document_task)` checks `source_meta["manual_upload"]` or absence of `auto_generated`. Preserves HR-uploaded PDFs.
- **Analytics**: Updated in `Onboarding_eSign_Analytics_Guide.md` to track `mode`, `source_meta`, preflight rate, completion by doc_type, per-page sig compliance.
- **Idempotency**: `force_regenerate=True` bypasses manual guard; `force_resend` for already-sent tasks.

---

## 8. Webhook — No Changes Required

The existing `handle_esign_webhook()` already:
- Routes by `zoho_request_id`
- Handles `DocumentEsignTask` completion
- Calls `download_completed_sign_document()`
- Updates `status = 'completed'`

✅ No webhook changes needed.

---

## 9. New `doc_type` Addition

The current `DocumentEsignTask.doc_type` choices do not include `HANDBOOK`. Add:

```python
# In DocumentEsignTask.DOC_TYPE_CHOICES:
("HANDBOOK", "Employee Handbook"),
```

Also add Django migration for this.

---

## 10. Current Zoho Sign Setup (No New Templates Needed for Most Docs)

**Only Undertaking uses a Zoho template.** All other statutory + offer use **rendered PDF + positioned fields** (no template creation required in Zoho Sign UI for SA/NDA/BOND/ISMS/Offer).

**Checklist (already done for live flow)**:
- Offer Letter PDF template in `pdf_maker.py` matches `Offer Letter - Archit Jindal.pdf` exactly (including acceptance page underlines for auto field placement).
- Statutory PDFs in `Statutory Documents/` folder match production versions.
- Undertaking template (`ZOHO_UNDERTAKING_TEMPLATE_ID`) exists with fields `Crafter`, `Crafter Code`, `Date` + signature.
- HR signatory defaults configured in code (`_DEFAULT_HR_SIGNATORY_*`).
- Webhook URL registered in Zoho Sign (for both request and document events).

**For new statutory variants**: Simply update PDF in `generate_statutory_document_pdf()` and adjust rect extraction if layout changes. No Zoho template maintenance.

> [!TIP]
> Field positioning is **dynamic** via pdfplumber (underline detection + clamping). This is more robust than static template fields.

---

## 11. Data Sources Quick Reference

| Field | Source Model | Attribute / Method |
|-------|-------------|-------------------|
| `candidate_name` | `JobApplication` | `.candidate_name` |
| `candidate_email` | `JobApplication` | `.candidate_email` |
| `joining_date` | `JobApplication` | `.joining_date` |
| `designation` | `JobApplication` | `.job.mrf.designation.name` |
| `department` | `JobApplication` | `.job.mrf.department.name` |
| `work_location` | `JobApplication` | `.job.mrf.location` |
| `crafter_id` | `OnboardingForm` | `.crafter_id` |
| `current_address` | `OnboardingForm` | `.current_address` |
| `pan_number` | BGV OCR | `extract_candidate_kyc_details()` |
| `father_name` | BGV OCR | `extract_candidate_kyc_details()` |
| `dob` / `age` | BGV OCR | `extract_candidate_kyc_details()` |
| `bond_required` | `JobApplication` | `getattr(app, "bond_required", False)` |
| `bond_years` | `InterviewFeedback` | `.bond` |
| `notice_period` | `InterviewFeedback` | `.notice_period` |
| All salary fields | `SalaryAnnexure` | V2 workflow output |

---

## 12. Sequence Diagram — Detailed Flow

```mermaid
sequenceDiagram
    participant T as Celery Task (DOJ-0)
    participant ET as esign_tasks.py
    participant ZS as zoho_sign.py
    participant Z as Zoho Sign API
    participant C as Candidate
    participant WH as Webhook Handler

    T->>ET: generate_esign_documents_v2(app)
    
    loop For each doc_type [SA, NDA, BOND*, ISMS_1, ISMS_2, HANDBOOK, FORM_2, FORM_11, FORM_F, NOMINATION_INS, KRA]
        ET->>ET: build_esign_field_data(app, doc_type)
        ET->>ET: lookup template_id from DOC_TYPE_TEMPLATE_MAP
        
        alt template_id configured
            ET->>ZS: send_document_via_zoho_template(doc_task, template_id, field_data)
            ZS->>Z: GET /templates/{template_id}
            Z-->>ZS: template + action_id
            ZS->>Z: POST /templates/{template_id}/createdocument
            Z-->>ZS: request_id, document_id
            ZS->>ET: doc_task.status = 'sent'
        else template_id empty (fallback)
            ET->>ET: doc_task.status = 'pending' (HR uploads manually)
        end
    end
    
    Z->>C: Email with sign link
    C->>Z: Opens Zoho Sign
    
    opt fillable doc (Form-2, Form-11, etc.)
        C->>Z: Fills in blank fields
    end
    
    C->>Z: Signs document
    Z->>WH: Webhook: action_complete / request_complete
    WH->>WH: handle_esign_webhook()
    WH->>Z: download_completed_sign_document()
    WH->>WH: doc_task.status = 'completed'\nsave signed PDF

    Note over T,WH: *BOND only sent if bond_required=True on JobApplication
```

---

## 13. Comparison: Old vs New

```mermaid
flowchart LR
    subgraph OLD["🔴 Old Flow (Manual Upload)"]
        O1["DOJ-0"] --> O2["generate_esign_documents\ncreates 'pending' rows"]
        O2 --> O3["HR manually\nuploads PDF"]
        O3 --> O4["HR clicks 'Send to Zoho'"]
        O4 --> O5["POST /api/v1/requests\nfile upload"]
        O5 --> O6["Candidate signs"]
    end

    subgraph NEW["🟢 New Flow (Template Auto-Generate)"]
        N1["DOJ-0"] --> N2["generate_esign_documents_v2\nbuilds field_data"]
        N2 --> N3["send_document_via_zoho_template"]
        N3 --> N4["POST /createdocument\nprefilled via template"]
        N4 --> N5["Candidate signs"]
    end

    OLD -.->|"HR bottleneck removed"| NEW
```

---

## 11. Migration Path & Current Status

The **PDF-direct V2 is fully live** in production (no further template migration needed for Offer/Statutory).

| Phase | Status | Notes |
|-------|--------|-------|
| **Phase 0 — PDF Templates** | ✅ Complete | `pdf_maker.py` PDFs match production layouts; rect extraction tuned. |
| **Phase 1 — Core Functions** | ✅ Complete | `send_*_v2_*()`, field rect extractors, preflight, `_upload...`, webhook updates all in `zoho_sign.py`. |
| **Phase 2 — Preflight & Guards** | ✅ Complete | `OnboardingForm` preflight, `is_manual_esign_upload()`, `source_meta`, idempotency. |
| **Phase 3 — OfferDocument Versioning** | ✅ Complete | Versioning, `offer_fields` overrides, `recall_zoho_offer()`. |
| **Phase 4 — Analytics & Docs** | ✅ Complete | `WORKFLOW_V2.md`, this file, `Onboarding_eSign_Analytics_Guide.md` synchronized to live code + `.env`. |
| **Phase 5 — KRA / Handbook** | ✅ Partial | HANDBOOK supported in classification; KRA remains manual (Option B). Undertaking template live. |
| **Ongoing** | Monitoring | Track preflight completion rate, sig placement accuracy, webhook reliability. |

**Backward Compatibility Guarantees** (all preserved):

| Component | Status | Notes |
|-----------|--------|-------|
| Legacy manual upload | ✅ Full | `is_manual_esign_upload()`, `mark_manual_esign_upload_meta()`, `send_document_to_zoho_sign()` untouched. |
| Old functions | ✅ Aliased | `[LEGACY]` markers on `generate_esign_documents()`, `build_offer_prefill()`, `send_offer_letter_autofill()`, etc. |
| Webhook | ✅ Unified | Handles both `OfferDocument` and `DocumentEsignTask`, old and new payloads. |
| Existing records | ✅ Unaffected | Pending/manual tasks continue to work; new ones use auto path. |
| Salary Annexure | ✅ Locked | pdf_maker only; serializer reconciliation unchanged. |

*Last updated: 2025-01-10 | Status: **Production Live & Docs Synchronized**. No further code changes required for core eSign V2. Monitor via analytics guide.*
