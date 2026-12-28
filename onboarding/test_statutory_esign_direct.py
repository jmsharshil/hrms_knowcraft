import io
import json
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pdfplumber
from django.test import SimpleTestCase, override_settings
from rest_framework import status
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate

from onboarding.models import DocumentEsignTask
from onboarding.utils import esign_tasks, onboarding_tasks, pdf_maker, zoho_sign
from onboarding.views import (
    DocumentEsignTaskViewSet,
    PreviewStatutoryDocumentV2PDFAPI,
    SendStatutoryEsignV2API,
)


def _make_candidate(bond_required=False, work_email="rohan.mehta@knowcraft.in"):
    return SimpleNamespace(
        id="11111111-1111-1111-1111-111111111111",
        pk="11111111-1111-1111-1111-111111111111",
        candidate_name="Rohan Mehta",
        candidate_email="rohan.mehta@example.com",
        work_email=work_email,
        designation="Senior Analyst",
        department="Advisory",
        branch_location="Ahmedabad",
        joining_date="2026-12-10",
        dob="1997-05-14",
        pan_number="ABCDE1234F",
        annual_ctc=900000,
        employment_type="Full Time",
        father_name="Suresh Mehta",
        address="42 Satellite Road, Ahmedabad, Gujarat 380015",
        it_ticket_ref="",
        bond_required=bond_required,
        status="joined",
        is_esign_packet_generated=False,
        is_doj_0_triggered=False,
    )


def _mock_task(doc_type, status_val="pending", source_file_name="", auto_generated=False, candidate=None):
    task = MagicMock()
    task.id = f"task-{doc_type.lower()}"
    task.doc_type = doc_type
    task.status = status_val
    task.zoho_request_id = None
    task.zoho_document_id = None
    task.raw_response = None
    task.generated_at = None
    task.sent_at = None
    task.signed_at = None
    task.completed_at = None
    task.job_application = candidate or _make_candidate()
    task.source_meta = {"auto_generated": True} if auto_generated else {}
    task.source_file = MagicMock()
    task.source_file.__bool__.return_value = bool(source_file_name)
    task.source_file.name = source_file_name
    labels = dict(DocumentEsignTask.DOC_TYPE_CHOICES)
    task.get_doc_type_display.return_value = labels.get(doc_type, doc_type)
    return task


BRANCH_ADDR = "1001-1002, Shilp Zaveri, Shyamal Cross Road, Ahmedabad 380015"
EXTRA_DATA = {
    "bond_duration_text": "18 Months",
    "bond_amount": "1,00,000",
    "father_name": "Suresh Mehta",
    "permanent_address": "42 Satellite Road, Ahmedabad, Gujarat 380015",
}


class StatutoryPDFGenerationTests(SimpleTestCase):
    def test_handbook_choice_registered(self):
        codes = {code for code, _ in DocumentEsignTask.DOC_TYPE_CHOICES}
        self.assertIn("HANDBOOK", codes)
        self.assertIn("HANDBOOK", esign_tasks.FIXED_DOC_TYPES)

    def test_all_six_statutory_pdfs_generate_cleanly(self):
        candidate = _make_candidate(bond_required=True)
        expected_min_pages = {
            "SA": 10,
            "NDA": 3,
            "BOND": 2,
            "ISMS_1": 8,
            "ISMS_2": 12,
            "HANDBOOK": 101,
        }
        with patch("onboarding.utils.zoho_sign.resolve_branch_location", return_value=("Ahmedabad", BRANCH_ADDR)):
            for dt, min_pages in expected_min_pages.items():
                fn, pdf_bytes, mime = pdf_maker.generate_statutory_document_pdf(
                    candidate,
                    doc_type=dt,
                    branch_address=BRANCH_ADDR,
                    extra_data=EXTRA_DATA,
                    use_kyc_ocr=False,
                )
                self.assertEqual(mime, "application/pdf")
                self.assertTrue(fn.endswith(".pdf"))
                self.assertTrue(pdf_bytes.startswith(b"%PDF-"), f"{dt} did not emit valid PDF bytes")
                with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
                    self.assertGreaterEqual(len(pdf.pages), min_pages, f"Unexpected page count for {dt}")
                    last_text = pdf.pages[-1].extract_text() or ""
                    if dt in zoho_sign.STATUTORY_SINGLE_SIGNER_TYPES:
                        self.assertIn("EMPLOYEE ACKNOWLEDGMENT", last_text)
                        self.assertIn("Rohan Mehta", last_text)

    def test_xhtml2pdf_fallback_generates_editable_pdfs(self):
        candidate = _make_candidate(bond_required=True)
        with patch("onboarding.utils.zoho_sign.resolve_branch_location", return_value=("Ahmedabad", BRANCH_ADDR)), \
             patch.dict(sys.modules, {"weasyprint": None}):
            for dt in ("SA", "NDA", "BOND", "ISMS_1"):
                fn, pdf_bytes, mime = pdf_maker.generate_statutory_document_pdf(
                    candidate,
                    doc_type=dt,
                    branch_address=BRANCH_ADDR,
                    extra_data=EXTRA_DATA,
                    use_kyc_ocr=False,
                )
                self.assertEqual(mime, "application/pdf")
                self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
                self.assertTrue(fn.endswith(".pdf"))

    def test_invalid_statutory_doc_type_raises(self):
        candidate = _make_candidate()
        with self.assertRaises(ValueError):
            pdf_maker.generate_statutory_document_pdf(candidate, "FORM_2")


