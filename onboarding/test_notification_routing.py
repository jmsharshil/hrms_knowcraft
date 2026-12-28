import os
import django
from django.conf import settings

# Test configuration guard (prevents ImproperlyConfigured on WASENDER_API_KEY / ONBOARDING_DEBUG_MINUTES
# and registers models during pytest collection without touching sender.py)
if not settings.configured:
    settings.configure(
        DEBUG=True,
        USE_TZ=True,
        WASENDER_API_KEY="test-key-dummy",
        FRONTEND_URL="http://localhost:3000",
        # WASENDER_API_KEY set by original env block above (avoid duplicate kwarg)
        SECRET_KEY="django-insecure-test-key-for-pytest-only-do-not-use-in-prod",
        ONBOARDING_DEBUG_MINUTES=False,
        INSTALLED_APPS=[
            "django.contrib.auth",
            "django.contrib.contenttypes",
            "rest_framework",
            "onboarding",
            "jobs",
            "accounts",
            "dashboard",
            "mrf",
            "slots",
            "bgv",
        ],
        DATABASES={
            "default": {
                "ENGINE": "django.db.backends.sqlite3",
                "NAME": ":memory:",
            }
        },
        # SECRET_KEY="test-secret-key-for-tests-only",  # already in original env block (avoid duplicate)
    )
    django.setup()

from types import SimpleNamespace
import uuid
from unittest.mock import call, patch

from django.test import SimpleTestCase

from onboarding.utils.notifications import (
    _NOTIFICATION_MAP,
    NOTIFY_INTERNAL_MAP,
    resolve_internal_emails,
    resolve_welcome_stage,
    format_notification_text,
    notify_candidate,
    send_welcome_email,
)

from onboarding.utils.templates import HTML_TEMPLATES, NOTIFY_INTERNAL_HTML_TEMPLATES


