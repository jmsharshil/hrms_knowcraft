"""
Onboarding task email notification regression tests.

Place this file at:
    onboarding/test_onboarding_task_emails.py

Run from the Django project root:
    py manage.py test onboarding.test_onboarding_task_emails -v 2

These tests mock send_email(), so they NEVER send real emails.
They exercise the real create_task()/create_milestone_tasks() logic while
mocking the database objects and recipient resolver.
"""

from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from onboarding.utils.task_generation import create_task, create_milestone_tasks


@override_settings(ONBOARDING_DEBUG_MINUTES=False)
class OnboardingTaskEmailNotificationTests(SimpleTestCase):
    def setUp(self):
        self.task_list = SimpleNamespace(id="task-list-1")
        self.task = SimpleNamespace(
            id="task-1",
            title="Mock onboarding task",
            due_date=None,
        )
        self.hr_user = SimpleNamespace(email="hr.assignee@example.com")
        self.app = SimpleNamespace(
            id="application-1",
            candidate_name="Notification Test Candidate",
            job=SimpleNamespace(
                job_type="work_from_office",
                assigned_to_internal_hr=self.hr_user,
            ),
            bond_required=False,
        )

        self.patches = [
            patch(
                "onboarding.utils.task_generation.get_or_create_task_list",
                return_value=(self.task_list, True),
            ),
            patch(
                "onboarding.utils.task_generation.OnboardingTask.objects.get_or_create",
                return_value=(self.task, True),
            ),
            patch("onboarding.utils.task_generation.send_email"),
            patch(
                "onboarding.utils.notifications.resolve_internal_emails",
                return_value=[
                    "hr.assignee@example.com",
                    "hr.manager@example.com",
                ],
            ),
            patch(
                "onboarding.utils.cc_rules.normalize_single_recipient_and_cc",
                side_effect=self._normalize_recipients,
            ),
        ]
        self.mocks = [p.start() for p in self.patches]
        (
            self.mock_task_list,
            self.mock_task_get_or_create,
            self.mock_send_email,
            self.mock_resolve_hrs,
            self.mock_normalize,
        ) = self.mocks

    @staticmethod
    def _normalize_recipients(primary, others, **kwargs):
        primary = (primary or "").strip()
        seen = set()
        cc = []
        for address in others or []:
            address = (address or "").strip()
            key = address.lower()
            if address and key != primary.lower() and key not in seen:
                seen.add(key)
                cc.append(address)
        return primary, cc

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()

    def _create(self, title, team, list_created=True, task_created=True):
        self.mock_task_list.return_value = (self.task_list, list_created)
        self.mock_task_get_or_create.return_value = (self.task, task_created)
        self.task.title = title
        return create_task(self.app, title, team=team)

    def _assert_one_email(self, expected_to):
        self.mock_send_email.assert_called_once()
        kwargs = self.mock_send_email.call_args.kwargs

        self.assertEqual(kwargs["to"], expected_to)
        self.assertEqual(kwargs["event"], "onboarding_task_created")
        self.assertEqual(kwargs["email_type"], "internal")
        self.assertFalse(kwargs["use_default_cc"])
        self.assertIn("subject", kwargs)
        self.assertIn("text", kwargs)
        self.assertIn("template", kwargs)

        cc = kwargs.get("cc") or []
        self.assertNotIn(expected_to.lower(), [x.lower() for x in cc])
        self.assertEqual(
            len(cc),
            len({address.lower() for address in cc}),
            "CC contains duplicate email addresses",
        )

    def test_it_task_sends_one_email_to_it_support(self):
        self._create("Procure laptop", "it")
        self._assert_one_email("itsupport@knowcraft.in")

    def test_hr_task_sends_one_email_to_assigned_internal_hr(self):
        self._create("Generate statutory documents", "hr")
        self._assert_one_email("hr.assignee@example.com")

    def test_admin_task_sends_one_email_to_assigned_internal_hr(self):
        self._create("Prepare ID card", "admin")
        self._assert_one_email("hr.assignee@example.com")

    def test_new_task_on_existing_task_list_still_sends_email(self):
        # Regression: list_created=False must not suppress a new task email.
        self._create(
            "New task on existing list",
            "it",
            list_created=False,
            task_created=True,
        )
        self._assert_one_email("itsupport@knowcraft.in")

    def test_preexisting_task_does_not_send_duplicate_email(self):
        self._create(
            "Already-created task",
            "it",
            list_created=False,
            task_created=False,
        )
        self.mock_send_email.assert_not_called()

    def test_task_without_team_does_not_send_email(self):
        self._create("Unassigned task", None)
        self.mock_send_email.assert_not_called()

    def test_all_office_milestones_send_one_email_per_new_task(self):
        milestones = [
            "DOJ_MINUS_15",
            "DOJ_MINUS_7",
            "DOJ_0_DOCS",
            "DOJ_PLUS_1_ESIGN_REMINDER",
            "DOJ_PLUS_7_BGV",
            "DOJ_PLUS_30_SURVEY",
            "DOJ_PLUS_45_CHECKIN",
            "DOJ_PLUS_90_FINAL",
        ]

        # First list creation, then every later milestone reuses the list.
        self.mock_task_list.side_effect = [
            (self.task_list, True)
        ] + [
            (self.task_list, False)
            for _ in range(10)
        ]
        self.mock_task_get_or_create.return_value = (self.task, True)

        joining_date = date(2026, 12, 18)
        for milestone in milestones:
            create_milestone_tasks(self.app, milestone, joining_date)

        # Office workflow: 1 + 2 + 2 + 1 + 1 + 1 + 1 + 2 = 11 tasks.
        expected = 11
        self.assertEqual(self.mock_task_get_or_create.call_count, expected)
        self.assertEqual(self.mock_send_email.call_count, expected)

        for email_call in self.mock_send_email.call_args_list:
            self.assertEqual(
                email_call.kwargs["event"],
                "onboarding_task_created",
            )

    def test_remote_milestones_send_email_for_each_new_task(self):
        self.app.job.job_type = "work_from_home"
        self.mock_task_list.return_value = (self.task_list, False)
        self.mock_task_get_or_create.return_value = (self.task, True)

        create_milestone_tasks(
            self.app, "DOJ_MINUS_15", date(2026, 12, 18)
        )
        create_milestone_tasks(
            self.app, "DOJ_MINUS_7", date(2026, 12, 18)
        )

        # Remote workflow: laptop + VPN + laptop dispatch confirmation.
        self.assertEqual(self.mock_task_get_or_create.call_count, 3)
        self.assertEqual(self.mock_send_email.call_count, 3)

    def test_notification_contains_task_details(self):
        self._create("Verify task details", "hr")

        kwargs = self.mock_send_email.call_args.kwargs
        self.assertIn("Verify task details", kwargs["text"])
        self.assertIn("Verify task details", kwargs["template"])
        self.assertIn("HR", kwargs["text"])

    def test_cc_contains_other_hr_without_repeating_primary(self):
        self._create("Check CC recipients", "hr")

        kwargs = self.mock_send_email.call_args.kwargs
        self.assertEqual(kwargs["to"], "hr.assignee@example.com")
        self.assertIn("hr.manager@example.com", kwargs["cc"])
        self.assertNotIn("hr.assignee@example.com", kwargs["cc"])
