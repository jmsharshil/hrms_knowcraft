# Onboarding Workflow V2: Auto-Generation, Candidate Portal & E-Signature Architecture

This document provides the complete technical and operational architecture for **Onboarding Workflow V2** in Knowcraft Analytics HRMS, synchronized with `onboarding/views.py`, `onboarding/serializers.py`, `onboarding/urls.py`, `onboarding/utils/pdf_maker.py`, `onboarding/utils/zoho_sign.py`, `onboarding/utils/esign_tasks.py`, and `hrms_knowcraft/settings.py`.

---

## 1. Executive Summary

**Workflow V2** automates CTC-to-Offer generation, customizable terms, candidate review, Offer Letter versioning, and statutory e-signing while **strictly isolating manual eSign document uploads**:

1. **CTC, Designation & Department Annexure Calculator**: Computes Grade A–E FBP caps (`Structure.xlsx`), Designation variable bonus % (`8%`/`15%`/`20%`), PF modes (`pf_1800`, `pf_25k`, `full_pf`, `no_pf`), and Department profiles (`US Accounts / US Taxation` vs `General`).
2. **Customizable Annexure Notes**: Numbered Annexure Notes, FBP Notes, Separation Note, and Extra Notes stored in `SalaryAnnexure.custom_annexure_notes` + `notes`, editable via API and query-overridable on live PDF previews.
3. **Dual Post-Annexure Paths (Workflow Flowchart)**:
   - **Option 1 (Candidate Portal Loop)**: Save Draft → Send Tokenized Portal Link (`/candidate-annexure/{token}/`) → Candidate **Approves** or **Rejects (mandatory reason)** → HR email notification → Revise & Resend or Keep Approved Annexure / Proceed to Offer Letter.
   - **Option 2 (Direct / Versioned Offer Letter)**: Create Offer Letter Draft directly (bypassing candidate annexure approval) or after approval → Edit **all** offer & compensation fields → Save numbered draft versions (`OfferDocument v1, v2...` + `OfferLetterHistory`) → Preview exact version PDF → Send / Recall-prior & Resend latest via Zoho Sign.
4. **Offer Letter Dispatch (`zoho_pdf` preferred + `pdf_maker` fallback)**: Renders the 6-page branded Offer Letter (General vs US Accounts 6m probation rules, Annexure A/B/C) and uploads directly to Zoho Sign with `pdfplumber`-detected signature/date widget coordinates (avoiding template white-box clipping).
5. **Isolated Manual vs Auto Statutory eSign Pipeline**:
   - Manual uploads (`bulk-upload`, `POST/PATCH /api/esign-docs/`, `send-to-zoho`, `send-all-to-zoho`, DOJ-0 cron `auto_send_statutory=False`) are marked `source_meta.manual_upload = True` / `auto_generated = False` and **never overwritten** by auto-eSign.
   - Explicit statutory dispatch (`POST /api/application/{id}/send-statutory-esign/` or `POST /api/esign-docs/send-statutory/`) enforces `OnboardingForm.has_required_esign_preflight_fields()`, generates statutory PDFs (`SA`, `NDA`, `BOND`, `ISMS_1`, `ISMS_2`), places per-page candidate right-side signatures + final-page fields, and skips manual uploads unless `force_regenerate=true`. `HANDBOOK` is excluded from auto-eSign.
6. **Onboarding Journey Milestone**: Day +90 milestone `it_ticket_closed` displays `"Day +90 — Onboarding Process Completed"`.

---

## 2. End-to-End Workflow Diagram

