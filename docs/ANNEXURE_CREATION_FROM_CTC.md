# Annexure Creation from CTC Logic

**File:** `onboarding/views.py` (primarily `GenerateSalaryAnnexureV2API`, `CalculateAnnexureFromCTCApi`, and supporting helpers)

**Last Updated:** Based on fixes for `ctc_monthly` `FieldError` and reconciliation invariants.

## Root Cause / Context

The `SalaryAnnexure` model **does not** have a `ctc_monthly` field. The core calculator `calculate_salary_annexure_from_ctc()` (in `onboarding/utils/pdf_maker.py`) returns both `ctc_annual` **and** a transient `ctc_monthly`.

Previous serializer paths leaked `ctc_monthly` into `validated_data`, causing a `FieldError` on model save. The current implementation in `views.py` (and updated serializer/reconciliation helpers) safely excludes it.

**Primary frontend payload remains minimal:** `{"offered_ctc": 1800000, "grade": "C", ...}` (CTC-only fast path).

## Core Calculation Entry Points in `views.py`

### 1. `GenerateSalaryAnnexureV2API.post()` (Main V2 Creation Flow)

```python
# Key excerpt (updated for safety + reconciliation)
if offered_ctc and (not annexure or recalculate or annexure.status in ("draft", "rejected")):
    meta = get_annexure_calculation_metadata(
        offered_ctc,
        grade=explicit_grade or "auto",
        designation=desig,
        department=dept,
        pf_mode=explicit_pf_mode,
    )
    calc = calculate_salary_annexure_from_ctc(
        offered_ctc,
        grade=meta["grade"],
        designation=desig,
        department=dept,
        pf_mode=meta["pf_mode"],
        # include_pf, include_pt, etc.
    )
    
    # Build model-safe dict — explicitly excludes transient fields
    model_fields = {
        "ctc_annual": Decimal(str(calc.get("ctc_annual", offered_ctc))),
        "gross_monthly": Decimal(str(calc.get("gross_monthly", 0))),
        "net_monthly": Decimal(str(calc.get("net_monthly", 0))),
        "basic_da": Decimal(str(calc.get("basic_da", 0))),
        "basket_allowances": Decimal(str(calc.get("basket_allowances", 0))),
        "hra": Decimal(str(calc.get("hra", 0))),
        # ... (medical, lta, special_allowance, employer_pf/esic/gratuity,
        #      employee_pf/pt/esic, etc. — full list in views.py)
        "grade": meta["grade"],
        "pf_mode": meta["pf_mode"],
        "designation": desig,
        "department": dept or None,
        "effective_from": job_application.joining_date or timezone.now().date(),
    }
    
    # Create or update
    if annexure is None:
        annexure = SalaryAnnexure.objects.create(
            job_application=job_application,
            prepared_by=request.user,
            **model_fields,
        )
    else:
        for k, v in model_fields.items():
            setattr(annexure, k, v)
        annexure.save()
    
    # ALWAYS reconcile after CTC path (enforces invariants)
    reconcile_salary_annexure_instance(annexure, save=True)
```

**Then:**
- `_apply_custom_notes_to_annexure(annexure, request.data)` (if notes supplied).
- Handles `save_as_draft`, `send_to_candidate`, default `"sent"` + Zoho Sign dispatch via `_dispatch_annexure_to_candidate_portal()`.

### 2. `SalaryAnnexureViewSet.revise()` (Revision Flow)

```python
if offered_ctc_or_ctc_annual and not component_override:
    calc = calculate_salary_annexure_from_ctc(target_ctc, grade=..., ...)
    for k, v in calc.items():
        if k != "ctc_monthly" and hasattr(annexure, k):  # explicit guard
            setattr(annexure, k, v)
else:
    reconcile_salary_annexure_instance(annexure, save=False)
```

### 3. `CalculateAnnexureFromCTCApi.post()` (Pure Calculation Endpoint)

Dedicated preview endpoint (no model write):

