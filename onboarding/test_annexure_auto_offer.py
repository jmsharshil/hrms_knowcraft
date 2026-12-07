import json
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
    _create_zoho_offer_pdf_request,
    _extract_offer_signature_field_rects,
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

    @override_settings(
        ZOHO_OFFER_LETTER_TEMPLATE_ID=None,
        ZOHO_REFRESH_TOKEN="",
        ZOHO_CLIENT_ID="",
        ZOHO_CLIENT_SECRET="",
    )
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

    @override_settings(
        ZOHO_OFFER_LETTER_TEMPLATE_ID="tpl-123",
        ZOHO_REFRESH_TOKEN="rt",
        ZOHO_CLIENT_ID="cid",
        ZOHO_CLIENT_SECRET="sec",
    )
    @patch("onboarding.utils.zoho_sign._create_zoho_offer_pdf_request", side_effect=RuntimeError("Zoho 400 invalid field"))
    def test_zoho_only_preserves_underlying_error_detail(self, _mock_create):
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

    @override_settings(
        ZOHO_OFFER_LETTER_TEMPLATE_ID="tpl-123",
        ZOHO_REFRESH_TOKEN="rt",
        ZOHO_CLIENT_ID="cid",
        ZOHO_CLIENT_SECRET="sec",
    )
    @patch("onboarding.utils.zoho_sign.automation_engine", return_value=(True, None))
    @patch("onboarding.utils.zoho_sign.download_zoho_sign_pdf", side_effect=RuntimeError("skip download"))
    @patch("onboarding.utils.zoho_sign._create_zoho_offer_pdf_request")
    @patch("onboarding.utils.zoho_sign.OfferDocument")
    def test_send_offer_letter_preserves_terminal_offer_history(
        self,
        mock_offer_cls,
        mock_create_doc,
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

        self.assertEqual(res["mode"], "zoho_pdf")
        self.assertEqual(res["document_id"], "doc-999")
        mock_offer_cls.assert_called_once_with(application=candidate)
        new_offer_instance.save.assert_called_once()
        mock_engine.assert_called_once_with(candidate, "approved_annexure", "offer_sent")

    @patch("onboarding.utils.zoho_sign.requests.put")
    @patch("onboarding.utils.zoho_sign.requests.post")
    @patch("onboarding.utils.zoho_sign.requests.get")
    @patch("onboarding.utils.zoho_sign.get_access_token", return_value="tok-123")
    def test_create_zoho_offer_pdf_request_uploads_rendered_pdf_and_attaches_fields(
        self,
        _mock_tok,
        mock_get,
        mock_post,
        mock_put,
    ):
        mock_get.return_value = SimpleNamespace(
            status_code=200,
            json=lambda: {
                "templates": {
                    "expiration_days": 7,
                    "reminder_period": 1,
                    "actions": [
                        {
                            "role": "HR",
                            "recipient_name": "Nikita Kulabker",
                            "recipient_email": "nkulabker@knowcraft.in",
                            "action_type": "SIGN",
                            "signing_order": 1,
                        },
                        {
                            "role": "Candidate",
                            "recipient_name": "",
                            "recipient_email": "",
                            "action_type": "SIGN",
                            "signing_order": 2,
                        },
                    ],
                }
            },
        )
        mock_post.side_effect = [
            SimpleNamespace(
                status_code=200,
                text="ok",
                json=lambda: {
                    "requests": {
                        "request_id": "req-direct-1",
                        "document_ids": [{"document_id": "doc-direct-1"}],
                        "actions": [
                            {"action_id": "act-hr", "signing_order": 1, "action_type": "SIGN"},
                            {"action_id": "act-cand", "signing_order": 2, "action_type": "SIGN"},
                        ],
                    }
                },
            ),
            SimpleNamespace(
                status_code=200,
                text="ok",
                json=lambda: {
                    "code": 0,
                    "requests": {
                        "request_id": "req-direct-1",
                        "document_ids": [{"document_id": "doc-direct-1"}],
                        "request_status": "inprogress",
                    },
                },
            ),
        ]
        mock_put.return_value = SimpleNamespace(
            status_code=200,
            text="ok",
            json=lambda: {"code": 0, "requests": {"request_id": "req-direct-1"}},
        )

        job = SimpleNamespace(
            designation=SimpleNamespace(name="Advanced Analyst"),
            department=SimpleNamespace(name="Valuation & Advisory"),
            location="Indore",
            mrf=SimpleNamespace(
                designation=SimpleNamespace(name="Advanced Analyst"),
                department=SimpleNamespace(name="Valuation & Advisory"),
                location="Indore",
            ),
        )
        candidate = SimpleNamespace(
            candidate_name="Zeelsh Sonagara",
            candidate_email="zeelsh@example.com",
            address="Ahmedabad, Gujarat",
            location="Indore",
            joining_date=None,
            salary_annexure=None,
            job=job,
            onboarding_form=None,
        )

        res = _create_zoho_offer_pdf_request(
            candidate=candidate,
            annexure=None,
            branch_address="17-B Ratan Bag Colony, Airport Road, Near Super Corridor, Indore, Madhya Pradesh - 452005",
            recipient_email="zeelsh@example.com",
            request_name="Offer Letter - Zeelsh Sonagara",
            is_quicksend=True,
            template_id="tpl-123",
        )

        self.assertEqual(res["requests"]["request_id"], "req-direct-1")
        create_call = mock_post.call_args_list[0]
        uploaded_file_tuple = create_call.kwargs["files"]["file"]
        pdf_bytes = uploaded_file_tuple[1]
        rects = _extract_offer_signature_field_rects(pdf_bytes)
        self.assertEqual(rects["page_no"], 1)

        put_payload = json.loads(mock_put.call_args.kwargs["data"]["data"])
        put_actions = put_payload["requests"]["actions"]
        self.assertEqual([f["field_label"] for f in put_actions[0]["fields"]], ["HR Signature"])
        self.assertEqual(
            [f["field_label"] for f in put_actions[1]["fields"]],
            ["Candidate Signature", "Sign Date"],
        )
        self.assertNotIn("time_zone_offset", put_actions[1]["fields"][1])
        self.assertTrue(mock_post.call_args_list[1].args[0].endswith("/requests/req-direct-1/submit"))

    @patch("onboarding.utils.zoho_sign.requests.put")
    @patch("onboarding.utils.zoho_sign.requests.post")
    @patch("onboarding.utils.zoho_sign.get_access_token", return_value="tok-123")
    @patch("onboarding.utils.pdf_maker.generate_offer_letter_pdf", return_value=("offer.pdf", b"%PDF-mock", "application/pdf"))
    def test_create_zoho_offer_pdf_request_deletes_draft_if_field_attach_fails(
        self,
        _mock_pdf,
        _mock_tok,
        mock_post,
        mock_put,
    ):
        mock_post.return_value = SimpleNamespace(
            status_code=200,
            text="ok",
            json=lambda: {
                "requests": {
                    "request_id": "req-err-1",
                    "document_ids": [{"document_id": "doc-err-1"}],
                    "actions": [{"action_id": "act-1", "signing_order": 1, "action_type": "SIGN"}],
                }
            },
        )
        mock_put.side_effect = [
            SimpleNamespace(status_code=400, text="bad field"),
            SimpleNamespace(status_code=200, text="deleted"),
        ]
        candidate = SimpleNamespace(candidate_name="Test", salary_annexure=None)

        with self.assertRaises(ValueError):
            _create_zoho_offer_pdf_request(
                candidate=candidate,
                recipient_email="test@example.com",
                request_name="Offer Letter - Test",
            )

        self.assertTrue(mock_put.call_args_list[1].args[0].endswith("/requests/req-err-1/delete"))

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
