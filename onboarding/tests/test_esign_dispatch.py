import unittest
from unittest.mock import patch, MagicMock
from django.test import TestCase
from django.utils import timezone
from uuid import uuid4
from datetime import date
from django.core.files.uploadedfile import SimpleUploadedFile

from accounts.models import Company, User
from mrf.models import Department, Designation, MRF
from jobs.models import Job, JobApplication
from onboarding.models import OnboardingForm, DocumentEsignTask
from onboarding.utils.esign_tasks import (
    generate_esign_documents,
    send_documents_for_esign,
    is_bond_applicable,
    required_doc_types,
)
from onboarding.utils.zoho_sign import send_statutory_document_to_zoho


class EsignDispatchTest(TestCase):
    """Test the statutory per-page eSign pipeline with preflight gate, bond_required,
    Offer reversion to final-page only, and HANDBOOK exclusion.
    """

    def setUp(self):
        """Full DB fixture with all preflight fields + bond_required=True."""
        self.company = Company.objects.create(name="Knowcraft Analytics", is_active=True)
        self.hr_user = User.objects.create_user(
            email="hr@knowcraft.in",
            company=self.company,
            role="hr",
            name="HR Test User",
            password="testpass",
        )
        self.dept = Department.objects.create(
            name="Engineering", company=self.company
        )
        self.desig = Designation.objects.create(
            name="Software Engineer",
            department=self.dept,
            company=self.company,
        )
        self.mrf = MRF.objects.create(
            mrf_name="Test MRF for Esign",
            requisition_no="MRF-TEST-001",
            department=self.dept,
            designation=self.desig,
            requested_by=self.hr_user,
            requested_by_name=self.hr_user.name,
            requested_by_designation="HR Manager",
            team="Engineering Team",
            position_department=self.dept,
            no_of_vacancies=1,
            location="Ahmedabad",
            business_justification="Testing esign dispatch pipeline",
            salary_range="5-10 LPA",
            expected_date_of_joining=date(2025, 3, 15),
            experience_range="2-5 years",
            key_responsibility="Key responsibilities for the role",
            required_qualifications="BE/BTech",
            skills_competencies="Python, Django",
            status="approved",
            is_private=True,
            company=self.company,
        )
        self.job = Job.objects.create(
            mrf=self.mrf,
            job_title="Software Engineer",
            department=self.dept,
            designation=self.desig,
            location="Ahmedabad",
            status="open",
            company=self.company,
            key_responsibility="Key responsibilities for the role",
            required_qualifications="BE/BTech",
            experience_range="2-5 years",
            skills_competencies="Python, Django",
            technical_skills="Python, Django, REST",
            salary_range="5-10 LPA",
            job_type="work_from_office",
        )
        resume_content = b"%PDF-1.4 dummy resume content for test"
        resume_file = SimpleUploadedFile(
            "test_resume.pdf", resume_content, content_type="application/pdf"
        )
        self.app = JobApplication.objects.create(
            job=self.job,
            candidate_name="Test Candidate",
            candidate_email="test.candidate@knowcraft.in",
            status="docs_pending",
            joining_date=date(2025, 3, 15),
            bond_required=True,  # exercises is_bond_applicable + BOND in pipeline
            is_active=True,
            resume=resume_file,
            source="direct",
        )
        self.form = OnboardingForm.objects.create(
            job_application=self.app,
            gender="Male",
            permanent_address_aadhar="123 Aadhar Street, Ahmedabad",
            pan_number="ABCDE1234F",
            father_name="Father Name",
            age=28,
            notice_period_probation="1 Month",
            notice_period_confirmation="2 Months",
            first_name="Test",
            last_name="Candidate",
            crafter_id="CRAFT-001",
        )

    @patch("onboarding.utils.esign_tasks.notify_candidate")
    @patch("onboarding.utils.zoho_sign.send_statutory_document_to_zoho")
    def test_generate_esign_documents_with_bond_and_preflight(self, mock_send_stat, mock_notify):
        """Exercises full statutory generation path (incl. BOND), preflight gate passes,
        verifies DocumentEsignTask creation and dispatch calls.
        """
        mock_send_stat.return_value = {
            "status": "success",
            "mode": "zoho_sign_pdf_direct",
            "doc_type": "SA",
            "zoho_request_id": "req_123",
        }

        created = generate_esign_documents(self.app, auto_send_statutory=True)

        self.assertEqual(len(created), 6)  # SA,NDA,ISMS_1,ISMS_2,IT_ASSET,BOND (bond_required=True)
        self.assertTrue(is_bond_applicable(self.app))
        self.assertIn("BOND", required_doc_types(self.app))

        # Verify tasks created with correct states
        tasks = DocumentEsignTask.objects.filter(job_application=self.app)
        self.assertEqual(tasks.count(), 6)
        for task in tasks:
            if task.doc_type in ("SA", "NDA", "BOND", "ISMS_1", "ISMS_2"):
                self.assertIn(task.status, ("sent", "ready"))
                self.assertIsNotNone(task.generated_at)
            else:
                self.assertEqual(task.status, "pending")

        # Verify mocks called for statutory docs
        self.assertGreaterEqual(mock_send_stat.call_count, 4)  # at least the main statutory ones
        mock_notify.assert_called_once()

    @patch("onboarding.utils.esign_tasks.notify_candidate")
    @patch("onboarding.utils.zoho_sign.send_statutory_document_to_zoho")
    def test_send_documents_for_esign_idempotent(self, mock_send_stat, mock_notify):
        """Idempotency: already-sent docs are skipped; pending statutory trigger dispatch."""
        mock_send_stat.return_value = {"status": "success", "doc_type": "NDA"}

        # Pre-create some tasks
        DocumentEsignTask.objects.create(
            job_application=self.app,
            doc_type="NDA",
            status="sent",
            zoho_request_id="req_nda",
        )
        DocumentEsignTask.objects.create(
            job_application=self.app,
            doc_type="BOND",
            status="pending",
        )

        send_documents_for_esign(self.app)

        # Only pending ones should trigger dispatch
        self.assertEqual(mock_send_stat.call_count, 1)  # only BOND
        tasks = list(DocumentEsignTask.objects.filter(job_application=self.app))
        sent_count = sum(1 for t in tasks if t.status == "sent")
        self.assertGreaterEqual(sent_count, 1)

    def test_preflight_missing_blocks_statutory(self):
        """Missing preflight fields -> ready_fallback + HR task created, no Zoho dispatch."""
        self.form.gender = None
        self.form.save()

        with patch("onboarding.utils.zoho_sign.send_statutory_document_to_zoho") as mock_send:
            mock_send.return_value = {"status": "ready_fallback", "mode": "preflight_missing"}
            created = generate_esign_documents(self.app, auto_send_statutory=True)

        # Should still create tasks but not dispatch to Zoho
        statutory_tasks = DocumentEsignTask.objects.filter(
            job_application=self.app, doc_type__in=["SA", "NDA", "BOND"]
        )
        self.assertTrue(statutory_tasks.exists())
        for t in statutory_tasks:
            self.assertEqual(t.status, "pending")

        mock_send.assert_not_called()  # preflight gate prevents call in some paths

    def test_hanbook_excluded_from_statutory_pipeline(self):
        """HANDBOOK is explicitly excluded from STATUTORY_DIRECT_DOC_TYPES and auto-dispatch."""
        from onboarding.utils.zoho_sign import STATUTORY_DIRECT_DOC_TYPES
        self.assertNotIn("HANDBOOK", STATUTORY_DIRECT_DOC_TYPES)

        task = DocumentEsignTask.objects.create(
            job_application=self.app,
            doc_type="HANDBOOK",
            status="pending",
        )
        send_documents_for_esign(self.app)  # should not auto-dispatch HANDBOOK
        task.refresh_from_db()
        self.assertEqual(task.status, "pending")  # remains pending for manual upload


if __name__ == "__main__":
    unittest.main()
