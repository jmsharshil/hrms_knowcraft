# Calculate Annexure by CTC API

**Endpoint:** `POST /api/application/calculate-annexure/`  
**View:** `CalculateAnnexureFromCTCApi` (`onboarding/views.py`)  
**Auth:** `AllowAny` (no auth required)  
**DB Side Effects:** None (pure calculation / preview endpoint)  
**Source Rules:** `Structure_18.12.2026.xlsx` + department offer/probation rules

---

## 1. Request Body

```json
{
  "offered_ctc": 900000,
  "grade": "auto",
  "designation": "Associate",
  "department": "US Taxation",
  "pf_mode": "pf_25k",
  "include_pf": true,
  "include_pt": true,
  "bonus_rate_percent": 10.5
}
```

### Field Reference & Choices

| Field | Type | Required | Default | Allowed Values / Choices | Description |
|---|---|---|---|---|---|
| `offered_ctc` *(alias: `ctc_annual`)* | `number` | **Yes** | — | Positive integer (annual CTC in INR) | Annual CTC used to calculate the full salary breakup. |
| `grade` | `string` | No | `"auto"` | `"auto"`, `"A"`, `"B"`, `"C"`, `"D"`, `"E"` | `"auto"` maps CTC to Grade A–E automatically (see **Grade Brackets** below). |
| `designation` | `string` | No | `null` | Any designation string (see **Designations & Default Bonus Rates** below) | Determines default variable bonus rate when no custom override is provided (unknown values default to `8%`). |
| `department` | `string` | No | `null` | e.g. `"US Taxation"`, `"US Accounts"`, `"Valuation"`, `"Advisory"`, `"General"`, etc. | Determines `variant` (`"us_accounts"` vs `"general"`) and probation period (`6 months` vs `3 months`). |
| `pf_mode` | `string` | No | `"pf_25k"` | `"pf_25k"` (aliases: `"PF"`, `"pf"`, `"structure"`, `"3000"`)<br>`"full_pf"` (aliases: `"Full PF"`, `"full"`, `"standard"`)<br>`"no_pf"` (aliases: `"NA"`, `"na"`, `"N/A"`, `"not_applicable"`, `"none"`, `"off"`, `"0"`, `"false"`) | Controls Employer & Employee PF calculation per `Structure_18.12.2026.xlsx`. **Blocked (HTTP `400`)** if `"no_pf"` / `"NA"` is selected for monthly CTC `< ₹25,000` (annual `< ₹3,00,000`). |
| `include_pf` | `boolean` | No | `true` | `true`, `false` | When `false`, forces `pf_mode = "no_pf"` (same `< ₹25,000/month` validation applies). |
| `include_pt` | `boolean` | No | `true` | `true`, `false` | When `true`, deducts ₹200/month Professional Tax if `gross_monthly >= 12,000`. |
| `bonus_rate_percent` | `number` / `string` | No | `null` | `0` to `100` (decimals allowed, e.g. `8`, `12`, `15`, `20`, `25`, `10.5`, `0.5`, `0`) | **Recommended override field.** Always interpreted as a percentage (`10.5` → `10.5%`). Overrides the designation default. |
| `custom_bonus_rate` | `number` / `string` | No | `null` | Ratio (`0`–`1`, e.g. `0.085` → `8.5%`) **or** percent (`> 1` or ends with `%`, e.g. `"12%"`, `10.5`) | Alternative override field for custom bonus rate. |
| `bonus_rate` | `number` / `string` | No | `null` | Same parsing as `custom_bonus_rate` | Alternative override field for custom bonus rate. |

> **Override precedence for bonus rate:** `bonus_rate_percent` → `custom_bonus_rate` → `bonus_rate` → designation default (`resolve_designation_bonus_rate`).

---

## 2. Reference Choices & Business Rules

### Grade Brackets (`grade: "auto"`)

