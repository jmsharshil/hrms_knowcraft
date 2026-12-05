from types import SimpleNamespace
import uuid
from unittest.mock import call, patch

from django.test import SimpleTestCase

from onboarding.utils.notifications import (
    NOTIFY_INTERNAL_MAP,
    resolve_internal_emails,
    format_notification_text,
)
from onboarding.utils.onboarding_tasks import (
    _send_manager_assignment_reminders,
    remind_call_owners_for_missing_materials,
)

from onboarding.utils.templates import NOTIFY_INTERNAL_HTML_TEMPLATES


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
