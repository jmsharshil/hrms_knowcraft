import io
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from pypdf import PdfReader
from rest_framework.test import APIRequestFactory, force_authenticate

from onboarding.serializers import SalaryAnnexureSerializer, _reconcile_salary_annexure_fields
from onboarding.utils import pdf_maker, zoho_sign
from onboarding.utils.stage_transition_rules import validate_transition
from onboarding.views import (
    CalculateAnnexureFromCTCApi,
    CandidateAnnexureDecisionAPI,
    CandidateAnnexurePortalAPI,
    CandidateAnnexurePortalPDFAPI,
    GenerateSalaryAnnexureV2API,
    OfferDocumentViewSet,
    OfferLetterDraftAPI,
    SalaryAnnexureViewSet,
)


class DepartmentDesignationCTCCalculationTests(SimpleTestCase):
    def test_auto_grade_designation_bonus_pf_mode_and_department_profiles(self):
        # CTC -> Structure.xlsx auto Grade A-E
        self.assertEqual(pdf_maker.resolve_grade_from_ctc(500000), "A")
        self.assertEqual(pdf_maker.resolve_grade_from_ctc(900000), "B")
        self.assertEqual(pdf_maker.resolve_grade_from_ctc(1800000), "C")
        self.assertEqual(pdf_maker.resolve_grade_from_ctc(3550000), "D")
        self.assertEqual(pdf_maker.resolve_grade_from_ctc(5000000), "E")

        # Designation -> bonus rate (case-insensitive + aliases)
        self.assertEqual(pdf_maker.resolve_designation_bonus_rate("Associate"), 0.08)
        self.assertEqual(pdf_maker.resolve_designation_bonus_rate("senior manager"), 0.15)
        self.assertEqual(pdf_maker.resolve_designation_bonus_rate("AVP"), 0.20)

        # Department -> probation & Offer variant
        us_prof = pdf_maker.resolve_department_annexure_profile(department="US Taxation", designation="Senior Manager")
        self.assertEqual(us_prof["variant"], "us_accounts")
        self.assertEqual(us_prof["probation_period"], "6 months")
        self.assertEqual(us_prof["bonus_rate"], 0.15)

        gen_prof = pdf_maker.resolve_department_annexure_profile(department="Valuation & Advisory", designation="Manager")
        self.assertEqual(gen_prof["variant"], "general")
        self.assertEqual(gen_prof["probation_period"], "3 months")
        self.assertEqual(gen_prof["bonus_rate"], 0.08)

        # Compare pf_mode variants cleanly while default keeps 1,800 statutory cap
        base_calc = pdf_maker.calculate_salary_annexure_from_ctc(
            900000, grade="auto", designation="Senior Manager", department="US Taxation"
        )
        pf_25k_calc = pdf_maker.calculate_salary_annexure_from_ctc(
            900000, grade="auto", designation="Senior Manager", department="US Taxation", pf_mode="pf_25k"
        )
        no_pf_calc = pdf_maker.calculate_salary_annexure_from_ctc(
            900000, grade="auto", designation="Senior Manager", department="US Taxation", pf_mode="no_pf"
        )
        self.assertEqual(base_calc["employer_pf"], 1800)
        self.assertEqual(pf_25k_calc["employer_pf"], 3000)
        self.assertEqual(no_pf_calc["employer_pf"], 0)
        self.assertGreater(base_calc["employer_variable_component"], pdf_maker.calculate_salary_annexure_from_ctc(900000, grade="B", designation="Manager")["employer_variable_component"])

    def test_calculate_annexure_api_returns_grade_department_designation_metadata(self):
        self.assertEqual(reverse("calculate-annexure-from-ctc"), "/api/application/calculate-annexure/")

        req = APIRequestFactory().post(
            "/api/application/calculate-annexure/",
            {
                "offered_ctc": 1800000,
                "designation": "Senior Manager",
                "department": "US Accounts",
            },
            format="json",
        )
        resp = CalculateAnnexureFromCTCApi.as_view()(req)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["grade"], "C")
        self.assertEqual(resp.data["department"], "US Accounts")
        self.assertEqual(resp.data["variant"], "us_accounts")
        self.assertEqual(resp.data["probation_period"], "6 months")
        self.assertEqual(resp.data["bonus_rate"], 0.15)
        self.assertEqual(resp.data["pf_mode"], "pf_1800")
        self.assertIn("default_notes", resp.data)
        self.assertEqual(resp.data["breakdown"]["employer_pf"], 1800)


