from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIRequestFactory

from onboarding.views import SalaryAnnexureViewSet, UpdatestatusAPI, evaluate_documents
from onboarding.utils.stage_transition_rules import validate_transition
from onboarding.utils.zoho_sign import (
    ZohoSignDispatchError,
    _build_template_actions,
    build_offer_letter_v2_prefill,
    build_salary_annexure_v2_prefill,
    send_offer_letter_v2_zoho,
)


class AnnexureApprovalOfferDispatchTests(SimpleTestCase):
    def setUp(self):
        self.app = SimpleNamespace(
            id="application-id",
            status="salary_annexure_review",
        )
        self.annexure = SimpleNamespace(
            id="annexure-id",
            status="sent",
            reviewed_by=None,
            job_application=self.app,
            save=Mock(),
        )
        self.request = APIRequestFactory().post(
            "/api/salary-annexures/annexure-id/approve/",
            {},
            format="json",
        )
        self.request.user = SimpleNamespace(id="reviewer-id")
        self.view = SalaryAnnexureViewSet()
        self.view.request = self.request
        self.view.get_object = Mock(return_value=self.annexure)

    @patch("onboarding.utils.zoho_sign.send_offer_letter_v2_zoho")
    @patch("onboarding.views.log_salary_annexure_history")
    @patch("onboarding.views.automation_engine", return_value=(True, None))
    @patch("onboarding.views.OfferDocument.objects.filter")
    def test_approval_dispatches_offer_to_zoho(
        self,
        mock_offer_filter,
        mock_transition,
        mock_log_history,
        mock_send_offer,
    ):
        mock_offer_filter.return_value.order_by.return_value.first.return_value = None
        mock_send_offer.return_value = {
            "status": "success",
            "mode": "zoho_template",
        }

        response = self.view.approve(self.request, pk="annexure-id")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.annexure.status, "approved")
        mock_transition.assert_called_once_with(
            self.app,
            "salary_annexure_review",
            "approved_annexure",
        )
        mock_log_history.assert_called_once()
        mock_send_offer.assert_called_once_with(self.app, zoho_only=True)

    @patch("onboarding.utils.zoho_sign.send_offer_letter_v2_zoho")
    @patch("onboarding.views.log_salary_annexure_history")
    @patch("onboarding.views.automation_engine", return_value=(False, "Invalid transition"))
    @patch("onboarding.views.OfferDocument.objects.filter")
    def test_failed_approval_transition_does_not_dispatch_offer(
        self,
        mock_offer_filter,
        mock_transition,
        mock_log_history,
        mock_send_offer,
    ):
        response = self.view.approve(self.request, pk="annexure-id")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.annexure.status, "sent")
        mock_log_history.assert_not_called()
        mock_send_offer.assert_not_called()

    @patch("onboarding.utils.zoho_sign.send_offer_letter_v2_zoho")
    @patch("onboarding.views.log_salary_annexure_history")
    @patch("onboarding.views.OfferDocument.objects.filter")
    def test_approved_annexure_retries_failed_zoho_dispatch(
        self,
        mock_offer_filter,
        mock_log_history,
        mock_send_offer,
    ):
        self.annexure.status = "approved"
        self.app.status = "approved_annexure"
        mock_offer_filter.return_value.order_by.return_value.first.return_value = None
        mock_send_offer.side_effect = ZohoSignDispatchError("Zoho unavailable")

        response = self.view.approve(self.request, pk="annexure-id")

        self.assertEqual(response.status_code, 502)
        self.assertTrue(response.data["annexure_approved"])
        mock_log_history.assert_not_called()
        mock_send_offer.assert_called_once_with(self.app, zoho_only=True)

    @patch("onboarding.utils.zoho_sign.send_offer_letter_v2_zoho")
    @patch("onboarding.views.OfferDocument.objects.filter")
    def test_existing_zoho_offer_is_not_resent(
        self,
        mock_offer_filter,
        mock_send_offer,
    ):
        self.annexure.status = "approved"
        existing_offer = SimpleNamespace(
            id="offer-id",
            zoho_document_id="zoho-document-id",
        )
        mock_offer_filter.return_value.order_by.return_value.first.return_value = existing_offer

        response = self.view.approve(self.request, pk="annexure-id")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["result"]["already_sent"])
        mock_send_offer.assert_not_called()

    @override_settings(ZOHO_OFFER_LETTER_TEMPLATE_ID=None)
    @patch("onboarding.utils.pdf_maker.generate_offer_letter_pdf")
    def test_zoho_only_mode_does_not_fall_back_to_local_pdf(self, mock_generate_pdf):
        candidate = SimpleNamespace(
            candidate_name="Test Candidate",
            candidate_email="candidate@example.com",
        )

        with self.assertRaises(ZohoSignDispatchError):
            send_offer_letter_v2_zoho(candidate, zoho_only=True)

        mock_generate_pdf.assert_not_called()

    @patch("onboarding.utils.zoho_sign.send_offer_letter_v2_zoho")
    @patch("onboarding.views.OfferDocument.objects.filter")
    def test_declined_or_blank_zoho_offer_is_resent(
        self,
        mock_offer_filter,
        mock_send_offer,
    ):
        self.annexure.status = "approved"
        mock_send_offer.return_value = {"status": "success", "mode": "zoho_template"}

        for stale_offer in (
            SimpleNamespace(id="o-1", zoho_document_id="zoho-old", status="declined"),
            SimpleNamespace(id="o-2", zoho_document_id="zoho-exp", status="expired"),
            SimpleNamespace(id="o-3", zoho_document_id="", status="sent"),
        ):
            with self.subTest(stale_offer=stale_offer):
                mock_send_offer.reset_mock()
                mock_offer_filter.return_value.order_by.return_value.first.return_value = stale_offer

                response = self.view.approve(self.request, pk="annexure-id")

                self.assertEqual(response.status_code, 200)
                mock_send_offer.assert_called_once_with(self.app, zoho_only=True)

    @patch("onboarding.utils.zoho_sign.send_offer_letter_v2_zoho")
    @patch("onboarding.views.OfferDocument.objects.filter")
    def test_stale_offer_older_than_revised_annexure_is_resent(
        self,
        mock_offer_filter,
        mock_send_offer,
    ):
        now = timezone.now()
        self.annexure.status = "approved"
        self.annexure.updated_at = now
        mock_offer_filter.return_value.order_by.return_value.first.return_value = SimpleNamespace(
            id="old-offer-id",
            zoho_document_id="old-zoho-id",
            status="sent",
            sent_at=now - timedelta(days=5),
        )
        mock_send_offer.return_value = {"status": "success", "mode": "zoho_template"}

        response = self.view.approve(self.request, pk="annexure-id")

        self.assertEqual(response.status_code, 200)
        mock_send_offer.assert_called_once_with(self.app, zoho_only=True)

    @patch("onboarding.utils.zoho_sign.send_offer_letter_v2_zoho")
    @patch("onboarding.views.log_salary_annexure_history")
    @patch("onboarding.views.automation_engine")
    @patch("onboarding.views.OfferDocument.objects.filter")
    def test_approve_succeeds_when_app_already_in_approved_annexure_stage(
        self,
        mock_offer_filter,
        mock_transition,
        mock_log_history,
        mock_send_offer,
    ):
        self.app.status = "approved_annexure"
        mock_offer_filter.return_value.order_by.return_value.first.return_value = None
        mock_send_offer.return_value = {"status": "success", "mode": "zoho_template"}

        response = self.view.approve(self.request, pk="annexure-id")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.annexure.status, "approved")
        mock_transition.assert_not_called()
        mock_log_history.assert_called_once()
        mock_send_offer.assert_called_once_with(self.app, zoho_only=True)

    @patch("onboarding.utils.zoho_sign.send_offer_letter_v2_zoho")
    @patch("onboarding.views.OfferDocument.objects.filter")
    @patch("onboarding.views.log_salary_annexure_history")
    @patch("onboarding.views.automation_engine")
    @patch("onboarding.views.JobApplication.objects.get")
    def test_updatestatus_approved_annexure_approves_annexure_and_sends_offer(
        self,
        mock_get_app,
        mock_transition,
        mock_log_history,
        mock_offer_filter,
        mock_send_offer,
    ):
        annexure = SimpleNamespace(
            status="sent",
            reviewed_by=None,
            save=Mock(),
        )
        app = SimpleNamespace(
            id="app-1",
            candidate_name="Zeelsh sonagara",
            status="salary_annexure_review",
            salary_annexure=annexure,
            save=Mock(),
        )
        mock_get_app.return_value = app
        mock_offer_filter.return_value.order_by.return_value.first.return_value = None
        mock_send_offer.return_value = {"status": "success", "mode": "zoho_template"}

        def advance_stage(target_app, _old, new):
            target_app.status = new
            return True, None

        mock_transition.side_effect = advance_stage

        request = APIRequestFactory().post(
            "/api/applications/app-1/status/",
            {"status": "approved_annexure"},
            format="json",
        )
        request.user = SimpleNamespace(id="hr-1", is_authenticated=True)

        response = UpdatestatusAPI.as_view()(request, id="app-1")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(annexure.status, "approved")
        self.assertTrue(response.data["offer_sent"])
        mock_log_history.assert_called_once()
        mock_send_offer.assert_called_once_with(app, zoho_only=True)

    @patch("onboarding.utils.zoho_sign.send_offer_letter_v2_zoho", side_effect=ZohoSignDispatchError("Zoho down"))
    @patch("onboarding.views.OfferDocument.objects.filter")
    @patch("onboarding.views.log_salary_annexure_history")
    @patch("onboarding.views.automation_engine", return_value=(True, None))
    @patch("onboarding.views.JobApplication.objects.get")
    def test_updatestatus_approved_annexure_keeps_200_if_zoho_fails(
        self,
        mock_get_app,
        _mock_transition,
        _mock_log_history,
        mock_offer_filter,
        _mock_send_offer,
    ):
        annexure = SimpleNamespace(status="sent", reviewed_by=None, save=Mock())
        app = SimpleNamespace(
            id="app-1b",
            candidate_name="Zeelsh sonagara",
            status="approved_annexure",
            salary_annexure=annexure,
            save=Mock(),
        )
        mock_get_app.return_value = app
        mock_offer_filter.return_value.order_by.return_value.first.return_value = None

        request = APIRequestFactory().post(
            "/api/applications/app-1b/status/",
            {"status": "approved_annexure"},
            format="json",
        )
        request.user = SimpleNamespace(id="hr-1", is_authenticated=True)

        response = UpdatestatusAPI.as_view()(request, id="app-1b")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["annexure_approved"])
        self.assertFalse(response.data["offer_sent"])
        self.assertIn("Zoho down", response.data["offer_dispatch_error"])

    @patch("onboarding.utils.zoho_sign.send_offer_letter_v2_zoho")
    @patch("onboarding.views.OfferDocument.objects.filter")
    @patch("onboarding.views.log_salary_annexure_history")
    @patch("onboarding.views.automation_engine", return_value=(True, None))
    def test_evaluate_documents_approved_annexure_sends_offer(
        self,
        mock_transition,
        mock_log_history,
        mock_offer_filter,
        mock_send_offer,
    ):
        annexure = SimpleNamespace(status="sent", save=Mock())
        docs = SimpleNamespace(joining_docs_status="approved", save=Mock())
        app = SimpleNamespace(
            id="app-2",
            status="salary_annexure_review",
            salary_annexure=annexure,
            documents=docs,
        )
        mock_offer_filter.return_value.order_by.return_value.first.return_value = None
        mock_send_offer.return_value = {"status": "success", "mode": "zoho_template"}

        evaluate_documents(app)

        mock_transition.assert_called_once_with(app, "salary_annexure_review", "approved_annexure")
        self.assertEqual(annexure.status, "approved")
        mock_log_history.assert_called_once()
        mock_send_offer.assert_called_once_with(app, zoho_only=True)

    def test_stage_transition_rules_allow_revised_annexure_and_direct_approval(self):
        self.assertEqual(validate_transition("rejected_annexure", "salary_annexure_review")[0], True)
        self.assertEqual(validate_transition("docs_approved", "approved_annexure")[0], True)
        self.assertEqual(validate_transition("salary_annexure_prep", "approved_annexure")[0], True)
        self.assertEqual(validate_transition("offer_pending", "approved_annexure")[0], True)

    @override_settings(DEFAULT_FROM_EMAIL="hr@knowcraft.example")
    def test_build_template_actions_preserves_hr_slot_and_assigns_single_signer(self):
        candidate = SimpleNamespace(candidate_name="Zeelsh Sonagara")
        tpl_with_hr_and_cand = {
            "actions": [
                {"role": "HR Signatory", "recipient_email": "", "signing_order": 1},
                {"role": "Candidate", "recipient_email": "", "signing_order": 2},
            ]
        }
        actions = _build_template_actions(tpl_with_hr_and_cand, candidate, " zeelsh@example.com ")
        self.assertEqual(actions[0]["recipient_email"], "hr@knowcraft.example")
        self.assertEqual(actions[1]["recipient_email"], "zeelsh@example.com")
        self.assertEqual(actions[1]["recipient_name"], "Zeelsh Sonagara")

        tpl_single_generic = {
            "actions": [
                {"role": "Signer", "recipient_email": "", "signing_order": 1},
            ]
        }
        single_actions = _build_template_actions(tpl_single_generic, candidate, " zeelsh@example.com ")
        self.assertEqual(single_actions[0]["recipient_email"], "zeelsh@example.com")

    @override_settings(ZOHO_OFFER_LETTER_TEMPLATE_ID="tpl-123")
    @patch("onboarding.utils.zoho_sign.resolve_branch_location", return_value=("Ahmedabad", "14th Floor, Venus Stratum, Ahmedabad"))
    @patch("onboarding.utils.zoho_sign._create_zoho_template_document", side_effect=RuntimeError("Zoho 400 invalid field"))
    def test_zoho_only_preserves_underlying_error_detail(self, _mock_create, _mock_branch):
        candidate = SimpleNamespace(
            candidate_name="Test Candidate",
            candidate_email="  candidate@example.com  ",
            salary_annexure=None,
            joining_date=None,
            job=None,
            onboarding_form=None,
            location="Ahmedabad",
        )
        with self.assertRaises(ZohoSignDispatchError) as ctx:
            send_offer_letter_v2_zoho(candidate, zoho_only=True)
        self.assertIn("Zoho 400 invalid field", str(ctx.exception))

    @override_settings(ZOHO_OFFER_LETTER_TEMPLATE_ID="tpl-123")
    @patch("onboarding.utils.zoho_sign.automation_engine", return_value=(True, None))
    @patch("onboarding.utils.zoho_sign.download_zoho_sign_pdf", side_effect=RuntimeError("skip download"))
    @patch("onboarding.utils.zoho_sign.build_offer_letter_v2_prefill", return_value={})
    @patch("onboarding.utils.zoho_sign._create_zoho_template_document")
    @patch("onboarding.utils.zoho_sign.OfferDocument")
    def test_send_offer_letter_preserves_terminal_offer_history(
        self,
        mock_offer_cls,
        mock_create_doc,
        _mock_prefill,
        _mock_dl,
        mock_engine,
    ):
        declined_offer = SimpleNamespace(status="declined", zoho_document_id="old-doc")
        mock_offer_cls.objects.filter.return_value.order_by.return_value.first.return_value = declined_offer
        new_offer_instance = Mock()
        new_offer_instance.id = "new-offer-uuid"
        mock_offer_cls.return_value = new_offer_instance
        mock_create_doc.return_value = {
            "requests": {
                "request_id": "req-999",
                "document_ids": [{"document_id": "doc-999"}],
            }
        }
        candidate = SimpleNamespace(
            candidate_name="Zeelsh Sonagara",
            candidate_email="zeelsh@example.com",
            status="approved_annexure",
            salary_annexure=None,
            joining_date=None,
        )

        res = send_offer_letter_v2_zoho(candidate, zoho_only=True)

        self.assertEqual(res["document_id"], "doc-999")
        mock_offer_cls.assert_called_once_with(application=candidate)
        new_offer_instance.save.assert_called_once()
        mock_engine.assert_called_once_with(candidate, "approved_annexure", "offer_sent")

    @patch("onboarding.utils.zoho_sign.resolve_branch_location", return_value=("Ahmedabad", "14th Floor, Venus Stratum"))
    def test_prefill_builders_execute_without_name_error_and_default_blanks(self, _mock_branch):
        candidate = SimpleNamespace(
            candidate_name="   ",
            joining_date=None,
            job=None,
            onboarding_form=None,
            salary_annexure=None,
            location="",
            address="",
        )
        sa_prefill = build_salary_annexure_v2_prefill(candidate)
        ol_prefill = build_offer_letter_v2_prefill(candidate)
        self.assertEqual(sa_prefill["field_text_data"]["EmployeeName"], "Candidate")
        self.assertEqual(ol_prefill["field_text_data"]["CandidateName"], "Candidate")
        self.assertEqual(ol_prefill["field_text_data"]["CandidateAddress"], "India")