```mermaid
flowchart TD
    Start(["Candidate Selected / Docs Approved"]) --> Calc["Step 1: Calculate from CTC, Designation & Dept<br/>POST /api/application/calculate-annexure/"]
    Calc --> SaveAnnex["Step 2: Save / Edit Salary Annexure + Custom Notes<br/>POST /api/salary-annexures/ or generate-salary-annexure/"]
    SaveAnnex --> Action{"HR Action"}

    Action -- "Save Draft" --> DraftAnnex["Status: draft (salary_annexure_prep)"]
    DraftAnnex --> Action

    Action -- "Option 1: Send to Candidate" --> CandPortal["Generate Token & Email Link<br/>POST /api/salary-annexures/{id}/send-to-candidate/"]
    CandPortal --> CandView["Candidate Opens Portal<br/>GET /api/candidate-annexure/{token}/"]
    CandView --> CandDec{"Candidate Decision"}
    CandDec -- "Reject (reason mandatory)" --> CandRej["Status: rejected_annexure<br/>Email HR"]
    CandRej --> Revise["HR Edits & Saves New Revision<br/>POST /api/salary-annexures/{id}/revise/"]
    Revise --> CandPortal
    CandDec -- "Approve" --> CandApp["Status: approved_annexure<br/>Email HR"]
    CandApp --> KeepOrOffer{"Create Offer Letter?"}
    KeepOrOffer -- "No (keep approved)" --> EndKeep(["Approved Annexure Retained"])
    KeepOrOffer -- "Yes" --> OfferDraft

    Action -- "Option 2: Direct Offer Letter" --> OfferDraft["Generate Offer Draft & Edit ALL Fields<br/>GET/POST /api/application/{id}/offer-letter/draft/"]
    OfferDraft --> OfferVer{"Save Draft or Send?"}
    OfferVer -- "Keep Draft / Save v(N+1)" --> EditOffer["PATCH /api/offer-letters/{id}/ or save-version/"]
    EditOffer --> OfferDraft
    OfferVer -- "Send / Recall & Resend Latest" --> SendZoho["POST /api/offer-letters/{id}/send/<br/>zoho_pdf + pdfplumber widgets"]
    SendZoho --> OfferSent["Status: offer_sent (OfferDocument vN)"]

    OfferSent --> Webhook{"Zoho Webhook /zohosign/webhook/"}
    Webhook -- "RequestRejected" --> OfferRej["Status: offer_rejected"]
    Webhook -- "RequestCompleted" --> OfferAcc["Status: offer_accepted → DOJ-0 Joining"]

    OfferAcc --> EsignSplit{"eSign Upload Mode"}
    EsignSplit -- "Manual Upload (Default)" --> ManualEsign["bulk-upload / PATCH / send-all-to-zoho<br/>manual_upload=true (preserved)"]
    EsignSplit -- "Opt-In Auto Statutory" --> AutoStat["send-statutory-esign/ + Preflight Check<br/>Per-page Sigs (skips manual unless force_regenerate)"]
    ManualEsign & AutoStat --> Milestone["Day +90: Onboarding Process Completed"]
```

---

## 3. Sequence Diagram (Candidate Portal, Versioned Offer & eSign)

```mermaid
sequenceDiagram
    autonumber
    actor HR as HR Coordinator
    participant UI as HRMS Frontend
    participant API as Django Backend
    participant PDF as pdf_maker + pdfplumber
    participant Zoho as Zoho Sign
    actor Candidate as Candidate

    HR->>UI: Enter CTC, Designation, Department, Grade, PF Mode
    UI->>API: POST /api/application/calculate-annexure/
    API-->>UI: Grade A-E, Bonus %, US/General profile, itemized breakup

    HR->>UI: Customize Notes & Save Annexure Draft / Send to Candidate
    UI->>API: POST /api/salary-annexures/ (or revise / notes)
    API->>PDF: generate_salary_annexure_pdf() (3-page pdf_maker)

    alt Option 1: Candidate Annexure Review Portal
        UI->>API: POST /api/salary-annexures/{id}/send-to-candidate/
        API->>Candidate: Email Portal URL (/api/candidate-annexure/{token}/)
        Candidate->>API: POST /api/candidate-annexure/{token}/decision/ (approve | reject + reason)
        API->>HR: Email notification with decision & rejection reason
    else Option 2: Direct Offer Letter Draft & Versioning
        UI->>API: POST /api/application/{id}/offer-letter/draft/
        UI->>API: POST /api/offer-letters/{id}/save-version/ (edit all fields -> vN+1)
        UI->>API: POST /api/offer-letters/{id}/send/
        API->>Zoho: Recall prior active OfferDocument (if sent/viewed)
        API->>PDF: generate_offer_letter_pdf(for_esign=True)
        API->>PDF: _extract_offer_signature_field_rects()
        API->>Zoho: POST /requests -> PUT fields -> POST /submit
        Zoho->>Candidate: Email Offer Sign Link
    end

    Candidate->>Zoho: Digitally Sign Offer Letter
    Zoho->>API: POST /api/zohosign/webhook/ (RequestCompleted)
    API->>API: OfferDocument completed -> offer_accepted + IT Provisioning
```

---

## 4. Business Rules & Document Specifications

### 4.1 CTC -> Grade, Designation -> Bonus % & Department Profiles