class StatutorySignatureRectExtractionTests(SimpleTestCase):
    def test_extracts_accurate_signature_and_date_coordinates_for_all_types(self):
        candidate = _make_candidate(bond_required=True)
        with patch("onboarding.utils.zoho_sign.resolve_branch_location", return_value=("Ahmedabad", BRANCH_ADDR)):
            for dt in zoho_sign.STATUTORY_DIRECT_DOC_TYPES:
                _, pdf_bytes, _ = pdf_maker.generate_statutory_document_pdf(
                    candidate,
                    doc_type=dt,
                    branch_address=BRANCH_ADDR,
                    extra_data=EXTRA_DATA,
                    use_kyc_ocr=False,
                )
                rects = zoho_sign._extract_statutory_signature_field_rects(
                    pdf_bytes, dt, candidate_name=candidate.candidate_name
                )
                self.assertIn("cand_sig", rects)
                self.assertIn("sign_date", rects)
                self.assertGreaterEqual(rects["cand_sig"]["y_coord"], 40)
                if dt in ("SA", "NDA", "BOND"):
                    self.assertIn("hr_sig", rects)
                if dt == "SA":
                    self.assertLess(rects["hr_sig"]["y_coord"], rects["cand_sig"]["y_coord"])
                    self.assertLess(rects["cand_sig"]["y_coord"], rects["sign_date"]["y_coord"])
                elif dt == "NDA":
                    self.assertLess(rects["hr_sig"]["x_coord"], rects["cand_sig"]["x_coord"])
                elif dt == "BOND":
                    self.assertIn("official_sig", rects)
                    self.assertLess(rects["cand_sig"]["y_coord"], rects["hr_sig"]["y_coord"])
                    self.assertLess(rects["hr_sig"]["y_coord"], rects["official_sig"]["y_coord"])
                else:
                    # Must match bottom "Date:" on Ack page rather than upper "Date of Joining" row
                    self.assertGreater(rects["sign_date"]["y_coord"], rects["cand_sig"]["y_coord"])


