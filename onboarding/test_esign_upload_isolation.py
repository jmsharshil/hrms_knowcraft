from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from rest_framework import status
from rest_framework.test import APIRequestFactory, force_authenticate

from onboarding.serializers import DocumentEsignTaskSerializer
from onboarding.utils import esign_tasks, zoho_sign
from onboarding.views import DocumentEsignTaskViewSet, SendStatutoryEsignV2API


def _make_app(work_email="candidate@knowcraft.in"):
    return SimpleNamespace(
        id="11111111-1111-1111-1111-111111111111",
        pk="11111111-1111-1111-1111-111111111111",
        candidate_name="Manual Upload Candidate",
        candidate_email="manual.cand@example.com",
        work_email=work_email,
        designation="Senior Analyst",
        department="Advisory",
        branch_location="Ahmedabad",
        joining_date="2026-12-10",
        it_ticket_ref="",
        bond_required=False,
        status="joined",
        onboarding_form=None,
    )


def _make_doc(
    doc_type="SA",
    status_val="ready",
    source_file_name="manual_sa.pdf",
    source_meta=None,
    app=None,
):
    doc = MagicMock()
    doc.id = f"doc-{doc_type.lower()}"
    doc.pk = doc.id
    doc.doc_type = doc_type
    doc.status = status_val
    doc.zoho_request_id = None
    doc.zoho_document_id = None
    doc.raw_response = None
    doc.generated_at = None
    doc.sent_at = None
    doc.viewed_at = None
    doc.signed_at = None
    doc.completed_at = None
    doc.reminder_sent_at = None
    doc.decline_reason = None
    doc.job_application = app or _make_app()
    doc.source_meta = dict(source_meta or {})
    doc.source_file = MagicMock()
    doc.source_file.__bool__.return_value = bool(source_file_name)
    doc.source_file.name = source_file_name
    doc.get_doc_type_display.return_value = f"{doc_type} Document"
    return doc