1. **Grade Resolution (`resolve_grade_from_ctc`)**:
   - `A`: `< ₹6,00,100` (HRA 50% Basic, Child Edu 0, Internet 0, LTA 0%, Meal 0)
   - `B`: `< ₹12,50,100` (HRA 50% Basic, Child Edu ₹3,000, Internet ₹500, LTA 8% Basic, Meal 0)
   - `C`: `< ₹25,00,100` (HRA 50% Basic, Child Edu ₹3,000, Internet ₹1,000, LTA 8% Basic, Meal ₹8,000)
   - `D`: `< ₹40,00,100` (HRA 50% Basic, Child Edu ₹3,000, Internet ₹1,500, LTA 8% Basic, Meal ₹8,000)
   - `E`: `>= ₹40,00,100` (HRA 50% Basic, Child Edu ₹3,000, Internet ₹2,500, LTA 8% Basic, Meal ₹8,000)
   - Remaining FBP allocates Conveyance up to ₹10,000/mo, then Special / Self-Education Allowance.
2. **Designation Variable Bonus % (`resolve_designation_bonus_rate`)**:
   - `8%`: Default (Peon through Manager)
   - `15%`: `Senior Manager`
   - `20%`: `Associate Vice President` (`AVP`), `Senior Associate Vice President` (`SAVP`)
3. **PF Modes (`normalize_pf_mode`)**:
   - `pf_1800` (default): `min(1800, 12% of Basic)`
   - `pf_25k` (aliases `pf`, `structure`, `3000`): `min(3000, 12% of min(25000, Basic))`
   - `full_pf` (alias `full`): `12% of Basic`
   - `no_pf` (aliases `none`, `off`, `0`, `false` or `include_pf=false`): `₹0`
4. **Department Profile (`resolve_department_annexure_profile` / `_is_us_offer_variant`)**:

| Profile (`variant`) | Trigger Keywords (`department` / `team` / `designation`) | Probation Period | Probation Words | Notice (Probation / Confirmed) | Reporting Time |
|---|---|---|---|---|---|
| `us_accounts` | `taxation`, `tax`, `us accounts`, `us_accounts`, `us account` | `6 months` | `6 (six) months` | `1 Month` / `2 Months` | `10:30 AM` |
| `general` | All other departments | `3 months` | `3 (three) months` | `1 Month` / `2 Months` | `10:30 AM` |

- **Registered Office**: `14th Floor, 1410, West Wing, Venus Stratum, Jhansi Ki Rani, B/H GSRTC Bus Stop, Nehrunagar Ahmedabad – 380015`.

### 4.2 Customizable Annexure Notes

- Stored in `SalaryAnnexure.custom_annexure_notes` (JSON: `main_notes`, `fbp_notes`, `extra_notes`, `separation_note`) + `SalaryAnnexure.notes` (freeform remarks).
- Rendered dynamically across both **Salary Annexure** PDF (`generate_salary_annexure_pdf`) and **Offer Letter Annexure C** (`generate_offer_letter_pdf`).
- Managed via `GET /api/salary-annexures/default-notes/`, `GET/PATCH/POST /api/salary-annexures/{id}/notes/`, and preview query overrides.

### 4.3 Stage Transition Support (`onboarding/utils/stage_transition_rules.py`)

Supports both Option 1 and Option 2 transitions:
- `docs_approved` → `salary_annexure_prep`, `offer_pending`, `salary_annexure_review`, `approved_annexure`, `offer_sent`, `backed_out`
- `salary_annexure_prep` → `salary_annexure_review`, `approved_annexure`, `offer_pending`, `offer_sent`, `backed_out`
- `salary_annexure_review` → `salary_annexure_prep`, `approved_annexure`, `rejected_annexure`, `offer_pending`, `offer_sent`, `backed_out`
- `rejected_annexure` → `salary_annexure_prep`, `salary_annexure_review`, `approved_annexure`, `offer_pending`, `offer_sent`, `backed_out`
- `approved_annexure` → `offer_pending`, `offer_sent`, `salary_annexure_prep`, `salary_annexure_review`, `backed_out`
- `offer_pending` → `offer_sent`, `approved_annexure`, `salary_annexure_prep`, `salary_annexure_review`, `backed_out`
- `offer_sent` → `offer_accepted`, `offer_rejected`, `offer_pending`, `backed_out`

---

## 5. Complete API Reference & Parameters

*(Base URL prefix: `/api/`)*

### 5.1 CTC Calculator & Salary Annexure