class ZohoDirectStatutoryDispatchTests(SimpleTestCase):
    @override_settings(
        ZOHO_REFRESH_TOKEN="refresh-tok",
        ZOHO_CLIENT_ID="client-id",
        ZOHO_CLIENT_SECRET="client-sec",
    )
    def test_dual_signer_sa_uses_three_step_zoho_flow_with_hr_then_candidate(self):
        candidate = _make_candidate()
        task = _mock_task("SA", candidate=candidate)

        post_calls = []
        put_calls = []

        def fake_post(url, **kwargs):
            post_calls.append((url, kwargs))
            resp = MagicMock()
            resp.status_code = 200
            if url.endswith("/requests"):
                resp.json.return_value = {
                    "code": 0,
                    "requests": {
                        "request_id": "zoho-req-sa-1",
                        "document_ids": [{"document_id": "zoho-doc-sa-1"}],
                        "actions": [
                            {"action_id": "act-hr", "action_type": "SIGN", "signing_order": 1, "recipient_email": "nkulabker@knowcraft.in"},
                            {"action_id": "act-cand", "action_type": "SIGN", "signing_order": 2, "recipient_email": "rohan.mehta@knowcraft.in"},
                        ],
                    },
                }
            else:
                resp.json.return_value = {
                    "code": 0,
                    "requests": {
                        "request_id": "zoho-req-sa-1",
                        "document_ids": [{"document_id": "zoho-doc-sa-1"}],
                    },
                }
            return resp

        def fake_put(url, **kwargs):
            put_calls.append((url, kwargs))
            resp = MagicMock()
            resp.status_code = 200
            resp.json.return_value = {"code": 0, "requests": {"request_id": "zoho-req-sa-1"}}
            return resp

        with patch("onboarding.utils.zoho_sign.resolve_branch_location", return_value=("Ahmedabad", BRANCH_ADDR)), \
             patch("onboarding.utils.zoho_sign.get_access_token", return_value="access-tok"), \
             patch("onboarding.utils.zoho_sign.requests.post", side_effect=fake_post), \
             patch("onboarding.utils.zoho_sign.requests.put", side_effect=fake_put):
            result = zoho_sign.send_statutory_document_to_zoho(
                candidate=candidate,
                doc_type="SA",
                document_task=task,
                branch_address=BRANCH_ADDR,
                extra_data=EXTRA_DATA,
                use_kyc_ocr=False,
            )

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["zoho_request_id"], "zoho-req-sa-1")
        self.assertEqual(task.status, "sent")
        self.assertTrue(task.source_meta["auto_generated"])
        self.assertTrue(task.source_file.save.called)

        # Verify 3 steps: POST /requests -> PUT /requests/{id} -> POST /requests/{id}/submit
        self.assertEqual(len(post_calls), 2)
        self.assertEqual(len(put_calls), 1)
        self.assertTrue(post_calls[0][0].endswith("/requests"))
        self.assertTrue(put_calls[0][0].endswith("/requests/zoho-req-sa-1"))
        self.assertTrue(post_calls[1][0].endswith("/requests/zoho-req-sa-1/submit"))

        create_payload = json.loads(post_calls[0][1]["data"]["data"])["requests"]
        self.assertEqual(len(create_payload["actions"]), 2)
        self.assertEqual(create_payload["actions"][0]["recipient_email"], "nkulabker@knowcraft.in")
        self.assertEqual(create_payload["actions"][1]["recipient_email"], "rohan.mehta@knowcraft.in")

        put_payload = json.loads(put_calls[0][1]["data"]["data"])["requests"]
        hr_fields = put_payload["actions"][0]["fields"]
        cand_fields = put_payload["actions"][1]["fields"]
        self.assertEqual([f["field_label"] for f in hr_fields], ["HR Signature"])
        self.assertEqual([f["field_label"] for f in cand_fields], ["Employee Signature", "Sign Date"])
        date_field = cand_fields[1]
        self.assertEqual(date_field["date_format"], "dd MMM yyyy")
        self.assertEqual(date_field["time_zone"], "Asia/Kolkata")
        self.assertNotIn("time_zone_offset", date_field)

    @override_settings(
        ZOHO_REFRESH_TOKEN="refresh-tok",
        ZOHO_CLIENT_ID="client-id",
        ZOHO_CLIENT_SECRET="client-sec",
    )
    def test_single_signer_handbook_uses_candidate_only_on_ack_page(self):
        candidate = _make_candidate()
        task = _mock_task("HANDBOOK", candidate=candidate)
        captured = {}

        def fake_post(url, **kwargs):
            resp = MagicMock()
            resp.status_code = 200
            if url.endswith("/requests"):
                captured["create"] = json.loads(kwargs["data"]["data"])["requests"]
                resp.json.return_value = {
                    "code": 0,
                    "requests": {
                        "request_id": "zoho-req-hb-1",
                        "document_ids": [{"document_id": "zoho-doc-hb-1"}],
                        "actions": [{"action_id": "act-c", "action_type": "SIGN", "signing_order": 1}],
                    },
                }
            else:
                resp.json.return_value = {"code": 0, "requests": {"request_id": "zoho-req-hb-1", "document_ids": [{"document_id": "zoho-doc-hb-1"}]}}
            return resp

        def fake_put(url, **kwargs):
            captured["put"] = json.loads(kwargs["data"]["data"])["requests"]
            resp = MagicMock()
            resp.status_code = 200
            resp.json.return_value = {"code": 0}
            return resp

        with patch("onboarding.utils.zoho_sign.resolve_branch_location", return_value=("Ahmedabad", BRANCH_ADDR)), \
             patch("onboarding.utils.zoho_sign.get_access_token", return_value="access-tok"), \
             patch("onboarding.utils.zoho_sign.requests.post", side_effect=fake_post), \
             patch("onboarding.utils.zoho_sign.requests.put", side_effect=fake_put):
            res = zoho_sign.send_statutory_document_to_zoho(
                candidate=candidate,
                doc_type="HANDBOOK",
                document_task=task,
                branch_address=BRANCH_ADDR,
                use_kyc_ocr=False,
            )

        self.assertEqual(res["status"], "success")
        self.assertEqual(len(captured["create"]["actions"]), 1)
        self.assertEqual(captured["create"]["actions"][0]["recipient_email"], "rohan.mehta@knowcraft.in")
        cand_fields = captured["put"]["actions"][0]["fields"]
        self.assertEqual(cand_fields[0]["page_no"], 100)
        self.assertEqual([f["field_label"] for f in cand_fields], ["Employee Signature", "Sign Date"])

    @override_settings(
        ZOHO_REFRESH_TOKEN="refresh-tok",
        ZOHO_CLIENT_ID="client-id",
        ZOHO_CLIENT_SECRET="client-sec",
        ZOHO_BOND_OFFICIAL_SIGNATORY_EMAIL="pshah@knowcraft.in",
    )
    def test_bond_supports_optional_official_third_signatory(self):
        candidate = _make_candidate(bond_required=True)
        task = _mock_task("BOND", candidate=candidate)
        captured = {}

        def fake_post(url, **kwargs):
            resp = MagicMock()
            resp.status_code = 200
            if url.endswith("/requests"):
                captured["create"] = json.loads(kwargs["data"]["data"])["requests"]
                resp.json.return_value = {
                    "code": 0,
                    "requests": {
                        "request_id": "zoho-req-bond-1",
                        "document_ids": [{"document_id": "zoho-doc-bond-1"}],
                        "actions": [
                            {"action_id": "a1", "action_type": "SIGN", "signing_order": 1},
                            {"action_id": "a2", "action_type": "SIGN", "signing_order": 2},
                            {"action_id": "a3", "action_type": "SIGN", "signing_order": 3},
                        ],
                    },
                }
            else:
                resp.json.return_value = {"code": 0, "requests": {"request_id": "zoho-req-bond-1", "document_ids": [{"document_id": "zoho-doc-bond-1"}]}}
            return resp

        def fake_put(url, **kwargs):
            captured["put"] = json.loads(kwargs["data"]["data"])["requests"]
            resp = MagicMock()
            resp.status_code = 200
            resp.json.return_value = {"code": 0}
            return resp

        with patch("onboarding.utils.zoho_sign.resolve_branch_location", return_value=("Ahmedabad", BRANCH_ADDR)), \
             patch("onboarding.utils.zoho_sign.get_access_token", return_value="access-tok"), \
             patch("onboarding.utils.zoho_sign.requests.post", side_effect=fake_post), \
             patch("onboarding.utils.zoho_sign.requests.put", side_effect=fake_put):
            zoho_sign.send_statutory_document_to_zoho(
                candidate=candidate,
                doc_type="BOND",
                document_task=task,
                branch_address=BRANCH_ADDR,
                extra_data=EXTRA_DATA,
                use_kyc_ocr=False,
            )

        self.assertEqual(len(captured["create"]["actions"]), 3)
        self.assertEqual(captured["create"]["actions"][2]["recipient_email"], "pshah@knowcraft.in")
        self.assertEqual(captured["put"]["actions"][2]["fields"][0]["field_label"], "Official Signature")

    @override_settings(
        ZOHO_REFRESH_TOKEN="refresh-tok",
        ZOHO_CLIENT_ID="client-id",
        ZOHO_CLIENT_SECRET="client-sec",
    )
    def test_draft_deleted_when_put_fields_fails(self):
        candidate = _make_candidate()
        task = _mock_task("NDA", candidate=candidate)
        put_urls = []

        def fake_post(url, **kwargs):
            resp = MagicMock()
            resp.status_code = 200
            resp.json.return_value = {
                "code": 0,
                "requests": {
                    "request_id": "zoho-req-fail",
                    "document_ids": [{"document_id": "zoho-doc-fail"}],
                    "actions": [{"action_id": "a1", "action_type": "SIGN", "signing_order": 1}],
                },
            }
            return resp

        def fake_put(url, **kwargs):
            put_urls.append(url)
            resp = MagicMock()
            if url.endswith("/delete"):
                resp.status_code = 200
            else:
                resp.status_code = 400
                resp.text = "Invalid field"
            return resp

        with patch("onboarding.utils.zoho_sign.resolve_branch_location", return_value=("Ahmedabad", BRANCH_ADDR)), \
             patch("onboarding.utils.zoho_sign.get_access_token", return_value="access-tok"), \
             patch("onboarding.utils.zoho_sign.requests.post", side_effect=fake_post), \
             patch("onboarding.utils.zoho_sign.requests.put", side_effect=fake_put):
            with self.assertRaises(ValueError):
                zoho_sign.send_statutory_document_to_zoho(
                    candidate=candidate,
                    doc_type="NDA",
                    document_task=task,
                    branch_address=BRANCH_ADDR,
                    use_kyc_ocr=False,
                )

        self.assertEqual(len(put_urls), 2)
        self.assertTrue(put_urls[1].endswith("/requests/zoho-req-fail/delete"))

    @override_settings(ZOHO_REFRESH_TOKEN="", ZOHO_CLIENT_ID="", ZOHO_CLIENT_SECRET="")
    def test_offline_fallback_and_zoho_only_guard(self):
        candidate = _make_candidate()
        task = _mock_task("ISMS_1", candidate=candidate)

        with patch("onboarding.utils.zoho_sign.resolve_branch_location", return_value=("Ahmedabad", BRANCH_ADDR)):
            res = zoho_sign.send_statutory_document_to_zoho(
                candidate=candidate,
                doc_type="ISMS_1",
                document_task=task,
                branch_address=BRANCH_ADDR,
                zoho_only=False,
                use_kyc_ocr=False,
            )
            self.assertEqual(res["status"], "ready_fallback")
            self.assertEqual(task.status, "ready")

            with self.assertRaises(zoho_sign.ZohoSignDispatchError):
                zoho_sign.send_statutory_document_to_zoho(
                    candidate=candidate,
                    doc_type="ISMS_1",
                    document_task=task,
                    branch_address=BRANCH_ADDR,
                    zoho_only=True,
                    use_kyc_ocr=False,
                )

    def test_webhook_falls_back_to_request_id_and_downloads_completed_handbook(self):
        candidate = _make_candidate()
        task = _mock_task("HANDBOOK", status_val="sent", candidate=candidate)
        task.zoho_request_id = "zoho-req-wb-1"

        req = APIRequestFactory().post(
            "/api/zohosign/webhook/",
            data=json.dumps({
                "requests": {
                    "request_id": "zoho-req-wb-1",
                    "request_status": "completed",
                    "document_ids": [{"document_id": "missing-doc-id"}],
                },
                "notifications": {"operation_type": "RequestCompleted"},
            }),
            content_type="application/json",
        )

        empty_qs = MagicMock()
        empty_qs.filter.return_value.first.return_value = None
        doc_filter_doc = MagicMock()
        doc_filter_doc.first.return_value = None
        doc_filter_req = MagicMock()
        doc_filter_req.first.return_value = task

        doc_qs = MagicMock()
        doc_qs.filter.side_effect = lambda **kw: doc_filter_req if "zoho_request_id" in kw else doc_filter_doc

        with patch("onboarding.utils.zoho_sign.OfferDocument.objects.select_related", return_value=empty_qs), \
             patch("onboarding.models.DocumentEsignTask.objects.select_related", return_value=doc_qs), \
             patch("onboarding.utils.zoho_sign.download_completed_sign_document") as mock_dl:
            resp = zoho_sign.zoho_sign_webhook(req)

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(task.status, "completed")
        self.assertTrue(mock_dl.called)
        self.assertTrue(task.save.called)


