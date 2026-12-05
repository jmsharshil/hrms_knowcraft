# E-Sign Zoho Template Migration Plan

> **Goal**: Replace manual PDF-upload e-signing for Statutory and Joining documents with auto-generation via Zoho Sign templates — matching the pattern already used for Offer Letter and Salary Annexure V2.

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

### Target Flow (Zoho Template Auto-Generation)

```
DOJ-0 event
  └─► generate_esign_documents_v2(app)
        └─► for each doc_type:
              ├─ build_esign_field_data(app, doc_type)  → prefill dict
              ├─ look up ZOHO_<DOC>_TEMPLATE_ID in settings
              │
              ├─ [template configured] → send_document_via_zoho_template()
              │       └─► GET /api/v1/templates/{id}  (fetch action_id)
              │             └─► POST /api/v1/templates/{id}/createdocument
              │                   └─► DocumentEsignTask.status = 'sent' (immediately)
              │
              └─ [template NOT configured] → status='pending' (HR uploads manually — fallback)

Zoho Sign emails candidate automatically
  └─► Candidate opens link → fills blanks (if any) → signs
        └─► Webhook → handle_esign_webhook()
              └─► DocumentEsignTask.status = 'completed'
                    └─► download_completed_sign_document() → save signed PDF
```

---

## 2. Architecture Diagram

```mermaid
flowchart TD
    A["DOJ-0 Event\n(candidate joins)"] --> B["generate_esign_documents_v2(app)"]

    B --> C{"For each\ndoc_type"}

    C --> D["build_esign_field_data\n(app, doc_type)"]
    D --> E{"Template ID\nconfigured\nin settings?"}

    E -- Yes --> F["send_document_via_zoho_template\n(doc_task, template_id, field_data)"]
    E -- No --> G["status = 'pending'\nHR uploads manually\n(legacy fallback)"]

    F --> H["GET /templates/{id}\nfetch action_id"]
    H --> I["POST /templates/{id}/createdocument\nis_quicksend=True\nfield_data prefilled"]
    I --> J["DocumentEsignTask\nstatus = 'sent'\nzoho_request_id saved"]

    J --> K["Zoho Sign\nemails candidate"]
    G --> L["HR uploads\nsource_file PDF"]
    L --> M["send_document_to_zoho_sign\n(legacy)"]
    M --> K

    K --> N["Candidate opens\nZoho Sign link"]
    N --> O{"Fillable\ndoc?"}
    O -- Yes --> P["Candidate fills\nblanks in Zoho Sign"]
    O -- No --> Q["Candidate reviews\npolicy doc"]
    P --> R["Candidate Signs"]
    Q --> R

    R --> S["Zoho Sign\nwebhook fires"]
    S --> T["handle_esign_webhook()"]
    T --> U["DocumentEsignTask\nstatus = 'completed'"]
    U --> V["download_completed_sign_document()\nsave signed PDF"]
    V --> W["All docs complete?\nNotify HR"]

    style F fill:#22c55e,color:#fff
    style I fill:#22c55e,color:#fff
    style G fill:#f59e0b,color:#fff
    style M fill:#f59e0b,color:#fff
```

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

## 6. New Code Components

### 6a. `onboarding/utils/zoho_sign.py`

**New function** (mirrors `send_undertaking_signoff()`):

```python
def send_document_via_zoho_template(doc_task, template_id, field_data, notes=""):
    """
    Send a DocumentEsignTask using a Zoho Sign template.
    Replaces the manual source_file upload path for supported doc types.
    
    Pattern: same as send_undertaking_signoff()
    """
    # 1. Fetch template to get action_id for candidate signer slot
    # 2. Build actions list with candidate email + action_id
    # 3. POST /templates/{template_id}/createdocument  with field_data
    # 4. Update doc_task: zoho_request_id, zoho_document_id, status='sent'
```

**Existing functions — UNCHANGED (legacy, kept as-is):**
- `send_document_to_zoho_sign()` — marked `# LEGACY: manual file upload path`
- `bulk_upload` endpoint in `DocumentEsignTaskViewSet`
- `send_to_zoho` endpoint in `DocumentEsignTaskViewSet`

### 6b. `onboarding/utils/esign_tasks.py`

**New function:**

```python
def build_esign_field_data(app, doc_type):
    """
    Returns the field_data dict for prefilling a Zoho Sign template.
    Returns {} for static/signature-only documents.
    """
```

**New function:**