| Grade | Annual CTC Range | HRA (% of Basic) | Conveyance Cap / mo | Child Edu Cap / mo | Internet Cap / mo | LTA (% of Basic, max ₹15,000/mo) | Meal Cap / mo |
|---|---|---|---|---|---|---|---|
| **A** | `< ₹6,00,100` | `50%` | `₹0` | `₹0` | `₹0` | `0%` | `₹0` |
| **B** | `₹6,00,100 – ₹12,50,099` | `50%` | `₹2,500` | `₹3,000` | `₹500` | `8%` | `₹0` |
| **C** | `₹12,50,100 – ₹25,00,099` | `50%` | `₹5,000` | `₹3,000` | `₹1,000` | `8%` | `₹8,000` |
| **D** | `₹25,00,100 – ₹40,00,099` | `50%` | `₹10,000` | `₹3,000` | `₹1,500` | `8%` | `₹8,000` |
| **E** | `>= ₹40,00,100` | `50%` | `₹20,000` | `₹3,000` | `₹2,500` | `8%` | `₹8,000` |

### Bonus Rate Presets (`bonus_rate_options`)

Formula: `on_ctc = 1 - 1 / (1 + on_gross)`

| Label | `on_gross_percent` | `on_gross_ratio` | `on_ctc_percent` |
|---|---|---|---|
| `"8%"` | `8.0` | `0.08` | `7.4` |
| `"12%"` | `12.0` | `0.12` | `10.7` |
| `"15%"` | `15.0` | `0.15` | `13.0` |
| `"20%"` | `20.0` | `0.20` | `16.7` |
| `"25%"` | `25.0` | `0.25` | `20.0` |
| **Other (Custom)** | Any decimal `0`–`100` | `pct / 100` | Calculated dynamically |

### Designations & Default Bonus Rates (`Input` sheet)

| Designation | Default Bonus Rate |
|---|---|
| `Peon`, `Office Manager`, `Analyst`, `Associate`, `Advanced Associate`, `Advanced Analyst`, `Senior Associate`, `Senior Associate I`, `Senior Associate II`, `Senior Analyst I`, `Senior Analyst II`, `Team Lead`, `Assistant Manager`, `Associate Manager`, `Manager` | `8%` (`0.08`) |
| `Senior Manager` | `15%` (`0.15`) |
| `Associate Vice President` (`AVP`), `Senior Associate Vice President` (`SAVP`) | `20%` (`0.20`) |
| Any other / blank designation | `8%` (`0.08`) |

### PF Formula (`Structure_18.12.2026.xlsx`, cell `D11`)

```excel
=ROUND(IF(I6="Full PF",D6*12%,IF(I6="PF",MIN(25000,D8-D28-D33)*12%,IF(I6="NA",IF(D8-D28-D33>25000,0,(D8-D28-D33)*12%),0))),0)
```

Where:
- `D6` = Basic Salary (Incl. DA)
- `D8` = Gross Fixed Compensation (`basic + fbp`)
- `D28` = HRA
- `D33` = Conveyance Allowance
- `pf_wage = MAX(0, D8 - D28 - D33)`

| `pf_mode` | Excel `I6` | Calculation |
|---|---|---|
| `"full_pf"` | `"Full PF"` | `ROUND(basic * 12%, 0)` |
| `"pf_25k"` *(default)* | `"PF"` | `ROUND(MIN(25000, pf_wage) * 12%, 0)` |
| `"no_pf"` | `"NA"` | `0` if `pf_wage > 25,000`, else mandatory `ROUND(pf_wage * 12%, 0)` |

### Non-Negative Table I (FBP) Guarantee
- Every Table I component (`hra`, `children_education_allowance`, `telephone_internet_allowance`, `meals_allowance`, `conveyance_allowance`, `leave_travel_allowance`, `special_allowance`) is clamped sequentially to the remaining FBP pool (`>= 0`).
- LTA (`D31`) uses the updated `Structure_18.12.2026.xlsx` formula: `ROUND(MIN(lta_pct * basic, 15000, D7 - SUM(D28:D30, D32:D33)), 0)`.
- For low CTCs where the ₹22,500 basic floor exceeds monthly fixed pay, `basic_da` is capped to the available fixed pay with `basket_allowances = 0` so no negative value is ever returned.

---

## 3. Success Response (`200 OK`)