class DOJ0AutomationSplitTests(SimpleTestCase):
    def test_generate_esign_documents_splits_statutory_direct_vs_manual_upload(self):
        candidate = _make_candidate(bond_required=True)
        tasks_by_type = {}

        def fake_get_or_create(job_application, doc_type, defaults=None):
            t = _mock_task(doc_type, status_val="pending", candidate=job_application)
            tasks_by_type[doc_type] = t
            return t, True

        dispatched_types = []

        def fake_send_stat(candidate, doc_type, document_task=None, **kwargs):
            dispatched_types.append(doc_type)
            document_task.status = "sent"
            return {"status": "success", "doc_type": doc_type}

        upload_tasks_created = []

        with patch("onboarding.utils.esign_tasks.DocumentEsignTask.objects.get_or_create", side_effect=fake_get_or_create), \
             patch("onboarding.utils.zoho_sign.send_statutory_document_to_zoho", side_effect=fake_send_stat), \
             patch("onboarding.utils.esign_tasks.create_task", side_effect=lambda app, title, **kw: upload_tasks_created.append(title)), \
             patch("onboarding.utils.esign_tasks.notify_candidate") as mock_notify:
            created = esign_tasks.generate_esign_documents(candidate, auto_send_statutory=True)

        self.assertEqual(len(created), 12)  # 11 fixed (incl HANDBOOK) + BOND
        self.assertEqual(set(dispatched_types), {"SA", "NDA", "ISMS_1", "ISMS_2", "HANDBOOK", "BOND"})
        # Only the 6 non-statutory docs get manual upload tasks
        self.assertEqual(len(upload_tasks_created), 6)
        self.assertTrue(all("Form" in t or "Nomination" in t or "KRA" in t or "IT Asset" in t for t in upload_tasks_created))
        mock_notify.assert_called_once()

    def test_send_documents_for_esign_preserves_manual_upload_and_sends_pending_statutory(self):
        candidate = _make_candidate()
        manual_form = _mock_task("FORM_2", status_val="ready", source_file_name="form2.pdf", auto_generated=False, candidate=candidate)
        auto_sa = _mock_task("SA", status_val="pending", source_file_name="", auto_generated=False, candidate=candidate)

        ready_qs = MagicMock()
        ready_qs.exclude.return_value = [manual_form]
        pending_qs = MagicMock()
        pending_qs.exclude.return_value = [auto_sa]

        candidate.esign_documents = MagicMock()
        def filter_side_effect(**kw):
            if kw.get("status") == "ready":
                return ready_qs
            if "doc_type__in" in kw:
                return pending_qs
            empty = MagicMock()
            empty.count.return_value = 0
            return empty

        candidate.esign_documents.filter.side_effect = filter_side_effect

        with patch("onboarding.utils.esign_tasks.send_document_to_zoho_sign", return_value={"ok": True}) as mock_legacy, \
             patch("onboarding.utils.zoho_sign.send_statutory_document_to_zoho", return_value={"status": "success"}) as mock_stat, \
             patch("onboarding.utils.esign_tasks.notify_candidate") as mock_notify:
            esign_tasks.send_documents_for_esign(candidate)

        mock_legacy.assert_called_once_with(manual_form)
        mock_stat.assert_called_once()
        self.assertEqual(mock_notify.call_count, 2)


