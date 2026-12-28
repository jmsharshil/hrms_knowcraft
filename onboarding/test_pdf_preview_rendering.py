import io
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase
from pypdf import PdfReader
from rest_framework.test import APIRequestFactory

from onboarding.utils import pdf_maker
from onboarding.views import (
    DownloadApprovalNoteAPIView,
    PreviewOfferLetterV2PDFAPI,
    PreviewSalaryAnnexureV2PDFAPI,
)


def _sample_candidate_and_annexure():
    job = SimpleNamespace(
        job_title="Advanced Analyst",
        designation=SimpleNamespace(name="Advanced Analyst"),
        department=SimpleNamespace(name="Valuation & Advisory"),
        mrf=SimpleNamespace(
            location="Ahmedabad",
            designation=SimpleNamespace(name="Advanced Analyst"),
            department=SimpleNamespace(name="Valuation & Advisory"),
        ),
    )
    candidate = SimpleNamespace(
        id="cand-1",
        candidate_name="Zeelsh sonagara & Co <Test>",
        candidate_email="zeelsh@example.com",
        location="Ahmedabad, Gujarat",
        joining_date=date(2026, 12, 15),
        experience_years="3 years",
        job=job,
        onboarding_form=None,
        interview_feedbacks=SimpleNamespace(all=lambda: []),
    )
    components = []
    annexure = SimpleNamespace(
        designation="Advanced Analyst",
        basic_da=Decimal("100000.00"),
        basket_allowances=Decimal("5000.00"),
        hra=Decimal("5000.00"),
        medical_allowance=Decimal("0.00"),
        leave_travel_allowance=Decimal("5000.00"),
        telephone_internet_allowance=Decimal("5000.00"),
        books_periodicals=Decimal("5000.00"),
        uniform_allowance=Decimal("0.00"),
        driver_salary=Decimal("0.00"),
        car_maintenance=Decimal("0.00"),
        meals_allowance=Decimal("5000.00"),
        special_allowance=Decimal("0.00"),
        children_education_allowance=Decimal("5000.00"),
        conveyance_allowance=Decimal("5000.00"),
        gross_monthly=Decimal("165000.00"),
        employer_pf=Decimal("5000.00"),
        employer_esic=Decimal("5000.00"),
        employer_gratuity=Decimal("5000.00"),
        employer_insurance=Decimal("5000.00"),
        employer_variable_component=Decimal("5000.00"),
        employer_total=Decimal("25000.00"),
        employee_pt=Decimal("200.00"),
        employee_pf=Decimal("1800.00"),
        employee_esic=Decimal("0.00"),
        employee_total=Decimal("2000.00"),
        net_monthly=Decimal("163000.00"),
        ctc_monthly=Decimal("190000.00"),
        ctc_annual=Decimal("2280000.00"),
        components=SimpleNamespace(all=lambda: components),
        job_application=candidate,
    )
    return candidate, annexure