```python
# POST /api/salary-annexure/calculate-from-ctc/
meta = get_annexure_calculation_metadata(...)
calc = calculate_salary_annexure_from_ctc(...)

return Response({
    "grade": meta["grade"],
    "variant": meta["variant"],
    "probation_period": meta["probation_period"],
    "bonus_rate": meta["bonus_rate"],
    "department": dept,
    "pf_mode": meta["pf_mode"],
    "breakdown": calc,                    # full numeric dict (incl. ctc_monthly)
    "readable": {k: f"₹{v:,.0f}" for k,v in calc.items()},  # formatted strings
    "default_notes": build_default_notes(...),
})
```

Used by frontend for live preview of salary breakdown before saving.

## Key Technical Decisions & Invariants (Unchanged)

- **Centralized calculation:** All paths delegate to:
  - `onboarding/utils/pdf_maker.py` → `get_annexure_calculation_metadata()`, `calculate_salary_annexure_from_ctc()`, `build_default_notes()`, `generate_salary_annexure_pdf()`.
  - `_reconcile_salary_annexure_fields()` (serializer) / `reconcile_salary_annexure_instance()` (utils).
- **ctc_monthly is transient** — computed only, deliberately excluded from model saves (`if k != "ctc_monthly"`, `.pop("ctc_monthly", None)`, `.get()` guards).
- **Reconciliation runs before every save:**
  - Enforces `Basic + FBP Basket = Gross Monthly`.
  - Enforces `C + D = CTC`.
  - Auto-allocates remaining FBP basket.
  - Normalizes PF/grade/variant based on department rules.
- **Notes handling:** `_apply_custom_notes_to_annexure()`, `_extract_annexure_notes_extra_data()`, `normalize_custom_annexure_notes()` support shorthand keys (`main_notes`, `fbp_notes`, `extra_notes`, `reset`, etc.).
- **Offer Letter integration:** After annexure approval (`approved_annexure` status), `_dispatch_offer_after_annexure_approval()` triggers Zoho Sign via `send_offer_letter_v2_zoho()`.
- **History & State:** `log_salary_annexure_history()`, status machine (`draft` → `sent` → `approved`/`rejected`), revision counting.
- No model changes required. `extra_kwargs` on `SalaryAnnexureSerializer` relaxes read-only fields for CTC fast-path.

## Helper Functions in `views.py` (Supporting Annexure/CTC Flow)

- `_apply_custom_notes_to_annexure()` �� merges shorthand notes, supports `reset`, normalizes via `pdf_maker`.
- `_extract_offer_fields_payload()` / `_build_merged_offer_fields()` — for OfferDocument integration.
- `_dispatch_annexure_to_candidate_portal()` — generates token, updates status, calls Zoho Sign + portal email.
- `_is_active_zoho_offer()` — guards against duplicate/redundant Zoho dispatches.
- `_request_payload()` — robust parsing for both DRF `request.data` and raw POST.
- `_save_new_offer_version()` — creates draft OfferDocument with PDF snapshot.

## Frontend → Backend Contract (Minimal CTC Payload)

```json
{
  "offered_ctc": 1800000,
  "grade": "C",                    // optional ("auto" resolution)
  "designation": "Senior Analyst",
  "department": "Valuation",
  "pf_mode": "standard",           // "standard" | "higher" | "none"
  "effective_from": "2025-04-01",
  "custom_annexure_notes": { "main_notes": "...", "fbp_notes": "..." }
}
```

**Response includes** full breakdown, readable values, resolved metadata, and PDF generation readiness.

## Related Files

- `onboarding/utils/pdf_maker.py` — **Source of truth** for all math, metadata lookup (Structure.xlsx), default notes, PDF/HTML generation.
- `onboarding/serializers.py` — `SalaryAnnexureSerializer`, `_reconcile_salary_annexure_fields()` (with `ctc_monthly` pop).
- `onboarding/models.py` — `SalaryAnnexure` (no `ctc_monthly` field).
- `FRONTEND_WORKFLOW_V2_API.md` — Overall V2 API contract.
- `WORKFLOW_V2.md` — Business process overview.

## Outcome

- `POST /api/salary-annexures/` (CTC-only) and `/api/onboarding/annexure/calculate-from-ctc/` now succeed cleanly.
- No more `FieldError: 'ctc_monthly'`.
- All paths enforce salary invariants via reconciliation.
- Calculation logic is fully documented, deduplicated where possible, and ready for frontend V2 flows.

**See also:** `test_onboarding_api.py`, `test_onboarding_fixes.py` for test coverage of CTC paths.