class NewAnnexureCandidatePortalAndOfferDraftFlowTests(SimpleTestCase):
    def _make_app_and_annexure(self):
        app = SimpleNamespace(
            id="app-flow-1",
            pk="app-flow-1",
            candidate_name="Riya Patel",
            candidate_email="riya@example.com",
            status="salary_annexure_prep",
            joining_date=date(2026, 12, 20),
            address="Ahmedabad, Gujarat",
            location="Ahmedabad",
            gender="Female",
            onboarding_form=None,
            job=SimpleNamespace(
                location="Ahmedabad",
                designation=SimpleNamespace(name="Senior Manager"),
                department=SimpleNamespace(name="US Accounts"),
                mrf=SimpleNamespace(location="Ahmedabad", department=SimpleNamespace(name="US Accounts")),
            ),
            save=MagicMock(),
        )
        calc = pdf_maker.calculate_salary_annexure_from_ctc(
            1800000, grade="auto", designation="Senior Manager", department="US Accounts"
        )
        annex = SimpleNamespace(
            id="annex-flow-1",
            pk="annex-flow-1",
            job_application=app,
            prepared_by=SimpleNamespace(id="hr-1", email="hr@knowcraft.in", is_authenticated=True),
            designation="Senior Manager",
            department="US Accounts",
            grade="C",
            pf_mode="pf_1800",
            effective_from=date(2026, 12, 20),
            status="draft",
            revision_count=0,
            rejection_reason="",
            notes="Custom performance bonus clause",
            custom_annexure_notes=None,
            candidate_portal_token=None,
            candidate_portal_sent_at=None,
            candidate_responded_at=None,
            components=SimpleNamespace(all=lambda: []),
            created_at=datetime(2026, 12, 14, 10, 0, 0),
            updated_at=datetime(2026, 12, 14, 10, 0, 0),
            save=MagicMock(),
            **{k: Decimal(str(v)) for k, v in calc.items() if k != "ctc_monthly"},
        )
        app.salary_annexure = annex
        return app, annex

    def test_stage_transitions_support_option1_and_option2(self):
        self.assertTrue(validate_transition("salary_annexure_prep", "offer_pending")[0])
        self.assertTrue(validate_transition("rejected_annexure", "offer_pending")[0])
        self.assertTrue(validate_transition("rejected_annexure", "salary_annexure_review")[0])
        self.assertTrue(validate_transition("offer_sent", "offer_pending")[0])

    @override_settings(FRONTEND_URL="https://hrms.knowcraft.test")
    @patch("onboarding.views.send_hr_annexure_decision_email")
    @patch("onboarding.views.send_candidate_annexure_portal_email")
    @patch("onboarding.utils.zoho_sign.send_salary_annexure_v2_zoho", return_value={"status": "success", "mode": "pdf_maker"})
    @patch("onboarding.views.log_salary_annexure_history")
    @patch("onboarding.views.automation_engine", return_value=(True, None))
    @patch("onboarding.views.SalaryAnnexure.objects.create")
    @patch("onboarding.views.get_object_or_404")
    def test_option1_draft_send_candidate_reject_revise_resend_and_approve(
        self,
        mock_get_obj,
        mock_create,
        _mock_auto,
        _mock_hist,
        _mock_pdf,
        mock_portal_email,
        mock_hr_decision_email,
    ):
        app, annex = self._make_app_and_annexure()
        app.salary_annexure = None
        mock_get_obj.return_value = app
        mock_create.return_value = annex
        hr_user = SimpleNamespace(id="hr-1", name="HR User", email="hr@knowcraft.in", is_authenticated=True, role="hr")

        # 1. Generate & Save as Draft (does not email candidate or HR yet)
        draft_req = APIRequestFactory().post(
            "/api/application/app-flow-1/generate-salary-annexure/",
            {
                "offered_ctc": 1800000,
                "designation": "Senior Manager",
                "department": "US Accounts",
                "action": "draft",
            },
            format="json",
        )
        force_authenticate(draft_req, user=hr_user)
        draft_resp = GenerateSalaryAnnexureV2API.as_view()(draft_req, id="app-flow-1")
        self.assertEqual(draft_resp.status_code, 200)
        self.assertEqual(draft_resp.data["status"], "draft")
        self.assertEqual(draft_resp.data["grade"], "C")
        self.assertEqual(draft_resp.data["department"], "US Accounts")
        mock_portal_email.assert_not_called()

        # 2. Option 1: Send Annexure to Candidate Portal
        app.salary_annexure = annex
        viewset = SalaryAnnexureViewSet()
        send_req = APIRequestFactory().post(
            "/api/salary-annexures/annex-flow-1/send-to-candidate/",
            {},
            format="json",
        )
        send_req.user = hr_user
        viewset.request = send_req
        viewset.get_object = MagicMock(return_value=annex)
        send_resp = viewset.send_to_candidate(send_req, pk="annex-flow-1")
        self.assertEqual(send_resp.status_code, 200)
        self.assertEqual(annex.status, "sent")
        token = send_resp.data["token"]
        self.assertTrue(token)
        self.assertEqual(
            send_resp.data["portal_url"],
            f"https://hrms.knowcraft.test/annexure-review/{token}/",
        )
        mock_portal_email.assert_called_once()

        # 3. Candidate views separate portal API + PDF stream
        with patch("onboarding.views.SalaryAnnexure.objects.select_related") as mock_sr:
            mock_sr.return_value = MagicMock()
            with patch("onboarding.views.get_object_or_404", return_value=annex):
                portal_req = APIRequestFactory().get(f"/api/candidate-annexure/{token}/")
                portal_resp = CandidateAnnexurePortalAPI.as_view()(portal_req, token=token)
        self.assertEqual(portal_resp.status_code, 200)
        self.assertEqual(portal_resp.data["department"], "US Accounts")
        self.assertEqual(portal_resp.data["grade"], "C")
        self.assertTrue(portal_resp.data["can_respond"])
        self.assertTrue(portal_resp.data["pdf_url"].endswith(f"/api/candidate-annexure/{token}/pdf/"))

        with patch("onboarding.views.get_object_or_404", return_value=annex):
            pdf_req = APIRequestFactory().get(f"/api/candidate-annexure/{token}/pdf/")
            pdf_resp = CandidateAnnexurePortalPDFAPI.as_view()(pdf_req, token=token)
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertEqual(pdf_resp["Content-Type"], "application/pdf")

        # 4. Candidate rejects without reason -> 400 (reason mandatory)
        with patch("onboarding.views.get_object_or_404", return_value=annex):
            bad_dec_req = APIRequestFactory().post(
                f"/api/candidate-annexure/{token}/decision/",
                {"decision": "reject", "reason": "   "},
                format="json",
            )
            bad_dec_resp = CandidateAnnexureDecisionAPI.as_view()(bad_dec_req, token=token)
        self.assertEqual(bad_dec_resp.status_code, 400)

        # 5. Candidate rejects with reason -> HR receives rejection notification
        with patch("onboarding.views.get_object_or_404", return_value=annex):
            rej_req = APIRequestFactory().post(
                f"/api/candidate-annexure/{token}/decision/",
                {"decision": "reject", "reason": "Expected base pay 1.6L/month"},
                format="json",
            )
            rej_resp = CandidateAnnexureDecisionAPI.as_view()(rej_req, token=token)
        self.assertEqual(rej_resp.status_code, 200)
        self.assertEqual(annex.status, "rejected")
        self.assertEqual(annex.rejection_reason, "Expected base pay 1.6L/month")
        mock_hr_decision_email.assert_called_once_with(annex, "reject", reason="Expected base pay 1.6L/month")

        # 6. HR edits ALL/CTC fields, saves new version & resends updated Annexure
        mock_portal_email.reset_mock()
        rev_req = APIRequestFactory().post(
            "/api/salary-annexures/annex-flow-1/revise/",
            {
                "offered_ctc": 2000000,
                "notes": "Updated after candidate discussion",
                "send_to_candidate": True,
            },
            format="json",
        )
        rev_req.user = hr_user
        viewset.request = rev_req
        rev_resp = viewset.revise(rev_req, pk="annex-flow-1")
        self.assertEqual(rev_resp.status_code, 200)
        self.assertEqual(annex.revision_count, 1)
        self.assertEqual(rev_resp.data["version"], 2)
        self.assertEqual(annex.status, "sent")
        mock_portal_email.assert_called_once()
        new_token = annex.candidate_portal_token

        # 7. Candidate approves v2 -> notifies HR without auto-sending Offer Letter
        mock_hr_decision_email.reset_mock()
        with patch("onboarding.views.get_object_or_404", return_value=annex):
            app_req = APIRequestFactory().post(
                f"/api/candidate-annexure/{new_token}/decision/",
                {"decision": "approve"},
                format="json",
            )
            app_resp = CandidateAnnexureDecisionAPI.as_view()(app_req, token=new_token)
        self.assertEqual(app_resp.status_code, 200)
        self.assertEqual(annex.status, "approved")
        self.assertEqual(app_resp.data["next_actions"], ["keep_approved_annexure", "create_offer_letter"])
        mock_hr_decision_email.assert_called_once_with(annex, "approve")

    @patch("onboarding.utils.zoho_sign.send_offer_letter_v2_zoho")
    @patch("onboarding.utils.zoho_sign.recall_zoho_offer", return_value=True)
    @patch("onboarding.views.log_offer_letter_history")
    @patch("onboarding.views.automation_engine", return_value=(True, None))
    @patch("onboarding.views.OfferDocument.objects.filter")
    @patch("onboarding.views.get_object_or_404")
    def test_option2_direct_create_offer_edit_all_fields_version_and_resend(
        self,
        mock_get_obj,
        mock_offer_filter,
        _mock_auto,
        _mock_hist,
        mock_recall,
        mock_send_offer,
    ):
        app, annex = self._make_app_and_annexure()
        hr_user = SimpleNamespace(id="hr-1", pk="hr-1", name="HR User", email="hr@knowcraft.in", is_authenticated=True, role="hr")
        self.assertEqual(reverse("offer-letter-draft", kwargs={"id": "app-flow-1"}), "/api/application/app-flow-1/offer-letter/draft/")

        # Option 2: GET Offer Draft fields for candidate directly from salary_annexure_prep
        class _ListQS(list):
            def first(self):
                return self[0] if self else None

        mock_get_obj.return_value = app
        mock_offer_filter.return_value.order_by.return_value = _ListQS()

        get_req = APIRequestFactory().get("/api/application/app-flow-1/offer-letter/draft/")
        force_authenticate(get_req, user=hr_user)
        get_resp = OfferLetterDraftAPI.as_view()(get_req, id="app-flow-1")
        self.assertEqual(get_resp.status_code, 200)
        fields = get_resp.data["offer_fields"]
        self.assertEqual(fields["variant"], "us_accounts")
        self.assertEqual(fields["probation_period"], "6 months")
        self.assertEqual(fields["department"], "US Accounts")

        # Edit ALL Offer Letter fields and verify generated PDF renders every edited field cleanly
        edited_fields = {
            **fields,
            "salutation": "Dr.",
            "candidate_name": "Riya Patel",
            "candidate_address": "12 SG Highway, Ahmedabad",
            "designation": "Principal Manager",
            "department": "Advisory US Practice",
            "branch_location": "Mumbai",
            "branch_address": "WeWork Enam Sambhav, BKC, Mumbai",
            "probation_period": "6 months",
            "probation_words": "6 (six) months",
            "notice_period_probation": "45 Days",
            "notice_period_confirmation": "90 Days",
            "reporting_time": "9:30 AM",
            "joining_date": "2027-01-15",
            "working_hours_text": "Flexible hybrid schedule of 40 hours per week.",
            "joining_bonus": 100000,
            "notes": "Custom Offer Sign-On Retention Clause",
            "salary_breakdown": {
                **fields["salary_breakdown"],
                "basic_da": 80000,
                "hra": 40000,
                "special_allowance": 35000,
                "gross_monthly": 155000,
                "employer_pf": 1800,
                "employer_total": 12000,
                "employee_pf": 1800,
                "employee_pt": 200,
                "employee_total": 2000,
                "net_monthly": 153000,
                "ctc_annual": 2004000,
            },
        }
        _fn, edited_pdf, _mime = pdf_maker.generate_offer_letter_pdf(
            app, annex, extra_data=edited_fields
        )
        reader = PdfReader(io.BytesIO(edited_pdf))
        full_text = "\n".join((p.extract_text() or "") for p in reader.pages)
        self.assertIn("Dr. Riya Patel", full_text)
        self.assertIn("12 SG Highway, Ahmedabad", full_text)
        self.assertIn("Principal Manager", full_text)
        self.assertIn("Advisory US Practice", full_text)
        self.assertIn("based in Mumbai", full_text)
        self.assertIn("Flexible hybrid schedule of 40 hours per week.", full_text)
        self.assertIn("9:30 AM", full_text)
        self.assertIn("45 Days", full_text)
        self.assertIn("90 Days", full_text)
        self.assertIn("100,000/-", full_text)
        self.assertIn("Custom Offer Sign-On Retention Clause", full_text)

        # Save Offer v1 -> Resend v2 via OfferDocumentViewSet recalls old sent v1 & dispatches v2
        old_sent_v1 = SimpleNamespace(
            id="offer-v1",
            pk="offer-v1",
            status="sent",
            zoho_document_id="zoho-v1",
            version=1,
            application=app,
            save=MagicMock(),
        )
        draft_v2 = SimpleNamespace(
            id="offer-v2",
            pk="offer-v2",
            status="draft",
            zoho_document_id=None,
            version=2,
            application=app,
            offer_fields=edited_fields,
            notes="v2 revision",
            signed_file=None,
            sent_at=None,
            signed_at=None,
            completed_at=None,
            created_by=hr_user,
            updated_by=hr_user,
            created_at=datetime(2026, 12, 14, 11, 0, 0),
            updated_at=datetime(2026, 12, 14, 11, 0, 0),
            is_latest=True,
            history=[],
            refresh_from_db=MagicMock(),
            save=MagicMock(),
        )
        mock_offer_filter.return_value.exclude.return_value = [old_sent_v1]
        mock_send_offer.return_value = {
            "status": "success",
            "mode": "zoho_pdf",
            "request_id": "zreq-v2",
            "document_id": "zdoc-v2",
            "offer_document_id": "offer-v2",
            "version": 2,
        }

        offer_vs = OfferDocumentViewSet()
        send_v2_req = APIRequestFactory().post(
            "/api/offer-letters/offer-v2/send/",
            {},
            format="json",
        )
        send_v2_req.user = hr_user
        offer_vs.request = send_v2_req
        offer_vs.format_kwarg = None
        offer_vs.get_object = MagicMock(return_value=draft_v2)
        send_v2_resp = offer_vs.send_offer(send_v2_req, pk="offer-v2")

        self.assertEqual(send_v2_resp.status_code, 200)
        mock_recall.assert_called_once_with(old_sent_v1)
        self.assertEqual(old_sent_v1.status, "cancelled")
        mock_send_offer.assert_called_once()
        self.assertEqual(mock_send_offer.call_args.kwargs["offer_doc"], draft_v2)
        self.assertEqual(mock_send_offer.call_args.kwargs["extra_data"]["salutation"], "Dr.")

    @patch("onboarding.serializers.SalaryAnnexure.objects.get_or_create")
    @patch("onboarding.serializers.JobApplication.objects.filter")
    def test_salary_annexure_serializer_ctc_only_never_injects_ctc_monthly(
        self,
        mock_job_filter,
        mock_get_or_create,
    ):
        reconciled = _reconcile_salary_annexure_fields({"ctc_annual": Decimal("1200000")})
        self.assertNotIn("ctc_monthly", reconciled)
        self.assertIn("basic_da", reconciled)
        self.assertIn("gross_monthly", reconciled)
        self.assertIn("net_monthly", reconciled)

        app = SimpleNamespace(
            id="11111111-1111-1111-1111-111111111111",
            job=SimpleNamespace(department=SimpleNamespace(name="Advisory")),
        )
        mock_job_filter.return_value.first.return_value = app
        created_obj = SimpleNamespace(id="annex-ctc-only")
        mock_get_or_create.return_value = (created_obj, True)

        ser = SalaryAnnexureSerializer()
        res = ser.create(
            {
                "candidate_id": app.id,
                "designation": "Analyst",
                "effective_from": date(2026, 12, 1),
                "ctc_annual": Decimal("1200000"),
            }
        )
        self.assertEqual(res, created_obj)
        defaults = mock_get_or_create.call_args.kwargs["defaults"]
        self.assertNotIn("ctc_monthly", defaults)
        self.assertIn("gross_monthly", defaults)
        self.assertIn("net_monthly", defaults)
        self.assertEqual(defaults["grade"], "B")