class PDFPreviewRenderingTests(SimpleTestCase):
    def test_salary_annexure_pdf_renders_cleanly_under_xhtml2pdf_fallback(self):
        candidate, annexure = _sample_candidate_and_annexure()

        with patch.object(
            pdf_maker,
            "html_to_pdf_modern",
            side_effect=lambda html: pdf_maker.html_to_pdf(html),
        ):
            filename, pdf_bytes, mime = pdf_maker.generate_salary_annexure_pdf(annexure)

        self.assertEqual(mime, "application/pdf")
        self.assertTrue(filename.endswith(".pdf"))
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))

        reader = PdfReader(io.BytesIO(pdf_bytes))
        self.assertEqual(len(reader.pages), 3)
        full_text = "\n".join(page.extract_text() or "" for page in reader.pages)
        self.assertIn("Compensation & Benefits Statement", full_text)
        self.assertIn("FLEXIBLE BENEFIT PLAN", full_text)
        self.assertIn("Zeelsh sonagara", full_text)

    def test_offer_letter_pdf_renders_six_pages_under_xhtml2pdf_fallback(self):
        candidate, annexure = _sample_candidate_and_annexure()

        with patch("weasyprint.HTML", side_effect=OSError("libgobject missing")):
            filename, pdf_bytes, mime = pdf_maker.generate_offer_letter_pdf(
                candidate,
                annexure,
                branch_address="14th Floor, 1410, West Wing, Venus Stratum, Ahmedabad, Gujarat, 380015, India",
            )

        self.assertEqual(mime, "application/pdf")
        self.assertTrue(filename.endswith(".pdf"))
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))

        reader = PdfReader(io.BytesIO(pdf_bytes))
        self.assertEqual(len(reader.pages), 6)
        p1_text = reader.pages[0].extract_text() or ""
        p2_text = reader.pages[1].extract_text() or ""
        p3_text = reader.pages[2].extract_text() or ""
        p4_text = reader.pages[3].extract_text() or ""
        p5_text = reader.pages[4].extract_text() or ""
        p6_text = reader.pages[5].extract_text() or ""
        self.assertIn("pleased to offer you the position", p1_text)
        self.assertIn("Zeelsh sonagara", p1_text)
        self.assertIn("Accepted and agreed to by:", p2_text)
        self.assertIn("Annexure A", p3_text)
        self.assertIn("JOINING FORMALITIES", p3_text)
        self.assertIn("Annexure B", p4_text)
        self.assertIn("Registered Office Address", p4_text)
        self.assertIn("ANNEXURE - C", p5_text)
        self.assertIn("Total Cost to the Company", p5_text)
        self.assertIn("FLEXIBLE BENEFIT PLAN", p6_text)

    def test_offer_letter_general_and_us_accounts_variants_and_zoho_rects(self):
        from onboarding.utils import zoho_sign

        cand_general, annex = _sample_candidate_and_annexure()
        cand_general.candidate_name = "Archit Jindal"
        cand_general.gender = "Male"
        _, gen_bytes, _ = pdf_maker.generate_offer_letter_pdf(cand_general, annex, for_esign=True)
        gen_reader = PdfReader(io.BytesIO(gen_bytes))
        self.assertEqual(len(gen_reader.pages), 6)
        gen_p1 = gen_reader.pages[0].extract_text() or ""
        gen_p4 = gen_reader.pages[3].extract_text() or ""
        gen_p5 = gen_reader.pages[4].extract_text() or ""
        self.assertIn("Mr. Archit Jindal", gen_p1)
        self.assertIn("3 (three) months", gen_p1)
        self.assertIn("report to the Company", gen_p1)
        self.assertIn("3 months", gen_p4)
        self.assertNotIn("Joining Bonus", gen_p5)
        self.assertNotIn("<<", gen_p5)
        gen_rects = zoho_sign._extract_offer_signature_field_rects(gen_bytes)
        self.assertEqual(gen_rects["page_no"], 1)

        cand_us, _ = _sample_candidate_and_annexure()
        cand_us.candidate_name = "Priya Shah"
        cand_us.gender = "Female"
        cand_us.job.department = SimpleNamespace(name="US Accounts")
        cand_us.job.mrf.department = SimpleNamespace(name="US Accounts")
        _, us_bytes, _ = pdf_maker.generate_offer_letter_pdf(
            cand_us, annex, for_esign=True, extra_data={"joining_bonus": 50000}
        )
        us_reader = PdfReader(io.BytesIO(us_bytes))
        self.assertEqual(len(us_reader.pages), 6)
        us_p1 = us_reader.pages[0].extract_text() or ""
        us_p4 = us_reader.pages[3].extract_text() or ""
        us_p5 = us_reader.pages[4].extract_text() or ""
        self.assertIn("Ms. Priya Shah", us_p1)
        self.assertIn("6 (six) months", us_p1)
        self.assertIn("shifts extending up to 1:00 AM (IST)", us_p1)
        self.assertIn("9.5 hours per day", us_p1)
        self.assertIn("6 months", us_p4)
        self.assertIn("Joining Bonus:", us_p5)
        self.assertIn("Rs. 50,000/-", us_p5)
        us_rects = zoho_sign._extract_offer_signature_field_rects(us_bytes)
        self.assertEqual(us_rects["page_no"], 1)

    def test_salary_annexure_and_offer_letter_render_natively_when_weasyprint_available(self):
        candidate, annexure = _sample_candidate_and_annexure()
        branch = "14th Floor, 1410, West Wing, Venus Stratum, Ahmedabad, Gujarat, 380015, India"

        _, sa_bytes, _ = pdf_maker.generate_salary_annexure_pdf(annexure)
        self.assertTrue(sa_bytes.startswith(b"%PDF-"))
        self.assertEqual(len(PdfReader(io.BytesIO(sa_bytes)).pages), 3)

        _, ol_bytes, _ = pdf_maker.generate_offer_letter_pdf(
            candidate, annexure, branch_address=branch
        )
        self.assertTrue(ol_bytes.startswith(b"%PDF-"))
        self.assertEqual(len(PdfReader(io.BytesIO(ol_bytes)).pages), 6)

    @patch("requests.get", side_effect=OSError("offline"))
    def test_approval_note_pdf_renders_and_escapes_html(self, _mock_req):
        candidate, _ = _sample_candidate_and_annexure()
        note = SimpleNamespace(
            id="note-1",
            candidate=candidate,
            manager=SimpleNamespace(name="HOD Manager"),
            created_by=SimpleNamespace(name="HR Lead"),
            created_at=datetime(2026, 12, 5, 14, 30),
            status="approval_pending",
            get_status_display=lambda: "Pending Approval",
            approved_by=None,
            approved_at=None,
            rejected_at=None,
            payload={
                "candidate_name": "Zeelsh sonagara & Co <Test>",
                "designation": "Advanced Analyst",
                "offered_ctc": "22,80,000",
                "job_title": "Valuation Analyst",
                "mrf": "MRF-001",
                "source": "Direct",
                "office_location": "Ahmedabad",
                "hiring_type": "New",
                "hr_round_interviewer": "Interviewer A",
                "hr_round_score": "4.5/5",
                "remarks": "Strong <script>technical</script> evaluation & attitude",
            },
        )

        filename, pdf_bytes, mime = pdf_maker.generate_approval_note_pdf(note)

        self.assertEqual(mime, "application/pdf")
        self.assertTrue(filename.endswith(".pdf"))
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
        reader = PdfReader(io.BytesIO(pdf_bytes))
        self.assertGreaterEqual(len(reader.pages), 1)
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
        self.assertIn("Zeelsh sonagara", text)
        self.assertIn("Advanced Analyst", text)
        self.assertIn("Valuation & Advisory", text)

    @patch("onboarding.utils.pdf_maker.generate_offer_letter_pdf")
    @patch("onboarding.utils.pdf_maker.generate_salary_annexure_pdf")
    @patch("onboarding.views.get_object_or_404")
    def test_preview_endpoints_return_inline_pdf_with_query_params(
        self,
        mock_get_obj,
        mock_gen_sa,
        mock_gen_ol,
    ):
        candidate, annexure = _sample_candidate_and_annexure()
        candidate.salary_annexure = annexure
        mock_get_obj.return_value = candidate
        mock_gen_sa.return_value = ("sa.pdf", b"%PDF-1.4 sa", "application/pdf")
        mock_gen_ol.return_value = ("ol.pdf", b"%PDF-1.4 ol", "application/pdf")

        factory = APIRequestFactory()
        sa_resp = PreviewSalaryAnnexureV2PDFAPI.as_view()(
            factory.get("/api/onboarding/v2/cand-1/salary-annexure/preview/"),
            id="cand-1",
        )
        self.assertEqual(sa_resp.status_code, 200)
        self.assertEqual(sa_resp["Content-Disposition"], 'inline; filename="sa.pdf"')

        ol_resp = PreviewOfferLetterV2PDFAPI.as_view()(
            factory.get("/api/onboarding/v2/cand-1/offer-letter/preview/?joining_date=2026-12-20&branch_address=Mumbai"),
            id="cand-1",
        )
        self.assertEqual(ol_resp.status_code, 200)
        self.assertEqual(ol_resp["Content-Disposition"], 'inline; filename="ol.pdf"')
        mock_gen_ol.assert_called_once_with(
            candidate,
            annexure,
            reconfirmed_joining_date="2026-12-20",
            branch_address="Mumbai",
        )

    @patch("onboarding.utils.pdf_maker.generate_approval_note_pdf")
    @patch("onboarding.views.get_object_or_404")
    def test_download_approval_note_supports_inline_and_attachment(
        self,
        mock_get_obj,
        mock_gen_note,
    ):
        mock_get_obj.return_value = SimpleNamespace(id="note-1")
        mock_gen_note.return_value = ("approval_note.pdf", b"%PDF-1.4 note", "application/pdf")
        factory = APIRequestFactory()

        resp_attach = DownloadApprovalNoteAPIView.as_view()(
            factory.get("/api/onboarding/approval-note/note-1/download/"),
            id="note-1",
        )
        self.assertEqual(resp_attach["Content-Disposition"], 'attachment; filename="approval_note.pdf"')

        resp_inline = DownloadApprovalNoteAPIView.as_view()(
            factory.get("/api/onboarding/approval-note/note-1/download/?inline=1"),
            id="note-1",
        )
        self.assertEqual(resp_inline["Content-Disposition"], 'inline; filename="approval_note.pdf"')

    def test_resolve_offer_template_id_and_prefill_annexure_c_totals(self):
        from onboarding.utils import zoho_sign

        cand_gen, annex = _sample_candidate_and_annexure()
        self.assertEqual(zoho_sign.resolve_offer_template_id(cand_gen), "1890000002163380")

        cand_us, _ = _sample_candidate_and_annexure()
        cand_us.job.department = SimpleNamespace(name="US Accounts")
        self.assertEqual(zoho_sign.resolve_offer_template_id(cand_us), "1890000002164142")

        prefill = zoho_sign.build_offer_letter_v2_prefill(cand_us, annex)["field_text_data"]
        self.assertEqual(prefill["ProbationPeriod"], "6 months")
        self.assertEqual(prefill["ProbationWords"], "6 (six) months")
        for key in (
            "EmployerStatTotal",
            "EmployerStatTotal_Annual",
            "TotalFixedMonthly",
            "TotalFixedAnnual",
            "VariableBenefitsTotal",
            "VariableBenefitsTotal_Annual",
            "SelfEducationAllowance",
            "SelfEducationAllowance_Annual",
            "TotalFBP",
            "TotalFBP_Annual",
        ):
            self.assertIn(key, prefill)

    def test_customizable_annexure_notes_render_across_salary_annexure_and_offer_pdfs(self):
        from onboarding.serializers import SalaryAnnexureSerializer
        from onboarding.utils import pdf_maker, zoho_sign

        cand, annex = _sample_candidate_and_annexure()
        annex.notes = "Additional candidate relocation allowance applies."
        annex.custom_annexure_notes = {
            "main_notes": [
                "Custom gratuity note <Policy & Terms>",
                "Custom variable pay schedule ends June 30, 2027.",
            ],
            "fbp_notes": [
                "Custom FBP reimbursement rule per Finance Team.",
            ],
        }

        _sa_name, sa_pdf, _sa_mime = pdf_maker.generate_salary_annexure_pdf(annex)
        sa_reader = PdfReader(io.BytesIO(sa_pdf))
        sa_text = "\n".join((page.extract_text() or "") for page in sa_reader.pages)
        self.assertIn("Custom gratuity note <Policy & Terms>", sa_text)
        self.assertIn("Custom variable pay schedule ends June 30, 2027.", sa_text)
        self.assertIn("Additional candidate relocation allowance applies.", sa_text)
        self.assertIn("Custom FBP reimbursement rule per Finance Team.", sa_text)
        self.assertNotIn("The retention benefits will be provided", sa_text)

        _ol_name, ol_pdf, _ol_mime = pdf_maker.generate_offer_letter_pdf(cand, annex)
        ol_reader = PdfReader(io.BytesIO(ol_pdf))
        p5_text = ol_reader.pages[4].extract_text() or ""
        p6_text = ol_reader.pages[5].extract_text() or ""
        self.assertIn("Custom gratuity note <Policy & Terms>", p5_text)
        self.assertIn("Custom variable pay schedule ends June 30, 2027.", p5_text)
        self.assertIn("Additional candidate relocation allowance applies.", p5_text)
        self.assertNotIn("Group Medical Insurance", p5_text)
        self.assertIn("Custom FBP reimbursement rule per Finance Team.", p6_text)

        # Runtime override via query/dispatch extra_data takes precedence without modifying model
        _ol2_name, ol_override_pdf, _ol2_mime = pdf_maker.generate_offer_letter_pdf(
            cand,
            annex,
            extra_data={
                "main_notes": [
                    "Custom insurance eligibility: coverage starts Day 1.",
                    "Benefits are as follows:",
                ],
                "joining_bonus": 25000,
            },
        )
        ol2_reader = PdfReader(io.BytesIO(ol_override_pdf))
        p5_override = ol2_reader.pages[4].extract_text() or ""
        self.assertIn("Custom insurance eligibility: coverage starts Day 1.", p5_override)
        self.assertIn("Group Medical Insurance", p5_override)
        self.assertIn("25,000/-", p5_override)

        # Serializer validation & Zoho prefill Notes summary
        ser = SalaryAnnexureSerializer()
        self.assertEqual(
            ser.validate_custom_annexure_notes({"annexure_notes": ["One", "Two"], "fbp": ["FBP1"]}),
            {"main_notes": ["One", "Two"], "fbp_notes": ["FBP1"]},
        )
        reconciled = SalaryAnnexureSerializer().validate({"notes": "Non-numeric note text"})
        self.assertEqual(reconciled["notes"], "Non-numeric note text")
        self.assertIn("Custom gratuity note", zoho_sign.build_offer_letter_v2_prefill(cand, annex)["field_text_data"]["Notes"])
        self.assertIn("Custom gratuity note", zoho_sign.build_salary_annexure_v2_prefill(cand, annex)["field_text_data"]["Notes"])

    def test_salary_annexure_notes_viewset_and_preview_query_override(self):
        from onboarding.utils import pdf_maker
        from onboarding.views import PreviewSalaryAnnexureV2PDFAPI, SalaryAnnexureViewSet

        view_defaults = SalaryAnnexureViewSet.as_view({"get": "default_notes"})
        factory = APIRequestFactory()
        req = factory.get("/api/onboarding/salary-annexures/default-notes/")
        req.user = SimpleNamespace(is_authenticated=True, role="hr")
        from rest_framework.test import force_authenticate
        force_authenticate(req, user=req.user)
        resp = view_defaults(req)
        self.assertEqual(resp.status_code, 200)
        self.assertIn("salary_annexure", resp.data)
        self.assertIn("offer", resp.data)
        self.assertEqual(len(resp.data["offer"]["main_notes"]), 8)

        cand, annex = _sample_candidate_and_annexure()
        annex.id = "annex-1"
        annex.pk = "annex-1"
        annex.effective_from = date(2026, 12, 15)
        annex.status = "draft"
        annex.revision_count = 0
        annex.notes = ""
        annex.custom_annexure_notes = None
        annex.created_at = datetime(2026, 12, 14, 10, 0, 0)
        annex.updated_at = datetime(2026, 12, 14, 10, 0, 0)
        annex.job_application = SimpleNamespace(pk="cand-1")
        annex.components = []
        view_notes = SalaryAnnexureViewSet.as_view({"get": "customize_notes", "patch": "customize_notes"})
        with patch.object(SalaryAnnexureViewSet, "get_object", return_value=annex), \
             patch("onboarding.views.log_salary_annexure_history"), \
             patch.object(annex, "save", create=True) as mock_save:
            patch_req = factory.patch(
                "/api/onboarding/salary-annexures/annex-1/notes/",
                {"main_notes": ["Patched note 1"], "notes": "Extra line"},
                format="json",
            )
            force_authenticate(patch_req, user=req.user)
            patch_resp = view_notes(patch_req, pk="annex-1")
            self.assertEqual(patch_resp.status_code, 200)
            mock_save.assert_called_once()
            self.assertEqual(annex.custom_annexure_notes, {"main_notes": ["Patched note 1"]})
            self.assertEqual(annex.notes, "Extra line")

            # Preview query params forward notes override cleanly
            with patch("onboarding.views.get_object_or_404", return_value=cand), \
                 patch("onboarding.utils.pdf_maker.generate_salary_annexure_pdf", wraps=pdf_maker.generate_salary_annexure_pdf) as spy_sa:
                cand.salary_annexure = annex
                prev_req = factory.get("/api/onboarding/application/cand-1/salary-annexure/preview/?notes=Query+preview+note")
                prev_resp = PreviewSalaryAnnexureV2PDFAPI.as_view()(prev_req, id="cand-1")
                self.assertEqual(prev_resp.status_code, 200)
                spy_sa.assert_called_once()
                self.assertEqual(spy_sa.call_args.kwargs.get("extra_data", {}).get("notes"), "Query preview note")

    def test_onboarding_journey_day90_milestone_label(self):
        from onboarding.views import OnboardingJourneyAPI

        cand, _annex = _sample_candidate_and_annexure()
        cand.pk = "cand-1"
        cand.work_email = "zeelsh@knowcraft.in"
        cand.candidate_phone = "9999999999"
        cand.status = "joined"
        cand.is_escalated = False
        cand.it_ticket_ref = "ME-123"
        cand.it_ticket_closed = True
        cand.emp_account_active = True
        cand.is_undertaking_signoff_completed = True
        cand.hod_name = "Dr. Smith"
        cand.hod_email = "smith@knowcraft.in"
        cand.reporting_manager_name = "Jane Doe"
        cand.reporting_manager_email = "jane@knowcraft.in"
        cand.team_manager_name = ""
        cand.team_manager_email = ""
        cand.technical_buddy_name = ""
        cand.technical_buddy_email = ""
        cand.cultural_buddy_name = ""
        cand.cultural_buddy_email = ""
        cand.is_doj_minus_15_triggered = True
        cand.is_doj_minus_7_triggered = True
        cand.is_doj_minus_2_triggered = True
        cand.is_doj_0_triggered = True
        cand.is_joining_day_manager_email_sent = True
        cand.is_doj_7_triggered = True
        cand.is_d30_survey_sent = True
        cand.is_satisfaction_survey_filled = True
        cand.is_d90_survey_sent = True
        cand.is_d90_survey_filled = True
        cand.job.department = SimpleNamespace(name="Valuation & Advisory")
        cand.job.designation = SimpleNamespace(name="Advanced Analyst")
        cand.job.mrf = SimpleNamespace(
            id="mrf-1",
            requisition_no="MRF-1",
            mrf_name="Valuation MRF",
            designation=SimpleNamespace(name="Advanced Analyst"),
            department=SimpleNamespace(name="Valuation & Advisory"),
            position_department=SimpleNamespace(name="Valuation & Advisory"),
            team="",
            location="Ahmedabad",
            job_type="work_from_office",
            no_of_vacancies=1,
            experience_range="2-4 years",
            salary_range="10-20 LPA",
            status="approved",
            priority="medium",
            requested_by_name="HR",
            requested_by_designation="HR Manager",
            date_of_request=date(2026, 11, 1),
            expected_date_of_joining=date(2026, 12, 15),
        )

        class _EmptyQuerySet(list):
            def filter(self, *a, **kw):
                return self

            def exclude(self, *a, **kw):
                return self

            def prefetch_related(self, *a, **kw):
                return self

            def order_by(self, *a, **kw):
                return self

            def first(self):
                return None

            def exists(self):
                return False

        empty_qs = _EmptyQuerySet()
        factory = APIRequestFactory()
        req = factory.get("/api/onboarding/application/cand-1/journey/")
        with patch("onboarding.views.get_object_or_404", return_value=cand), \
             patch("onboarding.models.OnboardingCall.objects", empty_qs), \
             patch("onboarding.models.SurveyResponse.objects", empty_qs), \
             patch("onboarding.models.OnboardingTaskList.objects", empty_qs), \
             patch("onboarding.models.DocumentEsignTask.objects", empty_qs), \
             patch("onboarding.models.OnboardingForm.objects", empty_qs):
            resp = OnboardingJourneyAPI.as_view()(req, id="cand-1")

        self.assertEqual(resp.status_code, 200)
        milestones = {m["key"]: m for m in resp.data["milestones"]}
        self.assertEqual(milestones["it_ticket_closed"]["label"], "Day +90 — Onboarding Process Completed")