```python
def generate_esign_documents_v2(app):
    """
    V2: Creates DocumentEsignTask rows AND immediately dispatches via Zoho templates.
    Falls back to status='pending' (manual upload) if template ID not configured.
    
    Replaces: generate_esign_documents() [kept as LEGACY]
    """
```

**Existing function — UNCHANGED:**
- `generate_esign_documents()` — marked `# LEGACY`
- `send_documents_for_esign()` — marked `# LEGACY`

### 6c. `onboarding/tasks/onboarding_tasks.py`

**DOJ-0 task**: Replace call to `generate_esign_documents()` with `generate_esign_documents_v2()`.

```python
# OLD (legacy):
generate_esign_documents(app)   # LEGACY
send_documents_for_esign(app)   # LEGACY

# NEW:
generate_esign_documents_v2(app)  # handles dispatch internally
```

---

## 7. Settings Changes

### 7a. `settings.py` — add:

```python
# ─── Zoho Sign Template IDs ───────────────────────────────────────────────────
# Statutory Documents
ZOHO_SA_TEMPLATE_ID           = os.getenv("ZOHO_SA_TEMPLATE_ID", "")
ZOHO_NDA_TEMPLATE_ID          = os.getenv("ZOHO_NDA_TEMPLATE_ID", "")
ZOHO_BOND_TEMPLATE_ID         = os.getenv("ZOHO_BOND_TEMPLATE_ID", "")
ZOHO_IT_POLICY_TEMPLATE_ID    = os.getenv("ZOHO_IT_POLICY_TEMPLATE_ID", "")
ZOHO_ISMS_TEMPLATE_ID         = os.getenv("ZOHO_ISMS_TEMPLATE_ID", "")
ZOHO_HANDBOOK_TEMPLATE_ID     = os.getenv("ZOHO_HANDBOOK_TEMPLATE_ID", "")

# Joining Documents
ZOHO_FORM2_TEMPLATE_ID        = os.getenv("ZOHO_FORM2_TEMPLATE_ID", "")
ZOHO_FORM11_TEMPLATE_ID       = os.getenv("ZOHO_FORM11_TEMPLATE_ID", "")
ZOHO_FORMF_TEMPLATE_ID        = os.getenv("ZOHO_FORMF_TEMPLATE_ID", "")
ZOHO_NOMINATION_INS_TEMPLATE_ID = os.getenv("ZOHO_NOMINATION_INS_TEMPLATE_ID", "")
# ─────────────────────────────────────────────────────────────────────────────
```

### 7b. `.env` — add (after template IDs are created in Zoho Sign):

```dotenv
# Statutory docs
ZOHO_SA_TEMPLATE_ID=<id from Zoho Sign>
ZOHO_NDA_TEMPLATE_ID=<id from Zoho Sign>
ZOHO_BOND_TEMPLATE_ID=<id from Zoho Sign>
ZOHO_IT_POLICY_TEMPLATE_ID=<id from Zoho Sign>
ZOHO_ISMS_TEMPLATE_ID=<id from Zoho Sign>
ZOHO_HANDBOOK_TEMPLATE_ID=<id from Zoho Sign>

# Joining docs
ZOHO_FORM2_TEMPLATE_ID=<id from Zoho Sign>
ZOHO_FORM11_TEMPLATE_ID=<id from Zoho Sign>
ZOHO_FORMF_TEMPLATE_ID=<id from Zoho Sign>
ZOHO_NOMINATION_INS_TEMPLATE_ID=<id from Zoho Sign>
```

### 7c. Template ID Lookup Map (in `esign_tasks.py`)

```python
DOC_TYPE_TEMPLATE_MAP = {
    "SA":             settings.ZOHO_SA_TEMPLATE_ID,
    "NDA":            settings.ZOHO_NDA_TEMPLATE_ID,
    "BOND":           settings.ZOHO_BOND_TEMPLATE_ID,
    "ISMS_1":         settings.ZOHO_IT_POLICY_TEMPLATE_ID,
    "ISMS_2":         settings.ZOHO_ISMS_TEMPLATE_ID,
    "HANDBOOK":       settings.ZOHO_HANDBOOK_TEMPLATE_ID,
    "FORM_2":         settings.ZOHO_FORM2_TEMPLATE_ID,
    "FORM_11":        settings.ZOHO_FORM11_TEMPLATE_ID,
    "FORM_F":         settings.ZOHO_FORMF_TEMPLATE_ID,
    "NOMINATION_INS": settings.ZOHO_NOMINATION_INS_TEMPLATE_ID,
    "KRA":            "",   # manual / legacy fallback
}
```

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

## 10. Zoho Sign Template Creation Checklist (HR Prerequisites)

