import os
import django
from django.conf import settings

if not settings.configured:
    settings.configure(
        DEBUG=True,
        DATABASES={
            "default": {
                "ENGINE": "django.db.backends.sqlite3",
                "NAME": ":memory:",
            }
        },
        INSTALLED_APPS=[
            "django.contrib.contenttypes",
            "django.contrib.auth",
            "rest_framework",
            "accounts",
            "onboarding",
            "jobs",
            "slots",
            "mrf",
        ],
        USE_TZ=True,
        REST_FRAMEWORK={
            "DEFAULT_AUTHENTICATION_CLASSES": [],
            "DEFAULT_PERMISSION_CLASSES": [],
            "TEST_REQUEST_RENDERER_CLASSES": [
                "rest_framework.renderers.JSONRenderer",
            ],
        },
        SECRET_KEY="test-secret-key",
    )
    django.setup()

import io
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pdfplumber
from django.test import SimpleTestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from onboarding.serializers import _reconcile_salary_annexure_fields
from onboarding.utils import pdf_maker, zoho_sign
from onboarding.views import (
    GenerateOfferLetterV2API,
    GenerateSalaryAnnexureV2API,
    SalaryAnnexureViewSet,
)


class SalaryAnnexureMathTests(SimpleTestCase):
    def test_param_gupta_annexure_demo_pdf_exact_match(self):
        calc = pdf_maker.calculate_salary_annexure_from_ctc(3550000)

        # Page 1: Annexure A Compensation & Benefits Statement
        self.assertEqual(calc["basic_da"], 133548)
        self.assertEqual(calc["basket_allowances"], 131748)
        self.assertEqual(calc["gross_monthly"], 265296)
        self.assertEqual(calc["employer_pf"], 1800)
        self.assertEqual(calc["employer_esic"], 0)
        self.assertEqual(calc["employer_insurance"], 400)
        self.assertEqual(calc["employer_variable_component"], 21914)
        self.assertEqual(calc["employer_gratuity"], 6424)
        self.assertEqual(calc["employer_total"], 1800 + 400 + 21914 + 6424)
        self.assertEqual(calc["ctc_monthly"], 295834)
        self.assertEqual(calc["ctc_annual"], 3550008)

        # Page 2: Table I Flexible Benefit Plan (FBP) Structure
        self.assertEqual(calc["hra"], 66774)
        self.assertEqual(calc["children_education_allowance"], 3000)
        self.assertEqual(calc["telephone_internet_allowance"], 1500)
        self.assertEqual(calc["leave_travel_allowance"], 10684)
        self.assertEqual(calc["meals_allowance"], 8000)
        self.assertEqual(calc["conveyance_allowance"], 10000)
        self.assertEqual(calc["special_allowance"], 31790)

        fbp_sum = (
            calc["hra"]
            + calc["children_education_allowance"]
            + calc["telephone_internet_allowance"]
            + calc["leave_travel_allowance"]
            + calc["meals_allowance"]
            + calc["conveyance_allowance"]
            + calc["special_allowance"]
        )
        self.assertEqual(fbp_sum, calc["basket_allowances"])

        # Deductions & Net Salary
        self.assertEqual(calc["employee_pf"], 1800)
        self.assertEqual(calc["employee_pt"], 200)
        self.assertEqual(calc["employee_esic"], 0)
        self.assertEqual(calc["employee_total"], 2000)
        self.assertEqual(calc["net_monthly"], 265296 - 2000)

    def test_mathematical_invariants_across_all_ctc_brackets(self):
        for ctc in (240000, 360000, 600000, 720000, 1200000, 1700000, 3550000, 5000000):
            c = pdf_maker.calculate_salary_annexure_from_ctc(ctc)
            for k, v in c.items():
                self.assertGreaterEqual(v, 0, f"Negative {k}={v} for CTC={ctc}")

            fbp_sum = (
                c["hra"]
                + c["children_education_allowance"]
                + c["telephone_internet_allowance"]
                + c["leave_travel_allowance"]
                + c["meals_allowance"]
                + c["conveyance_allowance"]
                + c["special_allowance"]
                + c["books_periodicals"]
            )
            self.assertEqual(fbp_sum, c["basket_allowances"], f"FBP sum mismatch for {ctc}")
            self.assertEqual(c["basic_da"] + c["basket_allowances"], c["gross_monthly"])
            stat_b = c["employer_pf"] + c["employer_esic"]
            var_d = c["employer_insurance"] + c["employer_variable_component"] + c["employer_gratuity"]
            self.assertEqual(c["employer_total"], stat_b + var_d)
            self.assertEqual(c["gross_monthly"] + c["employer_total"], c["ctc_monthly"])
            self.assertEqual(c["ctc_monthly"] * 12, c["ctc_annual"])
            self.assertEqual(c["employee_total"], c["employee_pf"] + c["employee_pt"] + c["employee_esic"])
            self.assertEqual(c["net_monthly"], c["gross_monthly"] - c["employee_total"])

        # Low CTC triggers statutory ESIC (<= 21,000 gross) and proportional PF
        low = pdf_maker.calculate_salary_annexure_from_ctc(240000)
        self.assertGreater(low["employer_esic"], 0)
        self.assertGreater(low["employee_esic"], 0)
        self.assertLess(low["employer_pf"], 1800)

    def test_reconciles_unbalanced_annexure_for_pdf_and_zoho_prefill(self):
        candidate = SimpleNamespace(
            candidate_name="Param Gupta",
            joining_date="2026-12-10",
            job=SimpleNamespace(
                designation=SimpleNamespace(name="Manager"),
                department=SimpleNamespace(name="Advisory"),
            ),
        )
        # Simulate stale/unbalanced DB row (wrong net_monthly=100, wrong ctc_annual=720000, zero Table I)
        stale_annex = SimpleNamespace(
            designation="Manager",
            effective_from="2026-12-10",
            basic_da=Decimal("27000.00"),
            basket_allowances=Decimal("27000.00"),
            hra=Decimal("0.00"),
            medical_allowance=Decimal("0.00"),
            leave_travel_allowance=Decimal("0.00"),
            telephone_internet_allowance=Decimal("0.00"),
            books_periodicals=Decimal("0.00"),
            uniform_allowance=Decimal("0.00"),
            driver_salary=Decimal("0.00"),
            car_maintenance=Decimal("0.00"),
            meals_allowance=Decimal("0.00"),
            special_allowance=Decimal("0.00"),
            children_education_allowance=Decimal("0.00"),
            conveyance_allowance=Decimal("0.00"),
            gross_monthly=Decimal("54000.00"),
            employer_pf=Decimal("1800.00"),
            employer_esic=Decimal("0.00"),
            employer_insurance=Decimal("0.00"),
            employer_variable_component=Decimal("0.00"),
            employer_gratuity=Decimal("0.00"),
            employer_total=Decimal("1800.00"),
            employee_pf=Decimal("1800.00"),
            employee_pt=Decimal("200.00"),
            employee_esic=Decimal("0.00"),
            employee_total=Decimal("2000.00"),
            net_monthly=Decimal("100.00"),  # Wrong!
            ctc_annual=Decimal("720000.00"),  # Inconsistent with 55,800/m!
            job_application=candidate,
        )

        comp = pdf_maker.compute_offer_compensation(stale_annex)
        self.assertEqual(comp["gross_m"], 54000.0)
        self.assertEqual(comp["total_fbp_m"], 27000.0)
        self.assertGreater(comp["hra_m"], 0)
        self.assertEqual(comp["ctc_m"], 55800.0)
        self.assertEqual(comp["ctc_a"], 55800.0 * 12)
        self.assertEqual(comp["net_m"], 52000.0)

        prefill = zoho_sign.build_salary_annexure_v2_prefill(candidate, stale_annex)["field_text_data"]
        self.assertEqual(prefill["TotalFBPMonthly"], "27,000")
        self.assertEqual(prefill["CTCMonthly"], "55,800")
        self.assertEqual(prefill["CTCAnnual"], "669,600")
        self.assertNotEqual(prefill["HRAMonthly"], "0")

        # Rendered PDF must also match 55,800 CTC = C(55,800) + D(0) instead of printing 60,000
        _, pdf_bytes, _ = pdf_maker.generate_salary_annexure_pdf(stale_annex)
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            p1_text = pdf.pages[0].extract_text() or ""
            p2_text = pdf.pages[1].extract_text() or ""
        self.assertIn("55,800", p1_text)
        self.assertIn("669,600", p1_text)
        self.assertIn("13,500", p2_text)

    def test_serializer_reconciliation_fixes_manual_wrong_net_and_ctc(self):
        payload = {
            "basic_da": Decimal("45000.00"),
            "hra": Decimal("18000.00"),
            "special_allowance": Decimal("27000.00"),
            "basket_allowances": Decimal("45000.00"),
            "gross_monthly": Decimal("90000.00"),
            "employer_pf": Decimal("5400.00"),
            "employer_total": Decimal("999.00"),  # Wrong
            "employee_pf": Decimal("5400.00"),
            "employee_pt": Decimal("200.00"),
            "employee_total": Decimal("500.00"),  # Wrong
            "net_monthly": Decimal("80000.00"),  # Wrong (must be 90000 - 5600 = 84400)
            "ctc_annual": Decimal("1200000.00"),  # Wrong (must be 95400 * 12 = 1144800)
        }
        reconciled = _reconcile_salary_annexure_fields(payload)
        self.assertEqual(reconciled["employer_total"], Decimal("5400.0"))
        self.assertEqual(reconciled["employee_total"], Decimal("5600.0"))
        self.assertEqual(reconciled["net_monthly"], Decimal("84400.0"))
        self.assertEqual(reconciled["ctc_annual"], Decimal("1144800.0"))

        ctc_only = _reconcile_salary_annexure_fields({"ctc_annual": Decimal("3550000.00")})
        self.assertEqual(ctc_only["basic_da"], Decimal("133548.0"))
        self.assertEqual(ctc_only["gross_monthly"], Decimal("265296.0"))
        self.assertEqual(ctc_only["net_monthly"], Decimal("263296.0"))

    @patch("onboarding.views.send_salary_annexure_email")
    @patch("onboarding.views.log_salary_annexure_history")
    @patch("onboarding.views.automation_engine", return_value=(True, None))
    @patch("onboarding.utils.zoho_sign.send_salary_annexure_v2_zoho", return_value={"status": "success"})
    @patch("onboarding.views.SalaryAnnexure.objects.create")
    @patch("onboarding.views.get_object_or_404")
    def test_generate_salary_annexure_v2_api_uses_exact_demo_formula(
        self,
        mock_get_app,
        mock_create,
        _mock_zoho,
        _mock_auto,
        _mock_hist,
        _mock_email,
    ):
        app = SimpleNamespace(
            id="app-math-1",
            candidate_name="Param Gupta",
            status="salary_annexure_prep",
            joining_date="2026-12-10",
            salary_annexure=None,
            job=SimpleNamespace(designation=SimpleNamespace(name="Manager")),
            save=MagicMock(),
        )
        mock_get_app.return_value = app

        created_annex = MagicMock(id="annex-1", status="draft", job_application=app)
        mock_create.return_value = created_annex

        req = APIRequestFactory().post(
            "/api/application/app-math-1/generate-salary-annexure/",
            {"offered_ctc": 3550000},
            format="json",
        )
        force_authenticate(req, user=SimpleNamespace(id="hr-1", is_authenticated=True))
        resp = GenerateSalaryAnnexureV2API.as_view()(req, id="app-math-1")

        self.assertEqual(resp.status_code, 200)
        mock_create.assert_called_once()
        kw = mock_create.call_args.kwargs
        self.assertEqual(kw["basic_da"], Decimal("133548"))
        self.assertEqual(kw["basket_allowances"], Decimal("131748"))
        self.assertEqual(kw["gross_monthly"], Decimal("265296"))
        self.assertEqual(kw["hra"], Decimal("66774"))
        self.assertEqual(kw["employer_variable_component"], Decimal("21914"))
        self.assertEqual(kw["employer_gratuity"], Decimal("6424"))
        self.assertEqual(kw["net_monthly"], Decimal("263296"))
        self.assertEqual(kw["ctc_annual"], Decimal("3550008"))


