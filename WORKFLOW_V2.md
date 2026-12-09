# Onboarding Workflow V2: Auto-Generation & E-Signature Architecture

This document provides a comprehensive technical and operational overview of the **Onboarding Workflow V2** implemented for Knowcraft Analytics HRMS.

> [!IMPORTANT]
> **Implementation Status** (last updated: 2026-12-05):
> - `ZOHO_OFFER_LETTER_TEMPLATE_ID` (`1890000001347001`, template `"Offer Letter.doc"`) is **active** in `.env` and verified end-to-end via live Zoho Sign `createdocument` (`mode: "zoho_template"`). Note that this template uses sequential 2-signer actions (`HR` → `Candidate`) and maps prefill data by Zoho `field_label` + field-level `date_format`.
> - Salary Annexure Zoho Sign template dispatch is **currently disabled** in `send_salary_annexure_v2_zoho()`. Step 3 always uses the high-fidelity local **`pdf_maker`** and stores the generated PDF in `candidate.documents.salary_annexure`.
> - Create the salary details first with `POST /api/salary-annexures/` using `candidate_id` (the Job Application UUID). The V2 generate endpoint uses an existing annexure, or creates one only when `offered_ctc` is supplied.

---

## 1. Executive Summary

In Workflow V1 (Legacy), preparation and upload of the Salary Annexure and formal Offer Letter relied on manual document preparation and uploads by HR coordinators. 

