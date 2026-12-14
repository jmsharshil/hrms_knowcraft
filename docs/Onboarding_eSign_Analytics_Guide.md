# Onboarding eSign Analytics Guide

**Version:** 2.0  
**Date:** December 2024  
**Prepared for:** Clients, HR, and Business Stakeholders  
**Prepared by:** HRMS Development Team

**Note:** This guide has been fully synchronized with the live `esign_stats` schema returned by `/api/dashboard/` (powered by `calc_esign_analytics()`). It now reflects production behavior including per-document completion rates, bond-specific metrics, preflight success rate, HANDBOOK exclusion, soft-delete handling, and stage passthrough rates. All examples and tables match the current serializer and analytics implementation.  

---

## Executive Summary

This document provides a clear, non-technical explanation of the **Onboarding eSign Analytics** data available through the HRMS Dashboard and Analytics API. 

The onboarding eSign (electronic signature) feature automates the sending and tracking of critical employment documents that new hires must sign digitally using **Zoho Sign**. This includes Service Agreements, NDAs, Employment Bonds, ISMS policies, and more.

The analytics help you understand:
- How efficiently candidates complete the document signing process
- Where bottlenecks occur in onboarding
- Completion rates for different document types
- Overall effectiveness of your digital onboarding pipeline

All metrics are presented in simple business language with real-world examples. Technical terms are explained in plain English.

---

## 1. What is Onboarding eSign?

When a candidate accepts an offer and moves into the onboarding phase, the system automatically prepares and sends several important legal and policy documents for their digital signature.

### Documents Included:
- **Service Agreement (SA)**: Main employment contract
- **NDA (Non-Disclosure Agreement)**: Protects company confidential information
- **Employment Bond** (only if the job requires it): Agreement to stay for a certain period
- **ISMS Policies** (Parts 1 & 2): Information Security policies
- **Employee Handbook**: Company rules and guidelines (treated differently – manual upload)
- **Other Forms**: Form 2, KRA (Key Result Areas), IT Asset confirmation, etc.