```json
{
  "success": true,
  "offered_ctc": 900000,
  "grade": "B",
  "designation": "Associate",
  "department": "US Taxation",
  "variant": "us_accounts",
  "probation_period": "6 months",
  "bonus_rate": 0.105,
  "bonus_rate_percent": 10.5,
  "applied_bonus_rate": 0.095,
  "applied_bonus_percent": 9.5,
  "is_custom_bonus_rate": true,
  "bonus_rate_options": [
    {
      "label": "8%",
      "on_gross_percent": 8.0,
      "on_gross_ratio": 0.08,
      "on_ctc_percent": 7.4
    },
    {
      "label": "12%",
      "on_gross_percent": 12.0,
      "on_gross_ratio": 0.12,
      "on_ctc_percent": 10.7
    },
    {
      "label": "15%",
      "on_gross_percent": 15.0,
      "on_gross_ratio": 0.15,
      "on_ctc_percent": 13.0
    },
    {
      "label": "20%",
      "on_gross_percent": 20.0,
      "on_gross_ratio": 0.2,
      "on_ctc_percent": 16.7
    },
    {
      "label": "25%",
      "on_gross_percent": 25.0,
      "on_gross_ratio": 0.25,
      "on_ctc_percent": 20.0
    }
  ],
  "pf_mode": "pf_25k",
  "breakdown": {
    "ctc_annual": 900000,
    "ctc_monthly": 75000,
    "basic_da": 33711,
    "hra": 16856,
    "children_education_allowance": 3000,
    "telephone_internet_allowance": 500,
    "leave_travel_allowance": 2697,
    "meals_allowance": 0,
    "conveyance_allowance": 2500,
    "special_allowance": 5158,
    "books_periodicals": 0,
    "medical_allowance": 0,
    "uniform_allowance": 0,
    "driver_salary": 0,
    "car_maintenance": 0,
    "basket_allowances": 30711,
    "gross_monthly": 64422,
    "employer_pf": 3000,
    "employer_esic": 0,
    "employer_insurance": 400,
    "employer_variable_component": 7127,
    "employer_gratuity": 1622,
    "employer_total": 12149,
    "employee_pf": 3000,
    "employee_pt": 200,
    "employee_esic": 0,
    "employee_total": 3200,
    "net_monthly": 61222
  },
  "readable": {
    "ctc_annual": "₹900,000",
    "ctc_monthly": "₹75,000",
    "gross_monthly": "₹64,422",
    "net_monthly": "₹61,222",
    "basic_da": "₹33,711",
    "hra": "₹16,856",
    "special_allowance": "₹5,158",
    "employer_pf": "₹3,000",
    "employee_pf": "₹3,000"
  },
  "default_notes": {
    "main_notes": ["..."],
    "fbp_notes": ["..."]
  },
  "message": "Annexure calculated from CTC, designation, and department using Structure_18.12.2026.xlsx & department rules"
}
```

---

## 4. Error Responses (`400 Bad Request`)

### Missing CTC
```json
{
  "error": "offered_ctc (or ctc_annual) is required"
}
```

### Non-numeric CTC
```json
{
  "error": "offered_ctc must be a valid number"
}
```

### `"No PF"` / `"NA"` selected for `< ₹25,000` monthly CTC (`< ₹3,00,000` annual)
```json
{
  "error": "Cannot select 'No PF' (NA) when monthly CTC is less than ₹25,000 (annual CTC below ₹3,00,000). PF is mandatory as per Structure rules."
}
```

### Invalid / Out-of-Range Bonus Rate
```json
{
  "error": "Bonus rate percentage must be between 0 and 100."
}
```
```json
{
  "error": "Invalid bonus rate 'abc'. Expected a number or percentage."
}
```

---

## 5. Related Endpoints That Support These Fields

The same `pf_mode` validation (`< ₹25,000/month`) and custom bonus rate overrides (`bonus_rate_percent`, `custom_bonus_rate`, `bonus_rate`) are also supported by:

- `POST /api/salary-annexures/` (Create)
- `PATCH /api/salary-annexures/{id}/` (Update draft/sent/rejected)
- `POST /api/salary-annexures/{id}/revise/` (Revise — now allowed pre-joining even from `approved` / `offer_accepted`)
- `POST /api/application/{id}/generate-salary-annexure-v2/` (V2 Auto-Generate / Restart pre-joining)