**Workflow V2** transforms this into an **automated, template-driven pipeline**:
1. **Automated Salary Annexure Generation**: Builds a 3-page compensation statement matching [`ANNEXURE.pdf`](file:///c:/Users/Admin/OneDrive%20-%20JMS%20Advisory%20Services%20Private%20Limited/Desktop/hrms_knowcraft/ANNEXURE.pdf) with Fixed Pay, Flexible Benefit Plan (FBP Table I), and statutory contributions.
2. **Automated Offer Letter Generation**: Dispatches a 5-page formal offer matching [`Offer Letter - Archit Jindal.pdf`](file:///c:/Users/Admin/OneDrive%20-%20JMS%20Advisory%20Services%20Private%20Limited/Desktop/hrms_knowcraft/Offer%20Letter%20-%20Archit%20Jindal.pdf) with dynamic probation rules, joining formalities checklist, and Annexure B remuneration breakdown.
3. **Dual Execution Mode (Zoho Sign + High-Fidelity PDF Engine)**: Offer Letters use Zoho Sign with an internal PDF fallback; Salary Annexures are currently generated directly by the high-fidelity `pdf_maker` engine for instant browser preview and HR review.
4. **Strict Legacy Preservation**: Legacy upload endpoints (`SendForOfferLetterEmailAPI`, `SendForSalaryAnnexureEmailAPI`) and legacy prefill functions remain untouched for backward compatibility.

---

## 2. End-to-End Workflow Diagram

```mermaid
flowchart TD
    Start(["Candidate Selected"]) --> Step1["Step 1: Approval Note & HR Manager Signoff"]
    Step1 --> Step2["Step 2: Joining Documents Upload & HR Verification"]
    
    Step2 --> S3_Create["Step 3A: Create Salary Annexure Record<br/>POST /api/salary-annexures/"]
    
    subgraph S3["Stage 3: Salary Annexure Preparation & Review"]
        S3_Create --> S3_Gen["Step 3B: Generate / Re-render Annexure PDF<br/>POST /api/application/{id}/generate-salary-annexure/"]
        S3_Gen --> S3_Preview["Instant Browser PDF Preview<br/>GET /api/application/{id}/salary-annexure/preview/"]
        S3_Gen --> S3_Status["Status: salary_annexure_review"]
        S3_Status --> S3_Decision{"HR / Department Review"}
        
        S3_Decision -- "Rejection / Revision" --> S3_Reject["Status: rejected_annexure<br/>POST /api/salary-annexures/{id}/reject/"]
        S3_Reject --> S3_Revise["Revise & Recalculate<br/>POST /api/salary-annexures/{id}/revise/"]
        S3_Revise --> S3_Gen
        
        S3_Decision -- "Approval" --> S3_Approve["Status: approved_annexure<br/>POST /api/salary-annexures/{id}/approve/"]
    end
    
    S3_Approve --> S4_Gen["Step 4: Auto-Generate Offer Letter<br/>POST /api/application/{id}/generate-offer-letter/"]
    
    subgraph S4["Stage 4: Offer Letter Generation & Rules Engine"]
        S4_Gen --> S4_DeptCheck{"Department Check"}
        S4_DeptCheck -- "US Taxation Team" --> S4_Tax["Probation: 6 Months<br/>Probation Words: six (6) months"]
        S4_DeptCheck -- "All Other Departments" --> S4_Other["Probation: 3 Months<br/>Probation Words: three (3) months"]
        
        S4_Tax --> S4_Notice["Notice: 1 Month (Probation) / 2 Months (Confirmed)"]
        S4_Other --> S4_Notice
        
        S4_Notice --> S4_AnnexB["Itemize Remuneration Annexure B<br/>Gross, PF, ESIC, PT, Gratuity, Net Take-Home"]
        S4_AnnexB --> S4_Dispatch["Dispatch via Zoho Sign API<br/>(Fallback: 5-Page Local Engine)"]
        S4_Dispatch --> S4_Status["Status: offer_sent<br/>OfferDocument Created"]
    end
    
    subgraph S5["Stage 5: Candidate Acceptance & Webhook"]
        S4_Status --> S5_Sign{"Candidate Action"}
        S5_Sign -- "Decline / Reject" --> S5_Decline["Zoho Webhook: RequestRejected<br/>Status: offer_rejected"]
        S5_Sign -- "Digitally Sign" --> S5_Signed["Zoho Webhook: RequestCompleted<br/>Status: offer_accepted"]
    end
    
    subgraph S6["Stage 6: Onboarding Journey & IT Provisioning"]
        S5_Signed --> S6_IT["Auto-Create IT Ticket in ManageEngine<br/>Email/Laptop/Asset Provisioning"]
        S6_IT --> S6_D5["D-5 Verification & Undertaking Sign-off"]
        S6_D5 --> S6_Join["Status: joined"]
    end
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
    participant Zoho as Zoho Sign Service
    actor Candidate as Candidate

    %% Step 3: Salary Annexure
    Note over HR,Candidate: Step 3: Salary Annexure Auto-Generation
    HR->>UI: Enter compensation details
    UI->>API: POST /api/salary-annexures/ (candidate_id + salary fields)
    API->>API: Create/update SalaryAnnexure record
    API->>Engine: automation_engine(application, old_status, "salary_annexure_review")
    API->>Engine: Set annexure status to sent
    HR->>UI: Click "Generate / Re-render Annexure" (optional)
    UI->>API: POST /api/application/{id}/generate-salary-annexure/
    API->>API: Load existing SalaryAnnexure; if absent and offered_ctc is supplied, create it
    API->>API: Generate 3-page PDF via pdf_maker.py
    API->>API: Save PDF to candidate.documents.salary_annexure
    API->>API: Set annexure status sent and log history
    API->>Engine: automation_engine(candidate, old_status, "salary_annexure_review")
    Engine-->>API: Transition OK
    API-->>UI: 200 OK (Status: salary_annexure_review)
    HR->>UI: Review Annexure PDF (GET /api/application/{id}/salary-annexure/preview/)
    HR->>UI: Click "Approve Annexure"
    UI->>API: POST /api/salary-annexures/{id}/approve/
    API->>Engine: automation_engine(candidate, "salary_annexure_review", "approved_annexure")
    API-->>UI: 200 OK (Status: approved_annexure)

    %% Step 4: Offer Letter
    Note over HR,Candidate: Step 4: Offer Letter Generation & Dispatch
    HR->>UI: Reconfirm Joining Date & Click "Send Offer Letter"
    UI->>API: POST /api/application/{id}/generate-offer-letter/
    API->>API: Evaluate Department: "US Taxation" -> 6m, other -> 3m probation
    API->>API: Construct 5-Page Prefill (Appointment, Terms, Checklist, Remuneration B)
    API->>Zoho: createdocument (Template ZOHO_OFFER_LETTER_TEMPLATE_ID, quicksend=True)
    Zoho->>Candidate: Email Notification with Zoho Sign Link
    API->>API: Create OfferDocument record (status="sent")
    API->>Engine: automation_engine(candidate, "approved_annexure", "offer_sent")
    API-->>UI: 200 OK (Status: offer_sent)

    %% Step 5: Candidate Acceptance
    Note over HR,Candidate: Step 5: Candidate Acceptance & Webhook
    Candidate->>Zoho: Review & E-sign Offer Letter
    Zoho->>API: Webhook POST /api/zohosign/webhook/ (event: RequestCompleted)
    API->>API: Update OfferDocument (status="completed")
    API->>Engine: automation_engine(candidate, "offer_sent", "offer_accepted")
    Engine->>API: Record application.offer_accepted_date
    Engine->>UI: Trigger ManageEngine IT Onboarding Ticket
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
* **View**: `SalaryAnnexureViewSet`
* **Payload**:
  ```json
  {
    "candidate_id": "<job-application-uuid>",
    "designation": "Associate",
    "effective_from": "2026-12-01",
    "gross_monthly": 90000,
    "ctc_annual": 1200000,
    "net_monthly": 80000,
    "basic_da": 45000,
    "basket_allowances": 45000,
    "hra": 18000,
    "employer_pf": 5400,
    "employer_esic": 0,
    "employer_total": 5400,
    "employee_pf": 5400,
    "employee_pt": 200,
    "employee_esic": 0,
    "employee_total": 5600,
    "components": []
  }
  ```
* `candidate_id` is required and maps to `SalaryAnnexure.job_application`.
* One `SalaryAnnexure` record is allowed per Job Application.
* On successful creation, the view sets the annexure status to `sent`, transitions the application to `salary_annexure_review`, generates the local PDF, and sends the HR approval notification.

#### 1B. Generate / re-render the Salary Annexure PDF

* **URL**: `POST /api/application/<id>/generate-salary-annexure/`
* **View**: `GenerateSalaryAnnexureV2API`
* **Permission**: `IsAuthenticated` (HR / Admin)
* **Payload** *(optional)*:
  ```json
  {
    "offered_ctc": 1200000,
    "joining_date": "2026-12-01"
  }
  ```
* **Execution mode**:

  | Situation | Behaviour |
  |:---|:---|
  | Existing `SalaryAnnexure` record | Loads that record, generates the 3-page PDF with `generate_salary_annexure_pdf()`, and saves it to `candidate.documents.salary_annexure` |
  | No record and `offered_ctc` is supplied | Creates a basic `SalaryAnnexure` record, then generates and stores the PDF |
  | No record and `offered_ctc` is omitted | Returns `400 Bad Request`; create `/api/salary-annexures/` first |
  | Zoho Salary Annexure template configured | Not used currently; Salary Annexure Zoho dispatch is explicitly disabled and local PDF generation is the active mode |

* **State Transition**: `<any>` → `salary_annexure_review` via `automation_engine()`
* **Response `200 OK`** (current PDF maker mode):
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
> Salary Annexure review is HR-only. The generated PDF is not sent for candidate e-signature. After HR approval, the annexure can be used as the basis for the Offer Letter.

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
* **Payload**:
  ```json
  {
    "joining_date": "2026-12-01"
  }
  ```
* **Prerequisite**: Candidate must be in `approved_annexure` status (enforced by `automation_engine` transition validation).
* **Execution mode** *(determined at runtime)*:

  | Condition | Mode | Behaviour |
  |:---|:---|:---|
  | `ZOHO_OFFER_LETTER_TEMPLATE_ID` set | `zoho_template` | Calls `send_offer_letter_v2_zoho()`: creates Zoho Sign document (`is_quicksend=True`), **emails candidate directly** via Zoho Sign link; creates `OfferDocument` record |
  | Template ID empty *(current default)* | `pdf_maker` | Calls `generate_offer_letter_pdf()` in `pdf_maker.py`, saves to `offer_doc.signed_file`; creates `OfferDocument` record |

* **State Transition**: `approved_annexure` → `offer_sent` via `automation_engine()`
* **`OfferDocument` fields set**: `zoho_document_id` (from Zoho response), `raw_response` (full Zoho JSON — contains `request_id`), `status = "sent"`
* **Response `200 OK`** (Zoho template mode):
  ```json
  {
    "message": "Offer letter auto-generated and dispatched successfully via V2 workflow",
    "result": {
      "status": "success",
      "mode": "zoho_template",
      "zoho_document_id": "1890000001924002",
      "offer_document_id": "a24f0c92-3d84-45e1-88f2-1b12b509bc92"
    }
  }
  ```

> [!NOTE]
> `OfferDocument` stores `zoho_document_id` as a model field. The `request_id` returned by Zoho is stored inside `raw_response` (JSON). The webhook uses `zoho_document_id` to look up documents.

### 5. Preview Offer Letter PDF

* **URL**: `GET /api/application/<id>/offer-letter/preview/`
* **View**: `PreviewOfferLetterV2PDFAPI`
* **Response**: Binary stream — `Content-Type: application/pdf`, `Content-Disposition: inline`.

### 6. Zoho Sign Webhook Endpoint

* **URL**: `POST /api/zohosign/webhook/`
* **Payload** *(sent by Zoho Sign)*:
  ```json
  {
    "notifications": {
      "operation_type": "RequestCompleted"
    },
    "requests": {
      "request_id": "1890000001924001",
      "document_ids": [{"document_id": "1890000001924002"}]
    }
  }
  ```
* **Lookup**: Uses `document_ids[0].document_id` → `OfferDocument.zoho_document_id`
* **`RequestCompleted`**: Sets `OfferDocument.status = "completed"`, transitions application `offer_sent` → `offer_accepted`, logs `application.offer_accepted_date`, triggers IT onboarding provisioning journey.
* **`RequestRejected`**: Sets `OfferDocument.status = "rejected"`, transitions application → `offer_rejected`.

---

## 6. Environment Variables & Current Configuration

| Variable | Default in `settings.py` | Current `.env` Value | Status |
|:---|:---|:---|:---|
| `ZOHO_SALARY_ANNEXURE_TEMPLATE_ID` | `""` | *(not used)* | ✅ Code intentionally disabled; PDF maker is always used |
| `ZOHO_OFFER_LETTER_TEMPLATE_ID` | `""` | `"1890000001347001"` | ✅ Active (`Offer Letter.doc` — 2 signers: `HR` → `Candidate`) |
| `ZOHO_UNDERTAKING_TEMPLATE_ID` | `"1890000001886084"` | *(hardcoded default)* | ✅ Active |
| `ZOHO_CLIENT_ID` / `ZOHO_CLIENT_SECRET` | — | ✅ Set | ✅ Active |
| `ZOHO_REFRESH_TOKEN` | — | ✅ Set | ✅ Active |

**Zoho Sign Template Integration Notes (`onboarding/utils/zoho_sign.py`):**
* `_map_prefill_to_template_fields()` inspects `document_fields` from `GET /templates/{id}` so `field_text_data` / `field_date_data` match by Zoho **`field_label`** (supporting both Text-Tag templates and Zoho UI drag-dropped templates) and converts dates to each `CustomDate` field's `date_format` (`dd MMM yyyy`, `dd/MM/yyyy`, etc.).
* `_build_template_actions()` preserves multi-signer workflows defined on the template (e.g. `HR` at `signing_order=1` and `Candidate` at `signing_order=2`).

---

## 7. Current Database State (as of 2026-11-30)

| Entity | Count | Notes |
|:---|:---|:---|
| `JobApplication` total | 213 | — |
| `SalaryAnnexure` records | 1 | Sample record created for `Zeelsh sonagara` (`9430fb97-...`, ₹6,00,000 CTC) |
| `OfferDocument` records | 19 | Mix of legacy and V2 dispatches |
| Candidates in `offer_sent` | 8 | Includes live V2 Zoho Sign test for `Zeelsh sonagara` (`request_id=1890000002117012`) |
| Candidates in `salary_annexure_sent` | 3 | Legacy status (pre-V2) |
| Candidates in `approved_annexure` | 0 | Required before Step 4 Offer Letter transition |

---

## 8. Backward Compatibility & Legacy Preservation

To comply with the requirement not to break existing functionality:

| Feature | Legacy Implementation | V2 Workflow Implementation | Status |
| :--- | :--- | :--- | :--- |
| **Salary Annexure dispatch** | `SendForSalaryAnnexureEmailAPI`<br/>Manual PDF upload link emailed to HR | `GenerateSalaryAnnexureV2API`<br/>Automated calculation & PDF generation | Both active; legacy marked as `[LEGACY]` |
| **Offer Letter dispatch** | `SendForOfferLetterEmailAPI`<br/>Manual offer PDF upload | `GenerateOfferLetterV2API`<br/>Auto-generated 5-page offer & Zoho Sign | Both active; legacy marked as `[LEGACY]` |
| **Offer Letter Prefill** | `build_offer_prefill` | `build_offer_letter_v2_prefill` | Both preserved |
| **Salary Annexure Prefill** | *(n/a)* | `build_salary_annexure_v2_prefill` | V2 only |
| **Dispatch alias (offer)** | `send_offer_letter_autofill` | `send_offer_letter_v2_zoho`<br/>+ alias `send_offer_letter_zoho = send_offer_letter_v2_zoho` | Both preserved |
| **Dispatch alias (annexure)** | *(n/a)* | `send_salary_annexure_v2_zoho`<br/>+ alias `send_salary_annexure_zoho = send_salary_annexure_v2_zoho` | V2 only |
| **Legacy file-upload path** | `send_document_to_zoho_sign()` | — | Preserved; not called by V2 |