class OfferBranchLocationRedispatchTests(SimpleTestCase):
    def _candidate(self, mrf_city="Ahmedabad"):
        return SimpleNamespace(
            id="cand-branch-1",
            candidate_name="Aarav Shah",
            candidate_email="aarav@example.com",
            address="Ahmedabad, Gujarat",
            location=mrf_city,
            joining_date=None,
            salary_annexure=None,
            onboarding_form=None,
            save=MagicMock(),
            job=SimpleNamespace(
                location=mrf_city,
                designation=SimpleNamespace(name="Senior Analyst"),
                department=SimpleNamespace(name="Advisory"),
                mrf=SimpleNamespace(location=mrf_city),
            ),
        )

    def test_resolve_branch_location_uses_passed_branch_address_as_office_location(self):
        candidate = self._candidate(mrf_city="Ahmedabad")

        city, addr = zoho_sign.resolve_branch_location(candidate, "Mumbai")
        self.assertEqual(city, "Mumbai")
        self.assertEqual(addr, "Mumbai")

        city2, addr2 = zoho_sign.resolve_branch_location(
            candidate,
            "101 WeWork Enam Sambhav, BKC, Mumbai, Maharashtra 400051",
        )
        self.assertEqual(city2, "Mumbai")
        self.assertEqual(addr2, "101 WeWork Enam Sambhav, BKC, Mumbai, Maharashtra 400051")

        city3, addr3 = zoho_sign.resolve_branch_location(candidate, "Gift City Tower")
        self.assertEqual(city3, "Gift City Tower")
        self.assertEqual(addr3, "Gift City Tower")

    def test_offer_letter_pdf_uses_branch_address_override_on_page1_and_annexure_b(self):
        candidate = self._candidate(mrf_city="Ahmedabad")
        _, pdf_bytes, _ = pdf_maker.generate_offer_letter_pdf(
            candidate,
            branch_address="WeWork Enam Sambhav, BKC, Mumbai",
        )
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            p1_text = pdf.pages[0].extract_text() or ""
            p3_text = pdf.pages[2].extract_text() or ""
            p4_text = pdf.pages[3].extract_text() or ""

        self.assertIn("based in Mumbai", " ".join(p1_text.split()))
        self.assertIn("Annexure A", p3_text)
        self.assertIn("Annexure B", p4_text)
        self.assertIn("WeWork Enam Sambhav, BKC, Mumbai", " ".join(p4_text.split()))

    @patch("onboarding.utils.zoho_sign.send_offer_letter_v2_zoho", return_value={"status": "success", "mode": "zoho_pdf"})
    @patch("onboarding.utils.zoho_sign.recall_zoho_offer", return_value=True)
    @patch("onboarding.views.OfferDocument.objects.filter")
    @patch("onboarding.views.get_object_or_404")
    def test_redispatch_endpoints_forward_branch_address(
        self,
        mock_get_obj,
        mock_offer_filter,
        mock_recall,
        mock_send_offer,
    ):
        from onboarding.views import SalaryAnnexureViewSet, UpdatestatusAPI

        candidate = self._candidate(mrf_city="Ahmedabad")
        candidate.status = "offer_pending"
        mock_get_obj.return_value = candidate

        # 1) GenerateOfferLetterV2API accepts branch_address
        req1 = APIRequestFactory().post(
            "/api/application/cand-branch-1/generate-offer-letter/",
            {"branch_address": "17-B Ratan Bag Colony, Indore"},
            format="json",
        )
        force_authenticate(req1, user=SimpleNamespace(id="hr-1", is_authenticated=True))
        resp1 = GenerateOfferLetterV2API.as_view()(req1, id="cand-branch-1")
        self.assertEqual(resp1.status_code, 200)
        self.assertEqual(mock_send_offer.call_args.kwargs["branch_address"], "17-B Ratan Bag Colony, Indore")

        # 2) Re-dispatch via SalaryAnnexureViewSet.approve recalls stale offer & forwards branch_address
        mock_send_offer.reset_mock()
        annex = SimpleNamespace(
            id="annex-1",
            status="approved",
            job_application=candidate,
            created_at=None,
            updated_at=None,
            save=MagicMock(),
        )
        active_offer = SimpleNamespace(id="old-off-1", status="sent", zoho_document_id="zdoc-old", sent_at=None, created_at=None)
        mock_offer_filter.return_value.order_by.return_value.first.return_value = active_offer

        view = SalaryAnnexureViewSet()
        req2 = APIRequestFactory().post(
            "/api/salary-annexures/annex-1/approve/",
            {"branch_address": "Mumbai"},
            format="json",
        )
        req2.user = SimpleNamespace(id="hr-1", is_authenticated=True)
        view.request = req2
        view.get_object = MagicMock(return_value=annex)
        resp2 = view.approve(req2, pk="annex-1")

        self.assertEqual(resp2.status_code, 200)
        mock_recall.assert_called_once_with(active_offer)
        self.assertEqual(mock_send_offer.call_args.kwargs["branch_address"], "Mumbai")

        # 3) UpdatestatusAPI approved_annexure forwards office_location/branch_address
        mock_send_offer.reset_mock()
        mock_offer_filter.return_value.order_by.return_value.first.return_value = None
        candidate.status = "salary_annexure_review"
        candidate.salary_annexure = annex
        annex.status = "approved"
        with patch("onboarding.views.JobApplication.objects.get", return_value=candidate), \
             patch("onboarding.views.automation_engine", return_value=(True, None)):
            req3 = APIRequestFactory().post(
                "/api/application/cand-branch-1/update-status/",
                {"status": "approved_annexure", "branch_address": "Gurugram"},
                format="json",
            )
            force_authenticate(req3, user=SimpleNamespace(id="hr-1", is_authenticated=True))
            resp3 = UpdatestatusAPI.as_view()(req3, id="cand-branch-1")
        self.assertEqual(resp3.status_code, 200)
        self.assertEqual(mock_send_offer.call_args.kwargs["branch_address"], "Gurugram")

