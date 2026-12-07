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

    def test_offer_letter_pdf_renders_five_pages_under_xhtml2pdf_fallback(self):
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
        self.assertEqual(len(reader.pages), 5)
        p1_text = reader.pages[0].extract_text() or ""
        p5_text = reader.pages[4].extract_text() or ""
        self.assertIn("pleased to offer you the position", p1_text)
        self.assertIn("Zeelsh sonagara", p1_text)
        self.assertIn("ANNEXURE", p5_text)
        self.assertIn("Net Salary", p5_text)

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
        self.assertEqual(len(PdfReader(io.BytesIO(ol_bytes)).pages), 5)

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