class StatutoryAPIEndpointsAndCompatTests(SimpleTestCase):
    def setUp(self):
        self.user = SimpleNamespace(is_authenticated=True, username="hr-admin")
        self.factory = APIRequestFactory()

    def test_send_statutory_v2_api_validation_and_dispatch(self):
        candidate = _make_candidate()
        view = SendStatutoryEsignV2API.as_view()

        bad_req = self.factory.post("/api/application/1/send-statutory-esign/", {"doc_types": ["INVALID_DOC"]}, format="json")
        force_authenticate(bad_req, user=self.user)
        with patch("onboarding.views.get_object_or_404", return_value=candidate):
            bad_resp = view(bad_req, id=candidate.id)
        self.assertEqual(bad_resp.status_code, status.HTTP_400_BAD_REQUEST)

        ok_req = self.factory.post(
            "/api/application/1/send-statutory-esign/",
            {"doc_types": ["SA", "HANDBOOK"], "force_resend": True},
            format="json",
        )
        force_authenticate(ok_req, user=self.user)
        mocked_results = [
            {"doc_type": "SA", "status": "success", "zoho_request_id": "req-1"},
            {"doc_type": "HANDBOOK", "status": "success", "zoho_request_id": "req-2"},
        ]
        with patch("onboarding.views.get_object_or_404", return_value=candidate), \
             patch("onboarding.utils.zoho_sign.send_statutory_documents_to_zoho", return_value=mocked_results) as mock_batch:
            ok_resp = view(ok_req, id=candidate.id)
        self.assertEqual(ok_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(ok_resp.data["total"], 2)
        mock_batch.assert_called_once()
        self.assertEqual(mock_batch.call_args.kwargs["doc_types"], ["SA", "HANDBOOK"])
        self.assertTrue(mock_batch.call_args.kwargs["force_resend"])

    def test_preview_statutory_pdf_api_returns_pdf_and_rejects_invalid_type(self):
        candidate = _make_candidate()
        view = PreviewStatutoryDocumentV2PDFAPI.as_view()

        bad_req = self.factory.get("/api/application/1/statutory-esign/FORM_2/preview/")
        bad_resp = view(bad_req, id=candidate.id, doc_type="FORM_2")
        self.assertEqual(bad_resp.status_code, status.HTTP_400_BAD_REQUEST)

        ok_req = self.factory.get("/api/application/1/statutory-esign/SA/preview/")
        with patch("onboarding.views.get_object_or_404", return_value=candidate), \
             patch("onboarding.utils.pdf_maker.generate_statutory_document_pdf", return_value=("Service_Agreement.pdf", b"%PDF-1.4...", "application/pdf")):
            ok_resp = view(ok_req, id=candidate.id, doc_type="SA")
        self.assertEqual(ok_resp.status_code, 200)
        self.assertEqual(ok_resp["Content-Type"], "application/pdf")
        self.assertTrue(ok_resp.content.startswith(b"%PDF-"))

    def test_send_to_zoho_preserves_non_statutory_guard_and_enables_direct_statutory(self):
        candidate = _make_candidate()
        view = DocumentEsignTaskViewSet.as_view({"post": "send_to_zoho"})

        # 1) Non-statutory without source_file -> still 400 (backward compatible)
        form2_task = _mock_task("FORM_2", status_val="pending", source_file_name="", candidate=candidate)
        req1 = self.factory.post("/api/esign-docs/t1/send-to-zoho/", {}, format="json")
        force_authenticate(req1, user=self.user)
        with patch.object(DocumentEsignTaskViewSet, "get_object", return_value=form2_task):
            resp1 = view(req1, pk="t1")
        self.assertEqual(resp1.status_code, status.HTTP_400_BAD_REQUEST)

        # 2) Manually uploaded statutory doc -> still uses legacy send_document_to_zoho_sign
        manual_sa = _mock_task("SA", status_val="ready", source_file_name="custom_sa.pdf", auto_generated=False, candidate=candidate)
        manual_sa.zoho_request_id = "legacy-req-1"
        manual_sa.zoho_document_id = "legacy-doc-1"
        req2 = self.factory.post("/api/esign-docs/t2/send-to-zoho/", {}, format="json")
        force_authenticate(req2, user=self.user)
        with patch.object(DocumentEsignTaskViewSet, "get_object", return_value=manual_sa), \
             patch("onboarding.utils.zoho_sign.send_document_to_zoho_sign", return_value={"ok": True}) as mock_legacy:
            resp2 = view(req2, pk="t2")
        self.assertEqual(resp2.status_code, status.HTTP_200_OK)
        mock_legacy.assert_called_once_with(manual_sa)

        # 3) Pending statutory doc without source_file -> dispatches directly!
        direct_hb = _mock_task("HANDBOOK", status_val="pending", source_file_name="", candidate=candidate)
        def fake_direct(**kwargs):
            direct_hb.zoho_request_id = "direct-req-hb"
            direct_hb.zoho_document_id = "direct-doc-hb"
            direct_hb.status = "sent"
            return {"status": "success", "mode": "zoho_sign_pdf_direct"}

        req3 = self.factory.post("/api/esign-docs/t3/send-to-zoho/", {}, format="json")
        force_authenticate(req3, user=self.user)
        with patch.object(DocumentEsignTaskViewSet, "get_object", return_value=direct_hb), \
             patch("onboarding.utils.zoho_sign.send_statutory_document_to_zoho", side_effect=fake_direct) as mock_stat:
            resp3 = view(req3, pk="t3")
        self.assertEqual(resp3.status_code, status.HTTP_200_OK)
        self.assertEqual(resp3.data["zoho_request_id"], "direct-req-hb")
        mock_stat.assert_called_once()