class EsignUploadIsolationTests(SimpleTestCase):
    def setUp(self):
        self.user = SimpleNamespace(is_authenticated=True, username="hr-admin")
        self.factory = APIRequestFactory()

    def test_serializer_create_and_update_mark_manual_upload_and_clear_auto_flag(self):
        uploaded = SimpleUploadedFile("manual_sa.pdf", b"%PDF-1.4 manual")
        with patch.object(DocumentEsignTaskSerializer.__bases__[0], "create", return_value=SimpleNamespace(id="created-1")) as mock_super_create:
            ser = DocumentEsignTaskSerializer()
            ser.create(
                {
                    "job_application": _make_app(),
                    "doc_type": "SA",
                    "source_file": uploaded,
                    "source_meta": {"auto_generated": True, "custom_tag": "keep-me"},
                }
            )
        create_kwargs = mock_super_create.call_args.args[0]
        self.assertEqual(create_kwargs["status"], "ready")
        self.assertTrue(create_kwargs["source_meta"]["manual_upload"])
        self.assertFalse(create_kwargs["source_meta"]["auto_generated"])
        self.assertFalse(create_kwargs["source_meta"]["direct_zoho"])
        self.assertEqual(create_kwargs["source_meta"]["custom_tag"], "keep-me")

        existing = _make_doc(
            doc_type="SA",
            status_val="ready",
            source_file_name="auto_sa.pdf",
            source_meta={"auto_generated": True, "direct_zoho": True, "asset": "MBP-16"},
        )
        with patch.object(DocumentEsignTaskSerializer.__bases__[0], "update", return_value=existing) as mock_super_update:
            ser = DocumentEsignTaskSerializer()
            ser.update(existing, {"source_file": uploaded})
        existing.reset_signature_state.assert_called_once()
        update_kwargs = mock_super_update.call_args.args[1]
        self.assertTrue(update_kwargs["source_meta"]["manual_upload"])
        self.assertFalse(update_kwargs["source_meta"]["auto_generated"])
        self.assertFalse(update_kwargs["source_meta"]["direct_zoho"])
        self.assertEqual(update_kwargs["source_meta"]["asset"], "MBP-16")

    def test_bulk_upload_clears_auto_generated_and_saves_source_meta(self):
        app = _make_app()
        existing = _make_doc(
            doc_type="SA",
            status_val="pending",
            source_file_name="",
            source_meta={"auto_generated": True, "direct_zoho": True},
            app=app,
        )
        # Mimic Django FieldFile descriptor behavior when bulk_upload assigns File -> FieldFile
        class _FakeTask:
            def __init__(self):
                self.id = existing.id
                self.doc_type = "SA"
                self.status = "pending"
                self.job_application = app
                self.source_meta = {"auto_generated": True, "direct_zoho": True}
                self._source_file = None
                self.signed_file = None
                self.zoho_request_id = None
                self.zoho_document_id = None
                self.raw_response = None
                self.sent_at = None
                self.viewed_at = None
                self.signed_at = None
                self.completed_at = None
                self.reminder_sent_at = None
                self.decline_reason = None
                self.generated_at = None
                self.save = MagicMock()

            @property
            def source_file(self):
                return self._source_file

            @source_file.setter
            def source_file(self, val):
                f = MagicMock()
                f.__bool__.return_value = bool(val)
                f.name = getattr(val, "name", "")
                f.url = f"/media/onboarding/esign_source/{f.name}"
                f.file = val
                self._source_file = f

            def reset_signature_state(self):
                self.status = "ready"
                self.zoho_request_id = None
                self.zoho_document_id = None
                self.raw_response = None

            def get_doc_type_display(self):
                return "Service Agreement"

            def refresh_from_db(self):
                return None

        fake_task = _FakeTask()

        req = self.factory.post(
            "/api/esign-docs/bulk-upload/",
            {
                "job_application": app.id,
                "doc_type__SA": SimpleUploadedFile("hr_sa.pdf", b"%PDF-1.4 hr"),
            },
            format="multipart",
        )
        force_authenticate(req, user=self.user)
        view = DocumentEsignTaskViewSet.as_view({"post": "bulk_upload"})

        with patch("onboarding.views.JobApplication.objects.get", return_value=app), \
             patch("onboarding.views.DocumentEsignTask.objects.get_or_create", return_value=(fake_task, False)), \
             patch("onboarding.views.DocumentEsignTask.objects.get", return_value=fake_task), \
             patch("onboarding.utils.zoho_sign.send_document_to_zoho_sign", return_value={"ok": True}) as mock_manual_zoho, \
             patch("onboarding.utils.notifications.notify_candidate"):
            resp = view(req)

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertTrue(fake_task.source_meta["manual_upload"])
        self.assertFalse(fake_task.source_meta["auto_generated"])
        self.assertFalse(fake_task.source_meta["direct_zoho"])
        save_fields = fake_task.save.call_args.kwargs["update_fields"]
        self.assertIn("source_meta", save_fields)
        mock_manual_zoho.assert_called_once_with(fake_task)

    def test_send_to_zoho_preserves_manual_upload_and_guards_pending_without_opt_in(self):
        app = _make_app()
        view = DocumentEsignTaskViewSet.as_view({"post": "send_to_zoho"})

        # Manual upload even if legacy source_meta didn't have auto_generated key
        manual_sa = _make_doc(
            doc_type="SA",
            status_val="ready",
            source_file_name="hr_custom_sa.pdf",
            source_meta={"manual_upload": True},
            app=app,
        )
        manual_sa.zoho_request_id = "manual-req-1"
        manual_sa.zoho_document_id = "manual-doc-1"

        req1 = self.factory.post("/api/esign-docs/t1/send-to-zoho/", {}, format="json")
        force_authenticate(req1, user=self.user)
        with patch.object(DocumentEsignTaskViewSet, "get_object", return_value=manual_sa), \
             patch("onboarding.utils.zoho_sign.send_document_to_zoho_sign", return_value={"ok": True}) as mock_manual, \
             patch("onboarding.utils.zoho_sign.send_statutory_document_to_zoho") as mock_stat:
            resp1 = view(req1, pk="t1")
        self.assertEqual(resp1.status_code, status.HTTP_200_OK)
        mock_manual.assert_called_once_with(manual_sa)
        mock_stat.assert_not_called()

        # Pending statutory task without file and without auto_generate=True -> 400 (no accidental auto-gen)
        pending_sa = _make_doc(
            doc_type="SA",
            status_val="pending",
            source_file_name="",
            source_meta={},
            app=app,
        )
        req2 = self.factory.post("/api/esign-docs/t2/send-to-zoho/", {}, format="json")
        force_authenticate(req2, user=self.user)
        with patch.object(DocumentEsignTaskViewSet, "get_object", return_value=pending_sa), \
             patch("onboarding.utils.zoho_sign.send_statutory_document_to_zoho") as mock_stat_2:
            resp2 = view(req2, pk="t2")
        self.assertEqual(resp2.status_code, status.HTTP_400_BAD_REQUEST)
        mock_stat_2.assert_not_called()

        # Explicit auto_generate=True triggers direct statutory dispatch on pending task
        req3 = self.factory.post("/api/esign-docs/t2/send-to-zoho/", {"auto_generate": True}, format="json")
        force_authenticate(req3, user=self.user)
        with patch.object(DocumentEsignTaskViewSet, "get_object", return_value=pending_sa), \
             patch(
                 "onboarding.utils.zoho_sign.send_statutory_document_to_zoho",
                 return_value={"status": "success", "mode": "zoho_sign_pdf_direct"},
             ) as mock_stat_3:
            resp3 = view(req3, pk="t2")
        self.assertEqual(resp3.status_code, status.HTTP_200_OK)
        mock_stat_3.assert_called_once()

    def test_send_all_to_zoho_only_sends_ready_manual_docs_by_default(self):
        app = _make_app()
        view = DocumentEsignTaskViewSet.as_view({"post": "send_all_to_zoho"})
        manual_form = _make_doc(
            doc_type="FORM_2",
            status_val="ready",
            source_file_name="form2.pdf",
            source_meta={"manual_upload": True},
            app=app,
        )
        qs = MagicMock()
        qs.exists.return_value = True
        qs.__iter__.return_value = iter([manual_form])

        req = self.factory.post(
            "/api/esign-docs/send-all-to-zoho/",
            {"job_application": app.id},
            format="json",
        )
        force_authenticate(req, user=self.user)
        with patch("onboarding.views.JobApplication.objects.get", return_value=app), \
             patch("onboarding.views.DocumentEsignTask.objects.filter") as mock_filter, \
             patch("onboarding.utils.zoho_sign.send_document_to_zoho_sign", return_value={"ok": True}) as mock_manual, \
             patch("onboarding.utils.zoho_sign.send_statutory_document_to_zoho") as mock_stat:
            mock_filter.return_value.filter.return_value = qs
            resp = view(req)

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["total"], 1)
        mock_manual.assert_called_once_with(manual_form)
        mock_stat.assert_not_called()
        # Ensure the Q filter did NOT pull pending statutory docs when include_auto_statutory is omitted
        q_arg = mock_filter.return_value.filter.call_args.args[0]
        self.assertNotIn("STATUTORY", str(q_arg))
        self.assertNotIn("pending", str(q_arg))

    def test_send_statutory_does_not_overwrite_manual_upload_unless_force_regenerate(self):
        app = _make_app()
        manual_sa = _make_doc(
            doc_type="SA",
            status_val="ready",
            source_file_name="hr_sa.pdf",
            source_meta={"manual_upload": True, "auto_generated": False},
            app=app,
        )
        pending_nda = _make_doc(
            doc_type="NDA",
            status_val="pending",
            source_file_name="",
            source_meta={},
            app=app,
        )

        def fake_get_or_create(job_application, doc_type, defaults=None):
            return (manual_sa if doc_type == "SA" else pending_nda), False

        with patch("onboarding.models.DocumentEsignTask.objects.get_or_create", side_effect=fake_get_or_create), \
             patch("onboarding.utils.pdf_maker.generate_statutory_document_pdf") as mock_gen_pdf:
            res_skip = zoho_sign.send_statutory_document_to_zoho(
                candidate=app,
                doc_type="SA",
                document_task=manual_sa,
            )
            self.assertEqual(res_skip["status"], "skipped_manual_upload")
            mock_gen_pdf.assert_not_called()

            view = SendStatutoryEsignV2API.as_view()
            req = self.factory.post(
                f"/api/application/{app.id}/send-statutory-esign/",
                {"doc_types": ["SA", "NDA"]},
                format="json",
            )
            force_authenticate(req, user=self.user)
            with patch("onboarding.views.get_object_or_404", return_value=app), \
                 patch(
                     "onboarding.utils.zoho_sign.send_statutory_document_to_zoho",
                     return_value={"status": "success", "doc_type": "NDA"},
                 ) as mock_stat_dispatch:
                resp = view(req, id=app.id)

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["results"][0]["status"], "skipped_manual_upload")
        # Only NDA reached direct generation; manual SA was never overwritten
        mock_stat_dispatch.assert_called_once()
        self.assertEqual(mock_stat_dispatch.call_args.kwargs["doc_type"], "NDA")

    def test_doj0_manual_mode_creates_upload_tasks_and_ignores_pending_statutory(self):
        app = _make_app()
        created_tasks = []

        def fake_get_or_create(job_application, doc_type, defaults=None):
            t = _make_doc(doc_type=doc_type, status_val="pending", source_file_name="", app=app)
            return t, True

        with patch("onboarding.utils.esign_tasks.DocumentEsignTask.objects.get_or_create", side_effect=fake_get_or_create), \
             patch("onboarding.utils.esign_tasks.create_task", side_effect=lambda a, title, **kw: created_tasks.append(title)), \
             patch("onboarding.utils.zoho_sign.send_statutory_document_to_zoho") as mock_stat:
            created = esign_tasks.generate_esign_documents(app, auto_send_statutory=False)

        self.assertGreaterEqual(len(created), 10)
        self.assertEqual(len(created_tasks), len(created))
        mock_stat.assert_not_called()

        # send_documents_for_esign(app, auto_send_statutory=False) only sends manual ready docs
        manual_ready = _make_doc("SA", status_val="ready", source_file_name="manual_sa.pdf", source_meta={"manual_upload": True}, app=app)
        ready_qs = MagicMock()
        ready_qs.exclude.return_value = [manual_ready]
        app.esign_documents = MagicMock()
        app.esign_documents.filter.side_effect = lambda **kw: ready_qs if kw.get("status") == "ready" else MagicMock(count=lambda: 0)

        with patch("onboarding.utils.esign_tasks.send_document_to_zoho_sign", return_value={"ok": True}) as mock_manual_send, \
             patch("onboarding.utils.zoho_sign.send_statutory_document_to_zoho") as mock_stat_2, \
             patch("onboarding.utils.esign_tasks.notify_candidate"):
            esign_tasks.send_documents_for_esign(app, auto_send_statutory=False)

        mock_manual_send.assert_called_once_with(manual_ready)
        mock_stat_2.assert_not_called()
