"""Laboratory setup and records review at the staff Dashboard."""

from accounts.roles import REVIEW_CAPABILITY

from .dashboards import Dashboard, Part, Row, Section


def _admin(reading):
    return "admin" in reading.roles


def _reviewer(reading):
    return bool(reading.roles and REVIEW_CAPABILITY in reading.capabilities)


def _teams(reading):
    from teams.views import team_list_query

    return team_list_query(reading.user)


def _open_work(reading):
    from teams.views import open_work_condition

    return open_work_condition(reading.user, roles=reading.roles)


def _categories(reading):
    from taxonomy.views import category_list_query

    return category_list_query(reading.user)


def _certificates(reading):
    from core.lab_profile_views import certificate_list_query

    return certificate_list_query(reading.user, reading.today)


def _certificate_end(choice):
    from core.lab_profile import certificate_end_condition

    return lambda reading: certificate_end_condition(reading.today, choice)


def _scheduler(reading, params):
    from jobs import selectors

    state, latest = selectors.scheduler_status(selectors.job_rows(), reading.now)
    counts = selectors.notice_counts(reading.user, reading.now)
    return {"state": state, "latest": latest, "attention": counts["attention"]}


def _audit_due(reading, params):
    from audit_review.reviews import due_status

    return {"audit": due_status(reading.today)}


def _emergency_uses(reading):
    from audit_review.emergency_views import uses_list_query

    return uses_list_query(reading.user)


def _unused_accounts(reading):
    from audit_review.access_report import period
    from audit_review.access_views import unused_list_query

    return unused_list_query(reading.user, period().days, reading.now)


def boards():
    return (
        Dashboard(
            key="laboratory-setup",
            title="Laboratory setup",
            sections=(
                Section(
                    "setup",
                    "Setup to check",
                    (
                        Row(
                            key="teams-without-active-members",
                            label="Active teams without an active staff member",
                            area="setup",
                            route="teams:team-list",
                            params=lambda reading: {
                                "active": "yes",
                                "staffing": "no-active-member",
                            },
                            query=_teams,
                            definition=lambda reading: (
                                "Active teams with no member who has an active staff account and a "
                                "laboratory role. Open or waiting tickets count only tickets you "
                                "can read, across those teams."
                            ),
                            icon="people",
                            tone="warning",
                            unit=("team", "teams"),
                            audience=_admin,
                            parts=(
                                Part(
                                    "tickets",
                                    ("open or waiting ticket", "open or waiting tickets"),
                                    _open_work,
                                    tone="warning",
                                    count_field="requests__pk",
                                    show_zero=True,
                                ),
                            ),
                            status="Needs a staff member",
                        ),
                        Row(
                            key="categories-without-target",
                            label="Active categories without a service target",
                            area="setup",
                            route="taxonomy:category-list",
                            params=lambda reading: {"service_target": "missing"},
                            query=_categories,
                            definition=lambda reading: (
                                "Active categories in active groups with no active target at the "
                                "category's default priority. It checks the category, its group, "
                                "and targets for any category, including targets for any priority."
                            ),
                            icon="tag",
                            tone="warning",
                            unit=("category", "categories"),
                            audience=_admin,
                            status="No target at the default priority",
                        ),
                        Row(
                            key="certificates-ending",
                            label="Certificates expired or ending within 90 days",
                            area="setup",
                            route="lab-profile",
                            fragment="certificates-heading",
                            link_parts=True,
                            params=lambda reading: {"certificates": "ending"},
                            query=_certificates,
                            definition=lambda reading: (
                                "Certificates with a recorded end date on or before the day 90 "
                                "days from today. A certificate stays valid on its last day. "
                                "Certificates with no end date are excluded."
                            ),
                            icon="file-earmark-text",
                            tone="warning",
                            unit=("certificate", "certificates"),
                            audience=_admin,
                            parts=(
                                Part(
                                    "expired",
                                    "expired",
                                    _certificate_end("expired"),
                                    {"certificates": "expired"},
                                ),
                                Part(
                                    "ending_soon",
                                    "ending soon",
                                    _certificate_end("ending-soon"),
                                    {"certificates": "ending-soon"},
                                    tone="warning",
                                ),
                            ),
                        ),
                    ),
                ),
            ),
            audience=_admin,
            empty="Every routing and certificate check is clear.",
            details=_scheduler,
            template="core/dashboard_scheduled_jobs.html",
        ),
        Dashboard(
            key="records-review",
            title="Records review",
            sections=(
                Section(
                    "records",
                    "Access to review",
                    (
                        Row(
                            key="emergency-uses-waiting",
                            label="Emergency access waiting for review",
                            area="records_review",
                            route="access_review:emergency",
                            params=lambda reading: {"status": "waiting"},
                            query=_emergency_uses,
                            definition=lambda reading: (
                                "Uses of emergency access that ended without a review. The oldest "
                                "is measured from when the use started. A different reviewer "
                                "reviews your own use."
                            ),
                            icon="shield-lock",
                            tone="warning",
                            unit=("use", "uses"),
                            audience=_reviewer,
                            oldest=lambda reading: "started_at",
                            oldest_label="Oldest use",
                        ),
                        Row(
                            key="unused-accounts",
                            label="Unused accounts",
                            area="records_review",
                            route="access_review:unused",
                            params=lambda reading: {},
                            query=_unused_accounts,
                            definition=lambda reading: (
                                "Active staff and portal accounts whose last sign-in, or creation "
                                "if they never signed in, is older than the laboratory's unused "
                                "account period. Scheduled jobs and Automation rules are excluded. "
                                "When no period has been set, the list is off."
                            ),
                            icon="person-circle",
                            tone="warning",
                            unit=("account", "accounts"),
                            audience=_reviewer,
                            status="Past the unused account period",
                        ),
                    ),
                ),
            ),
            audience=_reviewer,
            empty="No emergency access uses or unused accounts are listed.",
            details=_audit_due,
            template="core/dashboard_audit_due.html",
        ),
    )
