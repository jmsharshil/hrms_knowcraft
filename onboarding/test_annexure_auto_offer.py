from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, override_settings
from rest_framework.test import APIRequestFactory

from onboarding.views import SalaryAnnexureViewSet
from onboarding.utils.zoho_sign import ZohoSignDispatchError, send_offer_letter_v2_zoho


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