> [!IMPORTANT]
> These steps must be completed by HR/admin in the **Zoho Sign UI** before deploying the code. The template IDs must be recorded and added to `.env`.

| Step | Document | Action in Zoho Sign | Fields to Map |
|------|----------|--------------------|-|
| 1 | Service Agreement `.doc` | Upload → Create Template → map 40+ text fields | All salary + personal fields |
| 2 | NDA `.docx` | Upload → Create Template → map 4 text fields | Name, Joining_Date, Address, PAN |
| 3 | Bond `.docx` | Upload → Create Template → map 9 text fields | Name, Salutation, Father_Name, Years, Location, Designation, Joining_Date, Address |
| 4 | IT Acceptable Usage Policy `.pdf` | Upload → Create Template → add 1 Signature field | Signature only |
| 5 | ISMS Summary Policy `.pdf` | Upload → Create Template → add 1 Signature field | Signature only |
| 6 | Handbook 2026 `.pdf` | Upload → Create Template → add 1 Signature field | Signature only |
| 7 | Form-2 `.doc` → convert to PDF | Upload → Create Template → Signature + text fields | Name, Date (candidate fills rest) |
| 8 | PF Form 11 `.doc` → convert to PDF | Upload → Create Template → Signature field | Name only |
| 9 | Gratuity Form F `.doc` → convert to PDF | Upload → Create Template → Signature field | Name only |
| 10 | Insurance Nomination `.docx` | Upload → Create Template → 2 text fields + Signature | Crafter_Name, Crafter_Code |

> [!TIP]
> When naming template fields in Zoho Sign, use **exactly** the same names as the merge fields in the Word documents (e.g., `Name`, `Joining_Date`, `Basic_Salary_Monthly`) to ensure the field_data dict keys match without transformation.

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

## 14. Migration Path

| Phase | Action | Owner |
|-------|--------|-------|
| **Phase 0 — Prerequisite** | Create all Zoho Sign templates in Zoho Sign UI, map field names | HR / Admin |
| **Phase 0 — Prerequisite** | Collect all template IDs, add to `.env` | Dev |
| **Phase 1 — Code** | Add `send_document_via_zoho_template()` to `zoho_sign.py` | Dev |
| **Phase 1 — Code** | Add `build_esign_field_data()` to `esign_tasks.py` | Dev |
| **Phase 1 — Code** | Add `generate_esign_documents_v2()` to `esign_tasks.py` | Dev |
| **Phase 1 — Code** | Add `HANDBOOK` to `DocumentEsignTask.doc_type` choices + migration | Dev |
| **Phase 1 — Code** | Add all `ZOHO_*_TEMPLATE_ID` to `settings.py` | Dev |
| **Phase 1 — Code** | Update DOJ-0 task to call V2 function | Dev |
| **Phase 2 — Test** | Test with one doc type (e.g., NDA — fewest fields) in Zoho Sign sandbox | Dev |
| **Phase 2 — Test** | Test full SA with salary data, verify all 40+ fields prefilled | Dev |
| **Phase 2 — Test** | Test Bond (conditional: set `bond_required=True`) | Dev |
| **Phase 3 — Deploy** | Deploy to staging, run a mock DOJ-0 for a test candidate | Dev + HR |
| **Phase 3 — Deploy** | Verify signed PDFs download correctly via webhook | Dev |
| **Phase 4 — Live** | Enable for production, monitor first 5 real joiners | Dev + HR |
| **Phase 5 — KRA** | Decide KRA strategy (Option A/B/C), implement separately | Dev + HR |

---

## 15. Backward Compatibility Guarantees

| Component | Status | Notes |
|-----------|--------|-------|
| `send_document_to_zoho_sign()` | ✅ Unchanged (LEGACY) | Still callable; existing flows unaffected |
| `generate_esign_documents()` | ✅ Unchanged (LEGACY) | Marked legacy, not called by new flow |
| `send_documents_for_esign()` | ✅ Unchanged (LEGACY) | Marked legacy |
| `bulk_upload` API endpoint | ✅ Unchanged | HR can still upload manually |
| `send_to_zoho` API endpoint | ✅ Unchanged | HR can still send manually |
| `handle_esign_webhook()` | ✅ Unchanged | Already handles both old and new flows |
| Existing `DocumentEsignTask` rows | ✅ Unaffected | Pending rows stay pending; HR can upload |
| Fallback: empty template ID | ✅ Automatic | Rows with unconfigured templates stay `'pending'` |

---

*Last updated: 2026-11-25 | Status: Planning Phase — Pending HR template creation in Zoho Sign UI*