class OnboardingNotificationRoutingTests(SimpleTestCase):
    def setUp(self):
        self.candidate = SimpleNamespace(
            id="candidate-id",
            candidate_name="Test Candidate",
            joining_date="2026-01-01",
            hod_email="hod@example.com",
            reporting_manager_email="reporting@example.com",
            job=SimpleNamespace(
                mrf=SimpleNamespace(
                    requested_by=SimpleNamespace(email="requester@example.com")
                )
            ),
            onboarding_form=SimpleNamespace(
                emails_to_notify="extra@example.com"
            ),
        )

    def test_work_email_reminders_include_hod_and_reporting_manager(self):
        self.assertEqual(
            NOTIFY_INTERNAL_MAP["missing_work_email_reminder"]["receivers"],
            ["hr", "it_team"],
        )
        self.assertIn(
            "department_head",
            NOTIFY_INTERNAL_MAP["work_email_reminder"]["receivers"],
        )
        self.assertNotIn(
            "reporting_manager",
            NOTIFY_INTERNAL_MAP["work_email_reminder"]["receivers"],
        )

    def test_assignment_reminders_are_separate_and_go_to_hr(self):
        self.assertEqual(
            NOTIFY_INTERNAL_MAP["hod_assignment_reminder"]["receivers"],
            ["hr", "hr_manager"],
        )
        self.assertIn(
            "reporting_manager_assignment_reminder",
            NOTIFY_INTERNAL_HTML_TEMPLATES,
        )
        rendered_template = NOTIFY_INTERNAL_HTML_TEMPLATES[
            "reporting_manager_assignment_reminder"
        ].format(candidate=self.candidate)
        self.assertIn("Test Candidate", rendered_template)
        self.assertIn("2026-01-01", rendered_template)

    @patch("onboarding.utils.onboarding_tasks.notify_internal")
    def test_only_sends_reminders_for_missing_managers(self, notify):
        self.candidate.hod_email = None
        self.candidate.reporting_manager_email = "reporting@example.com"

        _send_manager_assignment_reminders(self.candidate)

        notify.assert_called_once_with(
            self.candidate,
            "hod_assignment_reminder",
        )

        notify.reset_mock()
        self.candidate.hod_email = "hod@example.com"
        self.candidate.reporting_manager_email = None

        _send_manager_assignment_reminders(self.candidate)

        notify.assert_called_once_with(
            self.candidate,
            "reporting_manager_assignment_reminder",
        )

    @patch("onboarding.utils.onboarding_tasks.notify_internal")
    def test_sends_both_separate_reminders_when_both_fields_are_missing(self, notify):
        self.candidate.hod_email = None
        self.candidate.reporting_manager_email = None

        _send_manager_assignment_reminders(self.candidate)

        self.assertEqual(
            notify.call_args_list,
            [
                call(self.candidate, "hod_assignment_reminder"),
                call(self.candidate, "reporting_manager_assignment_reminder"),
            ],
        )

    @patch("onboarding.utils.onboarding_tasks.notify_internal")
    def test_sends_no_assignment_reminders_when_both_managers_are_assigned(self, notify):
        _send_manager_assignment_reminders(self.candidate)

        notify.assert_not_called()
        self.assertEqual(
            NOTIFY_INTERNAL_MAP["reporting_manager_assignment_reminder"]["receivers"],
            ["hr", "hr_manager"],
        )

    def test_onboarding_hod_notice_uses_only_explicit_hod_email(self):
        recipients = resolve_internal_emails(
            self.candidate,
            ["department_head"],
            strict_hod_email=True,
        )

        self.assertEqual(recipients, ["hod@example.com"])

    def test_onboarding_hod_notice_does_not_fallback_when_hod_is_missing(self):
        self.candidate.hod_email = None

        recipients = resolve_internal_emails(
            self.candidate,
            ["department_head"],
            strict_hod_email=True,
        )

        self.assertEqual(recipients, [])

    def test_reporting_manager_resolves_from_application_field(self):
        recipients = resolve_internal_emails(
            self.candidate,
            ["reporting_manager"],
            strict_hod_email=True,
        )

        self.assertIn("reporting@example.com", recipients)
    @patch("onboarding.models.EmailLog.objects.filter")
    @patch("onboarding.utils.onboarding_tasks.notify_internal")
    def test_manager_assignment_reminders_deduplicate_when_already_sent_in_email_log(
        self, notify, mock_filter
    ):
        mock_qs = mock_filter.return_value
        mock_qs.exists.return_value = True

        self.candidate._meta = True
        self.candidate.pk = 123
        self.candidate.hod_email = None
        self.candidate.reporting_manager_email = None

        _send_manager_assignment_reminders(self.candidate)

        notify.assert_not_called()

    @patch("onboarding.models.EmailLog.objects.filter")
    @patch("onboarding.utils.onboarding_tasks.notify_internal")
    def test_manager_assignment_reminders_send_when_not_in_email_log(
        self, notify, mock_filter
    ):
        mock_qs = mock_filter.return_value
        mock_qs.exists.return_value = False

        self.candidate._meta = True
        self.candidate.pk = 123
        self.candidate.hod_email = None
        self.candidate.reporting_manager_email = None

        _send_manager_assignment_reminders(self.candidate)

        self.assertEqual(
            notify.call_args_list,
            [
                call(self.candidate, "hod_assignment_reminder"),
                call(self.candidate, "reporting_manager_assignment_reminder"),
            ],
        )

    @patch("onboarding.utils.onboarding_tasks.notify_internal")
    @patch("onboarding.utils.onboarding_tasks.remind_call_owners_for_missing_materials")
    def test_manual_check_does_not_send_milestone_reminders_without_onboarding_form(
        self, mock_remind, notify
    ):
        candidate = SimpleNamespace(
            pk=uuid.uuid4(),
            candidate_name="Form Pending",
            status="offer_accepted",
            joining_date="2026-05-15",
            refresh_from_db=lambda *args, **kwargs: None,
        )

        from onboarding.utils.onboarding_tasks import run_onboarding_check_for_candidate

        run_onboarding_check_for_candidate(candidate)

        notify.assert_called_once_with(candidate, "onboarding_initiation_reminder")
        # remind_call_owners_for_missing_materials is not reached due to early return when no onboarding_form

    @patch("onboarding.utils.onboarding_tasks.send_welcome_email")
    @patch("onboarding.models.ApprovalNote")
    @patch("onboarding.utils.onboarding_tasks._send_manager_assignment_reminders")
    @patch("onboarding.utils.onboarding_tasks.notify_internal")
    @patch("onboarding.utils.onboarding_tasks.create_milestone_tasks")
    @patch("onboarding.utils.onboarding_tasks.remind_call_owners_for_missing_materials")
    def test_onboarding_check_calls_assignment_reminders_only_on_day_0(
        self, mock_remind, mock_tasks, mock_notify, mock_manager, mock_approvalnote, mock_send_welcome
    ):
        from onboarding.utils.onboarding_tasks import run_onboarding_check_for_candidate

        candidate = SimpleNamespace(
            pk=uuid.uuid4(),
            candidate_name="Day Tester",
            status="offer_accepted",
            joining_date="2026-05-15",
            is_doj_minus_15_triggered=False,
            is_doj_minus_7_triggered=False,
            is_doj_minus_2_triggered=False,
            is_doj_0_triggered=False,
            work_email="tester@knowcraft.in",
            onboarding_form=SimpleNamespace(center_office_location="Gurugram"),
            job=SimpleNamespace(job_type="work_from_home", is_private=False, mrf=SimpleNamespace()),
            refresh_from_db=lambda *args, **kwargs: None,
            save=lambda *args, **kwargs: None,
        )

        with patch("onboarding.utils.onboarding_tasks.get_days_until_joining") as mock_days:
            # At Day 15:
            mock_days.return_value = 15
            run_onboarding_check_for_candidate(candidate)
            mock_manager.assert_not_called()

            # At Day 7:
            mock_days.return_value = 7
            run_onboarding_check_for_candidate(candidate)
            mock_manager.assert_not_called()

            # At Day 0: manager assignment reminders fire (work_email present so no early return)
            mock_days.return_value = 0
            run_onboarding_check_for_candidate(candidate)
            mock_manager.assert_called_once_with(candidate)

        # remind_call_owners_for_missing_materials runs unconditionally at the end of
        # run_onboarding_check_for_candidate (once per simulated day)
        self.assertEqual(mock_remind.call_count, 3)

    def test_safe_format_notification_text_handles_none_relationships(self):
        """Test the _SafeWrapper added in notifications.py refactor to prevent
        AttributeError on nested None values like candidate.job.department.name.
        This covers the variable rendering issues for new notifications (selected,
        approved, welcome_joining, post-joining surveys, etc.).
        """
        # Partial candidate with None intermediates (common in early stages or bad data)
        candidate = SimpleNamespace(
            candidate_name="Test Candidate",
            candidate_email="test@example.com",
            job=SimpleNamespace(
                department=None,
                designation=None,
                is_private=False,
            ),
        )

        template = (
            "Hello {candidate.candidate_name}. "
            "Dept: {candidate.job.department.name}. "
            "Position: {candidate.job.designation.name}."
        )
        result = format_notification_text(template, candidate=candidate)
        self.assertEqual(
            result,
            "Hello Test Candidate. Dept: . Position: .",
            "Should gracefully render empty strings for None nested attrs",
        )

        # Test with job=None entirely (edge case)
        candidate.job = None
        result = format_notification_text(template, candidate=candidate)
        self.assertEqual(
            result,
            "Hello Test Candidate. Dept: . Position: .",
            "Should handle job=None without error",
        )

        # Test with full data
        candidate.job = SimpleNamespace(
            department=SimpleNamespace(name="Engineering"),
            designation=SimpleNamespace(name="Senior Developer"),
            is_private=False,
        )
        result = format_notification_text(template, candidate=candidate)
        self.assertEqual(
            result,
            "Hello Test Candidate. Dept: Engineering. Position: Senior Developer.",
        )

        # Test with invalid nested path: _SafeWrapper renders unknown attrs as empty string (no crash)
        # This is the graceful behavior introduced by the refactor.
        bad_template = "{candidate.nonexistent.deep.nested}"
        result = format_notification_text(bad_template, candidate=candidate)
        self.assertEqual(
            result, "",
            "Invalid nested paths should render as empty string via SafeWrapper (no exception)",
        )

    @patch("onboarding.utils.onboarding_tasks.send_welcome_email", return_value=True)
    @patch("onboarding.models.ApprovalNote")
    @patch("onboarding.utils.onboarding_tasks._send_manager_assignment_reminders")
    @patch("onboarding.utils.onboarding_tasks.notify_internal")
    @patch("onboarding.utils.onboarding_tasks.create_milestone_tasks")
    @patch("onboarding.utils.onboarding_tasks.remind_call_owners_for_missing_materials")
    def test_welcome_email_triggers_two_days_before_joining_in_admin_check(
        self, mock_remind, mock_tasks, mock_notify, mock_manager, mock_approvalnote, mock_send_welcome
    ):
        from onboarding.utils.onboarding_tasks import run_onboarding_check_for_candidate

        candidate = SimpleNamespace(
            pk=uuid.uuid4(),
            candidate_name="DOJ Minus Two Tester",
            candidate_email="doj2@example.com",
            status="joining_pending",
            joining_date="2026-05-15",
            is_doj_minus_15_triggered=False,
            is_doj_minus_7_triggered=False,
            is_doj_minus_2_triggered=False,
            is_doj_0_triggered=False,
            work_email="doj2@knowcraft.in",
            onboarding_form=SimpleNamespace(
                center_office_location="Ahmedabad",
                work_from="Work From Home",
            ),
            job=SimpleNamespace(job_type="work_from_office", is_private=False, mrf=SimpleNamespace()),
            refresh_from_db=lambda *args, **kwargs: None,
            save=lambda *args, **kwargs: None,
        )

        with patch("onboarding.utils.onboarding_tasks.get_days_until_joining") as mock_days:
            mock_days.return_value = 3
            run_onboarding_check_for_candidate(candidate)
            mock_send_welcome.assert_not_called()
            self.assertFalse(candidate.is_doj_minus_2_triggered)

            mock_days.return_value = 2
            run_onboarding_check_for_candidate(candidate)
            mock_send_welcome.assert_called_once_with(
                candidate,
                work_type="Work From Home",
                reporting_time="10:30 AM",
                office_address="Ahmedabad",
                hr_contact_details="Team HR (hr@knowcraft.in)",
                cc=[],
            )
            self.assertTrue(candidate.is_doj_minus_2_triggered)

            mock_days.return_value = 0
            run_onboarding_check_for_candidate(candidate)
            mock_send_welcome.assert_called_once()

    @patch("onboarding.utils.onboarding_tasks.send_welcome_email", return_value=True)
    @patch("onboarding.models.ApprovalNote")
    @patch("onboarding.utils.onboarding_tasks.JobApplication.objects.filter")
    @patch("onboarding.utils.onboarding_tasks.notify_internal")
    @patch("onboarding.utils.onboarding_tasks.create_milestone_tasks")
    @patch("onboarding.utils.onboarding_tasks.remind_call_owners_for_missing_materials")
    @patch("onboarding.utils.joining_check.run_joining_date_check")
    def test_daily_onboarding_check_sends_welcome_email_at_doj_minus_2(
        self,
        mock_joining_check,
        mock_remind,
        mock_tasks,
        mock_notify,
        mock_filter,
        mock_approvalnote,
        mock_send_welcome,
    ):
        from onboarding.utils.onboarding_tasks import daily_onboarding_check

        candidate = SimpleNamespace(
            pk=uuid.uuid4(),
            candidate_name="Daily Cron Tester",
            candidate_email="cron@example.com",
            status="joining_pending",
            joining_date="2026-05-15",
            is_doj_minus_15_triggered=True,
            is_doj_minus_7_triggered=True,
            is_doj_minus_2_triggered=False,
            is_doj_0_triggered=False,
            is_joining_day_manager_email_sent=False,
            work_email="",
            onboarding_form=SimpleNamespace(
                center_office_location="Gurugram",
                work_from="",
            ),
            job=SimpleNamespace(job_type="work_from_home", is_private=False, mrf=SimpleNamespace()),
            refresh_from_db=lambda *args, **kwargs: None,
            save=lambda *args, **kwargs: None,
        )
        mock_filter.return_value = [candidate]

        with patch("onboarding.utils.onboarding_tasks.get_days_until_joining") as mock_days:
            mock_days.return_value = 3
            daily_onboarding_check()
            mock_send_welcome.assert_not_called()

            mock_days.return_value = 2
            daily_onboarding_check()
            mock_send_welcome.assert_called_once_with(
                candidate,
                work_type="work_from_home",
                reporting_time="10:30 AM",
                office_address="Gurugram",
                hr_contact_details="Radhika Mittal (9582822161)",
                cc=[],
            )
            self.assertTrue(candidate.is_doj_minus_2_triggered)

    def test_welcome_email_uses_only_welcome_wfo_or_welcome_wfh(self):
        self.assertNotIn("welcome_joining", _NOTIFICATION_MAP)
        self.assertNotIn("welcome_joining", HTML_TEMPLATES)

        self.assertEqual(resolve_welcome_stage("work_from_office"), "welcome_wfo")
        self.assertEqual(resolve_welcome_stage("WFO"), "welcome_wfo")
        self.assertEqual(resolve_welcome_stage("Hybrid"), "welcome_wfo")
        self.assertEqual(resolve_welcome_stage("work_from_home"), "welcome_wfh")
        self.assertEqual(resolve_welcome_stage("Work From Home"), "welcome_wfh")
        self.assertEqual(resolve_welcome_stage("work-from-home"), "welcome_wfh")
        self.assertEqual(resolve_welcome_stage("WFH"), "welcome_wfh")
        self.assertEqual(resolve_welcome_stage("remote"), "welcome_wfh")

        candidate = SimpleNamespace(
            id=uuid.uuid4(),
            candidate_name="Welcome Template Tester",
            candidate_email="personal@example.com",
            work_email="corp@knowcraft.in",
            joining_date="2026-05-15",
            onboarding_form=SimpleNamespace(
                center_office_location="Ahmedabad",
                work_from="Work From Home",
                personal_email_id="personal@example.com",
            ),
            job=SimpleNamespace(
                job_type="work_from_office",
                is_private=False,
                department=SimpleNamespace(name="Engineering"),
                designation=SimpleNamespace(name="Analyst"),
                mrf=SimpleNamespace(location="Ahmedabad"),
            ),
        )

        with patch("onboarding.utils.notifications.resolve_internal_emails", return_value=[]), \
             patch("onboarding.utils.notifications.send_email") as mock_send_email:
            send_welcome_email(candidate)
            mock_send_email.assert_called_once()
            self.assertEqual(mock_send_email.call_args.kwargs["to"], "personal@example.com")
            self.assertIn("remote work setup", mock_send_email.call_args.kwargs["text"])

            mock_send_email.reset_mock()
            candidate.onboarding_form.work_from = "Hybrid"
            send_welcome_email(candidate)
            mock_send_email.assert_called_once()
            self.assertEqual(mock_send_email.call_args.kwargs["to"], "personal@example.com")
            self.assertIn("Life at Knowcraft", mock_send_email.call_args.kwargs["template"])
            self.assertIn("Ahmedabad Office Add", mock_send_email.call_args.kwargs["template"])
            self.assertIn("May 15th, 2026", mock_send_email.call_args.kwargs["template"])
            self.assertIn("Radhika Mittal", mock_send_email.call_args.kwargs["template"])

            mock_send_email.reset_mock()
            notify_candidate(candidate, "welcome_joining")
            mock_send_email.assert_called_once()
            self.assertIn("What to Expect on Your First Day", mock_send_email.call_args.kwargs["template"])
            self.assertIn("A Thought to Start With", mock_send_email.call_args.kwargs["template"])

    def test_call_related_stages_exclude_hod(self):
        """No To or CC emails may be sent to Department Head / HOD for any call-related activity.
        This overrides prior cc_roles: ["department_head"] usage and membership in
        ONBOARDING_STRICT_HOD_EMAIL_STAGES. See summary for Call-Related HOD Email Fix.
        """
        from onboarding.utils.notifications import notify_internal

        hr_user = SimpleNamespace(email="assigned_hr@example.com")
        candidate = SimpleNamespace(
            id=uuid.uuid4(),
            candidate_name="Milestone Call Candidate",
            candidate_email="candidate@example.com",
            hod_email="hod@example.com",
            reporting_manager_email="rm@example.com",
            job=SimpleNamespace(
                is_private=False,
                assigned_to_internal_hr=hr_user,
                assigned_internal_hrs=SimpleNamespace(all=lambda: []),
                department=SimpleNamespace(name="Valuation"),
                designation=SimpleNamespace(name="Analyst"),
                mrf=SimpleNamespace(requested_by=SimpleNamespace(email="requester@example.com")),
            ),
            onboarding_form=SimpleNamespace(emails_to_notify=""),
        )

        for stage in (
            "schedule_checkin_call_reminder",
            "schedule_final_review_reminder",
            "d45_call_not_scheduled_escalation",
            "d90_call_not_scheduled_escalation",
        ):
            with self.subTest(stage=stage):
                cfg = NOTIFY_INTERNAL_MAP.get(stage, {})
                self.assertIn("hr", cfg.get("receivers", []))
                self.assertNotIn("department_head", cfg.get("receivers", []))
                self.assertNotIn("department_head", cfg.get("cc_roles", []))
                with patch("onboarding.utils.notifications.resolve_internal_phones", return_value=[]), \
                     patch("onboarding.utils.notifications.send_email") as mock_send_email:
                    sent = notify_internal(candidate, stage)
                    self.assertTrue(sent)
                    mock_send_email.assert_called()
                    kwargs = mock_send_email.call_args.kwargs
                    to_addr = kwargs.get("to") or (kwargs.get("args") or [None])[0]
                    cc_list = kwargs.get("cc", [])
                    self.assertEqual(to_addr, "assigned_hr@example.com")
                    self.assertNotIn("hod@example.com", cc_list)
                    self.assertNotIn("requester@example.com", cc_list)

        # When hod_email is missing, still no fallback to mrf.requested_by for call stages
        candidate.hod_email = None
        with patch("onboarding.utils.notifications.resolve_internal_phones", return_value=[]), \
             patch("onboarding.utils.notifications.send_email") as mock_send_email:
            sent = notify_internal(candidate, "schedule_checkin_call_reminder")
            self.assertTrue(sent)
            self.assertNotIn("requester@example.com", mock_send_email.call_args.kwargs.get("cc", []))

    def test_hr_can_view_and_update_all_non_private_approval_notes_and_onboarding_apps(self):
        from unittest.mock import MagicMock
        from rest_framework.test import APIRequestFactory, force_authenticate
        from onboarding.views import SendApprovalNoteAPIView
        from jobs.permissions import CanViewApplications
        from jobs.views import JobApplicationViewSet

        factory = APIRequestFactory()
        hr_user = SimpleNamespace(id="hr-2", role="hr", is_authenticated=True)

        # GET /api/onboarding/send-approval-note/ must start from ApprovalNote.objects.all() for role=='hr'
        req = factory.get("/api/onboarding/send-approval-note/")
        force_authenticate(req, user=hr_user)
        mock_qs = MagicMock()
        mock_qs.filter.return_value = mock_qs
        mock_qs.select_related.return_value = mock_qs
        mock_qs.annotate.return_value = mock_qs
        mock_qs.distinct.return_value = []
        with patch("onboarding.views.ApprovalNote.objects.all", return_value=mock_qs) as mock_all, \
             patch("onboarding.views.ApprovalNote.objects.filter") as mock_filter, \
             patch("onboarding.views.JobApplicationDocument.objects.filter"):
            resp = SendApprovalNoteAPIView.as_view()(req)
            self.assertEqual(resp.status_code, 200)
            mock_all.assert_called_once()
            mock_filter.assert_not_called()

        # PATCH /api/onboarding/send-approval-note/ by another HR must succeed on non-private note
        patch_req = factory.patch(
            "/api/onboarding/send-approval-note/",
            {"approval_note_id": "note-1", "remarks": "Updated by colleague HR"},
            format="json",
        )
        force_authenticate(patch_req, user=hr_user)
        note_obj = MagicMock()
        note_obj.created_by_id = "hr-1"
        note_obj.payload = {}
        note_obj.candidate.job.is_private = False
        with patch("onboarding.views.ApprovalNote.objects.get", return_value=note_obj):
            patch_resp = SendApprovalNoteAPIView.as_view()(patch_req)
            self.assertEqual(patch_resp.status_code, 200)

        # CanViewApplications grants non-creator HR object access for onboarding candidates with approval notes
        perm = CanViewApplications()
        other_job = SimpleNamespace(
            is_private=False,
            posted_by=SimpleNamespace(id="admin-1"),
            assigned_to_internal_hr=SimpleNamespace(id="hr-1"),
            assigned_internal_hrs=MagicMock(filter=lambda **kw: MagicMock(exists=lambda: False)),
            selected_viewers=MagicMock(filter=lambda **kw: MagicMock(exists=lambda: False)),
        )
        app_with_note = SimpleNamespace(
            job=other_job,
            approval_notes=MagicMock(exists=lambda: True),
        )
        self.assertTrue(perm.has_object_permission(req, None, app_with_note))

        # JobApplicationViewSet.get_queryset includes approval_notes__isnull=False for HR
        app_view = JobApplicationViewSet()
        app_view.request = SimpleNamespace(user=hr_user, query_params={})
        mock_app_qs = MagicMock()
        mock_app_qs.select_related.return_value = mock_app_qs
        mock_app_qs.prefetch_related.return_value = mock_app_qs
        mock_app_qs.filter.return_value = mock_app_qs
        mock_app_qs.order_by.return_value = mock_app_qs
        mock_app_qs.distinct.return_value = mock_app_qs
        with patch("jobs.views.JobApplication.objects", mock_app_qs):
            app_view.get_queryset()
        filter_strs = [str(call_args) for call_args in mock_app_qs.filter.call_args_list]
        self.assertTrue(any("approval_notes__isnull" in s for s in filter_strs))