| Endpoint | Method | Purpose & Parameters |
|---|---|---|
| `/api/application/calculate-annexure/` | `POST` | Stateless CTC calculator. Params: `offered_ctc` (or `ctc_annual`), `grade` (`"auto"` \| `A`–`E`), `designation`, `department`, `pf_mode`, `include_pf`, `include_pt`. |
| `/api/salary-annexures/` | `GET`, `POST` | List (`?candidate_id={id}`) or Create (`candidate_id`, `designation`, `effective_from`, `ctc_annual`, optional breakdown/notes/`components`, optional `save_as_draft` / `send_to_candidate` / `action`). Serializer reconciles math and never passes non-model `ctc_monthly` to ORM. |
| `/api/salary-annexures/{id}/` | `GET`, `PATCH`, `PUT` | Retrieve or update while `status` in `("draft", "rejected")`. |
| `/api/salary-annexures/default-notes/` | `GET` | Fetch default `main_notes`, `fbp_notes`, `separation_note` templates for `salary_annexure` and `offer`. |
| `/api/salary-annexures/{id}/notes/` | `GET`, `PATCH`, `POST` | Inspect or edit `custom_annexure_notes`, `main_notes`, `annexure_notes`, `fbp_notes`, `extra_notes`, `separation_note`, `notes`, or `reset: true`. |
| `/api/salary-annexures/{id}/send-to-candidate/` | `POST` | Option 1: generate token, render PDF, transition `salary_annexure_review`, email portal link. |
| `/api/salary-annexures/{id}/send/` | `POST` | Internal HR review dispatch (or delegates to `send-to-candidate/` when `{"target": "candidate"}`). |
| `/api/salary-annexures/{id}/approve/` | `POST` | HR approve (`approved_annexure`). Optional `{create_offer: false}` / `{auto_send_offer: false}` retains approved annexure without dispatching offer. |
| `/api/salary-annexures/{id}/reject/` | `POST` | HR reject (`rejected_annexure`); `{reason: "..."}` required. |
| `/api/salary-annexures/{id}/revise/` | `POST` | Revise from `rejected`, `draft`, or `sent`. Accepts all 22 component fields, `ctc_annual`/`offered_ctc`, `designation`, `department`, `grade`, `pf_mode`, `effective_from`, notes, `components`, plus `save_as_draft` / `send_to_candidate` / `action`. |
| `/api/salary-annexure-history/` | `GET` | Filter by `?annexure_id=` or `?job_application_id=`. |
| `/api/application/{id}/generate-salary-annexure/` | `POST` | Render/save Salary Annexure PDF (`mode: "pdf_maker"`). Params: `offered_ctc`, `joining_date`, `designation`, `department`, `grade`, `pf_mode`, `recalculate`, note params, `action` (`"draft"` \| `"send_to_candidate"`). |
| `/api/application/{id}/salary-annexure/preview/` | `GET` | Inline `application/pdf`. Query overrides: `main_notes`, `annexure_notes`, `fbp_notes`, `extra_notes`, `separation_note`, `notes`, `joining_bonus`. |

### 5.2 Candidate Annexure Portal (`AllowAny`, Token-Based)

| Endpoint | Method | Purpose & Parameters |
|---|---|---|
| `/api/candidate-annexure/{token}/` | `GET` | Candidate annexure summary, full breakup, `effective_notes`, status, `version`, `can_respond`, `pdf_url`. |
| `/api/candidate-annexure/{token}/pdf/` | `GET` | Inline Salary Annexure PDF stream. |
| `/api/candidate-annexure/{token}/decision/` | `POST` | `{decision: "approve" \| "reject", reason: "..."}` (`reason` required on `reject`). Emails HR immediately. |

### 5.3 Offer Letter Drafts, Versions, Preview & Zoho Dispatch

| Endpoint | Method | Purpose & Parameters |
|---|---|---|
| `/api/application/{id}/offer-letter/draft/` | `GET`, `POST` | `GET`: full populated `offer_fields` & versions. `POST`: direct create Offer Letter draft (Option 2) or `send_now: true` / `action: "send"`. |
| `/api/offer-letters/` & `/api/offer-letters/{id}/` | `GET`, `PATCH` | Filter `?candidate_id=`. `PATCH` updates draft or saves new version (`save_new_version: true` or non-draft status). |
| `/api/offer-letters/{id}/save-version/` | `POST` | Saves new `OfferDocument` version (`vN+1`) & logs `OfferLetterHistory`. |
| `/api/offer-letters/{id}/preview/` | `GET` | Inline PDF for exact `OfferDocument` version + optional query note/bonus overrides. |
| `/api/offer-letters/{id}/send/` | `POST` | Recalls prior active Zoho offer & dispatches this version (`joining_date`, `branch_address`, `zoho_only`, optional inline field edits). |
| `/api/application/{id}/generate-offer-letter/` | `POST` | Generate draft (`save_as_draft`/`action="draft"`) or dispatch Offer (`joining_date`, `branch_address`, `offer_document_id`, editable fields). Mode: `"zoho_pdf"` or `"pdf_maker"`. |
| `/api/application/{id}/offer-letter/preview/` | `GET` | Query params: `branch_address`, `joining_date`, `offer_id`, plus note/bonus overrides. |