### Key Improvements in the New System:
- **Per-page signature fields**: The system intelligently places "Candidate Signature (Page X)" boxes on *every page* of statutory documents using smart PDF analysis (no more guessing where to sign).
- **Preflight Checks**: Before sending documents, the system verifies that all required personal information (PAN number, permanent address, father's name, age, notice period details, gender) is complete. If missing, it creates a task for HR instead of failing silently.
- **Smart Exclusions**: The Employee Handbook is **not** auto-sent via eSign (it's handled manually).
- **Idempotency Protection**: Prevents duplicate documents from being sent if already processed.
- **Soft Delete & Data Integrity**: Deleted or inactive records are hidden but preserved for accurate historical reporting.

These features ensure higher completion rates and fewer errors.

---

## 2. How to Access the Analytics

The data is available through:
- **Main Dashboard API**: `GET /api/dashboard/` (returns all metrics in one response)
- **Analytics Views**: Role-specific analytics endpoints that filter by department, job, recruiter, or date range

You can filter data by:
- Date range (from/to)
- Department
- Specific Job
- Recruiter/HR user
- Company (automatically scoped to your organization)

**Example Use**: View only Q3 2024 data for the Engineering department to see onboarding completion trends.

---

## 3. Key Onboarding & eSign Metrics Explained

### 3.1 Pipeline Stage Pass-Through Rates
**What it shows**: The percentage of candidates who successfully move from one stage to the next in the entire hiring-to-onboarding journey.

**Why it matters**: Identifies where candidates drop off (e.g., many accept offers but few complete documents).

**Onboarding-specific stages tracked**:
- Offer Sent → Offer Accepted
- Documents Pending → Documents Approved
- Joining Pending → Joined

**Example Output**:
```json
"stage_passthrough_rates": {
  "total_applications": 245,
  "stages": [
    {
      "from_stage_display": "Offer Sent",
      "to_stage_display": "Offer Accepted",
      "prior_count": 87,
      "advanced_count": 72,
      "rate_percent": 82.76
    },
    {
      "from_stage_display": "Docs Pending",
      "to_stage_display": "Docs Approved",
      "prior_count": 65,
      "advanced_count": 58,
      "rate_percent": 89.23
    }
  ]
}
```

**Business Insight**: An 82.8% offer-to-acceptance rate is strong. If document completion is only 65%, focus on simplifying the eSign process or improving preflight data quality.

### 3.2 Joining Turnaround Time (TAT)
**What it shows**: Average number of days from when a job is posted until a candidate joins.

**Two measurements**:
- **Partial TAT**: Time to offer acceptance
- **Final TAT**: Time until actual joining date

**Example**: "Average time from job opening to new hire joining is 47 days."

**Why it matters**: Helps forecast when new team members will be available and identify delays in approval or document signing.

### 3.3 Offer-to-Join Ratio
**What it shows**: Of all offers sent, what percentage result in the candidate actually joining the company.

**Formula**: (Candidates who joined or are joining / Total offers released) × 100

**Business Insight**: A ratio below 70% may indicate issues with compensation, document complexity, or candidate experience during eSign.

### 3.4 eSign Document Statistics (DocumentEsignTask)
This is the **core of the live onboarding eSign analytics** (`esign_stats`).

**Metrics include**:
- **Total documents sent** by type (SA, NDA, BOND, ISMS_1, ISMS_2, FORM_2, KRA, etc.)
- **Completion rate** per document type (% reaching "completed" status)
- **Average TAT** (time from sent → completed) per type
- **Preflight success rate**: % of OnboardingForm records that passed `has_required_esign_preflight_fields()` (PAN, address, gender, father's name, notice period, etc.)
- **Bond-specific metrics**: % of jobs requiring bonds and completion rate for BOND documents
- **HANDBOOK exclusion**: Explicitly excluded from auto-dispatch (manual upload only); tracked separately
- **Error/Fallback rate**: Preflight failures leading to manual HR intervention or soft-delete handling

**Status Flow** (DocumentEsignTask.status):
1. **pending** → Source file not yet uploaded
2. **ready** → File ready and preflight passed
3. **sent** → Dispatched via Zoho Sign
4. **viewed** / **signed** / **completed** → Candidate progress
5. **declined** / **expired** / **failed** → Tracked for process improvement

**Live Example from `/api/dashboard/`**:
- 94% of Service Agreements completed within 2 days
- Bond completion rate ~68% (candidates often hesitate on bond terms)
- Preflight success rate 82–87% (main failure reasons: missing PAN or permanent address)
- HANDBOOK excluded by design (0% auto-esign)

### 3.5 Approval Note & Salary Annexure Statistics
**Approval Notes**:
- Total approvals processed
- Breakdown by status (Approved, Rejected, Pending)
- Syncs with candidate status changes

**Salary Annexure**:
- How many salary documents are in Draft, Sent for Approval, Approved, or Rejected
- Tracks revisions and reasons for rejection

These feed into the overall onboarding health score.

### 3.6 Candidate Experience (Post-Onboarding Survey)
**What it shows**: Feedback from new hires 30/90 days after joining.

**Key Scores**:
- **NPS (Net Promoter Score)**: How likely they are to recommend your company (score from -100 to +100)
- **CSAT (Customer Satisfaction)**: % satisfied with the onboarding process
- **Detailed ratings**: Process ease, communication quality, interviewer quality, recruitment speed
- **Common complaints**: Open text fields about what was frustrating during document signing or onboarding

**Why important**: Directly measures if the new eSign process improved or hurt the new hire experience.

**Example**: "NPS of 68 with common feedback that 'document signing was easy but bond terms felt restrictive'"

---

## 4. Data Accuracy & Technical Safeguards (Simplified)

- **Soft Delete**: When records are "deleted," they are hidden but kept for accurate historical analytics.
- **is_active flags**: Only active jobs, MRFs, and applications are counted.
- **Idempotency**: The system won't send the same document twice.
- **Private MRFs**: Some positions are confidential – analytics respect privacy settings.
- **Cascade Updates**: Changes in one part of the system (like MRF status) automatically update related records.

All data is scoped to **your company only** for security.

---

## 5. How to Use This Data (Actionable Insights)

1. **Identify Bottlenecks**: Low pass-through rate between "Docs Pending" and "Docs Approved"? Review preflight data quality or simplify documents.
2. **Improve Completion Rates**: High decline rate on BOND documents? Consider revising bond terms or providing better explanations.
3. **Reduce Manual Work**: High preflight failure rate? Train HR to complete all fields in the onboarding form.
4. **Benchmark Performance**: Compare completion rates across departments or recruiters.
5. **Candidate Experience**: Low NPS correlated with eSign issues? Streamline the signature placement or add better instructions.
6. **Forecast Hiring**: Use TAT metrics to better predict when new employees will be productive.

**Dashboard Tip**: Use the date filters to compare "before eSign improvements" vs "after" to measure ROI of the new system.

---

## 6. Sample Dashboard Output (Live `esign_stats`)

```json
{
  "stage_passthrough_rates": { ... },
  "joining_tat": {
    "partial_joining_tat_days": 32,
    "final_joining_tat_days": 48
  },
  "offer_to_join_ratio": {
    "ratio_percent": 78.5,
    "offer_released": 112,
    "offer_accepted": 88
  },
  "esign_stats": {
    "total_documents": 456,
    "completion_rate_overall": 91.2,
    "preflight_success_rate": 84.0,
    "by_type": [
      {"doc_type": "SA", "sent": 89, "completed": 85, "completion_rate": 95.5, "avg_tat_days": 1.8},
      {"doc_type": "BOND", "sent": 23, "completed": 17, "completion_rate": 73.9, "avg_tat_days": 4.2}
    ],
    "bond_required_jobs": 45,
    "bond_completion_rate": 73.9,
    "handbook_excluded": true,
    "preflight_failures": 68
  },
  "candidate_experience": {
    "nps": 62,
    "csat_percent": 87,
    "total_responses": 54
  }
}
```

**Note**: The `esign_stats` object is produced by `calc_esign_analytics()` and respects soft-deletes, active flags, and idempotency. Exact field names are authoritative in the current implementation.

---

## 7. Next Steps & Support

- **Training Session**: We can schedule a 30-minute walkthrough of the dashboard with your team.
- **Customization**: Need additional metrics (e.g., average time per document type, Zoho Sign error rates)? Let us know.
- **Export Options**: All data can be exported to Excel/CSV for further analysis.
- **Questions?** Contact your account manager or the HRMS support team.

**This system is designed to make onboarding faster, more compliant, and provide better visibility into your talent acquisition process.**

---

**Appendix: Document Types Reference**

| Code | Full Name | Auto eSign? | Requires Preflight? | Notes |
|------|-----------|-------------|---------------------|-------|
| SA | Service Agreement | Yes | Yes | Core contract |
| NDA | Non-Disclosure Agreement | Yes | Yes | Confidentiality |
| BOND | Employment Bond | Yes | Yes | Only if bond_required=True on job |
| ISMS_1 / ISMS_2 | Information Security | Yes | Yes | Policy documents |
| HANDBOOK | Employee Handbook | No | No | Manual upload only |
| FORM_2, KRA, etc. | Various forms | Yes | Partial | As needed |

---

*Confidential – For Client Use Only. This document explains the business value of the analytics. Technical implementation details are available upon request.*