### 5.4 eSign Document Upload vs Opt-In Statutory Dispatch

| Endpoint | Method | Purpose & Parameters |
|---|---|---|
| `/api/esign-docs/` & `/api/esign-docs/{id}/` | `CRUD` | Manual task upload (`job_application`, `doc_type`, `source_file`). Sets `status="ready"` & `source_meta={"manual_upload": true, "auto_generated": false}`. Filter `?job_application_id=&status=`. |
| `/api/esign-docs/bulk-upload/` | `POST` | Multipart `job_application` + `doc_type__<CODE>`. Saves manual files (`manual_upload=true`) and sends immediately via `send_document_to_zoho_sign()`. |
| `/api/esign-docs/{id}/send-to-zoho/` | `POST` | Sends manually uploaded file via `send_document_to_zoho_sign()`. For pending statutory rows without file, requires `auto_generate: true` (returns `400` otherwise). |
| `/api/esign-docs/send-all-to-zoho/` | `POST` | `{job_application, include_auto_statutory}`. Sends uploaded `status="ready"` docs by default (`manual_upload` preserved); only sweeps `pending` statutory tasks when `include_auto_statutory: true`. |
| `/api/esign-docs/send-statutory/` & `/api/application/{id}/send-statutory-esign/` | `POST` | Explicit batch statutory auto-eSign (`SA`, `NDA`, `ISMS_1`, `ISMS_2`, `BOND`). Params: `job_application`, `doc_types`, `include_bond`, `is_quicksend`, `zoho_only`, `role_overrides`, `branch_address`, `extra_data`, `joining_date`, `force_resend`, `force_regenerate`. Preserves manual uploads unless `force_regenerate: true`. |
| `/api/application/{id}/statutory-esign/{doc_type}/preview/` | `GET` | Inline statutory PDF preview (`branch_address`, `joining_date`, `use_ocr`). |

### 5.5 Journey & Webhook

| Endpoint | Method | Purpose & Parameters |
|---|---|---|
| `/api/application/{id}/journey/` | `GET` | Onboarding timeline & milestones (`Day +90 — Onboarding Process Completed` for `it_ticket_closed`). |
| `/api/zohosign/webhook/` | `POST` | Handles Zoho `RequestViewed`, `RequestSigningSuccess`, `RequestCompleted`, `RequestRejected`, `RequestExpired`. |

---

## 6. Environment Variables & Legacy Compatibility

| Variable | Default in `settings.py` | Status |
|---|---|---|
| `ZOHO_SALARY_ANNEXURE_TEMPLATE_ID` | `""` | Intentionally disabled — `pdf_maker` always used |
| `ZOHO_OFFER_LETTER_TEMPLATE_ID` | `"1890000002163380"` | Active (General Offer Letter reference) |
| `ZOHO_OFFER_LETTER_US_TEMPLATE_ID` | `"1890000002164142"` | Active (US Accounts / US Taxation reference) |
| `ZOHO_UNDERTAKING_TEMPLATE_ID` | `"1890000001886084"` | Active for D-5 undertaking |
| `FRONTEND_URL` | `https://knowcraft.recruitsmart.co` (fallback) | Used by `build_candidate_annexure_portal_url()` for portal email links |

**Backward Compatibility Guarantee**:
- Manual file upload path (`send_document_to_zoho_sign()`, `DocumentEsignTaskViewSet` create/PATCH/bulk-upload/send-to-zoho/send-all-to-zoho) and scheduled DOJ-0 automation (`generate_esign_documents(app, auto_send_statutory=False)` & `send_documents_for_esign(app, auto_send_statutory=False)`) remain isolated from statutory auto-generation via `is_manual_esign_upload()` & `mark_manual_esign_upload_meta()`.
- Legacy dispatch helpers (`SendForOfferLetterEmailAPI`, `SendForSalaryAnnexureEmailAPI`, `send_offer_letter_autofill`, `build_offer_prefill`) remain intact.
