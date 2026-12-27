from django.conf import settings
from django.contrib import admin
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, resolve_url
from django.urls import include, path
from django.views.decorators.cache import never_cache

from accounts import (
    compromised,
    enrolment,
    language,
    session_views,
    staff_sso_views,
    time_zone,
)
from core import (
    announcement_views,
    change_reason_views,
    dashboard_settings_views,
    lab_profile_views,
    lookups,
    menu_defaults_views,
    preferences,
    reveal_confirmation_views,
    security_settings_views,
    signature_policy_views,
    views,
)
from desk.notification_views import email_notices
from locations import views as location_views


@never_cache
def admin_login(request, extra_context=None):
    """Send admin sign-in to the application's sign-in page.

    Django's own admin login accepts a password alone, so it would skip the sign-in rate limits
    and an enrolled second factor. It is never called: anonymous visitors go to the normal
    sign-in, and a signed-in account either may use the admin or is refused.
    """
    if not request.user.is_authenticated:
        target = request.GET.get("next") or resolve_url("admin:index")
        return redirect_to_login(target, resolve_url(settings.LOGIN_URL))
    if request.user.is_active and request.user.is_staff:
        return redirect("admin:index")
    raise PermissionDenied


admin.site.login = admin_login

urlpatterns = [
    path("record-history/", include("core.record_history_urls")),
    path("", include("ticket_mail.routes")),
    path("api/v1/", include("inbound.urls")),
    path("setup/systems/inbound/", include("inbound.admin_urls")),
    path("setup/systems/webhooks/", include("webhooks.urls")),
    path("", include("assistants.urls")),
    path("", views.dashboard, name="dashboard"),
    path(
        "dashboard/settings/",
        dashboard_settings_views.dashboard_settings_edit,
        name="dashboard-settings",
    ),
    path("menu-defaults/", menu_defaults_views.menu_defaults_edit, name="menu-defaults"),
    path("health/", views.health, name="health"),
    path("whats-new/", views.whats_new, name="whats-new"),
    path("account/time-zone/", time_zone.time_zone, name="account-time-zone"),
    path("account/language/", language.language, name="account-language"),
    path("account/notices/", email_notices, name="email-notices"),
    path("account/session/", session_views.session_status, name="account-session"),
    path(
        "account/session/continue/",
        session_views.session_continue,
        name="account-session-continue",
    ),
    path("account/session/keep/", session_views.keep_typing, name="account-session-keep"),
    path("account/second-factor/", enrolment.enrolment_page, name="account-second-factor"),
    path("account/new-password/", compromised.new_password_page, name="account-new-password"),
    path("account/sessions/", session_views.sessions_page, name="account-sessions"),
    path("account/sign-ins/", session_views.sign_in_history_page, name="account-sign-ins"),
    path(
        "account/confirm-reveal/",
        reveal_confirmation_views.confirm_before_reveal,
        name="account-confirm-reveal",
    ),
    path(
        "account/sessions/others/sign-out/",
        session_views.sign_out_other_sessions,
        name="account-sessions-sign-out-others",
    ),
    path(
        "account/sessions/<uuid:session_id>/sign-out/",
        session_views.sign_out_session,
        name="account-session-sign-out",
    ),
    path("lab/record-retention/", views.record_retention, name="record-retention"),
    path("lab/record-retention/", include("retention.urls")),
    path("lab/announcements/", announcement_views.announcement_list, name="announcement-list"),
    path(
        "lab/announcements/new/",
        announcement_views.announcement_edit,
        name="announcement-create",
    ),
    path(
        "lab/announcements/<int:pk>/",
        announcement_views.announcement_edit,
        name="announcement-edit",
    ),
    path(
        "lab/announcements/<int:pk>/withdraw/",
        announcement_views.announcement_withdraw,
        name="announcement-withdraw",
    ),
    path("lab/scheduled-jobs/", include("jobs.urls")),
    path("lab/profile/", location_views.original_profile),
    path(
        "setup/locations/laboratories/<int:laboratory_id>/",
        lab_profile_views.lab_profile,
        name="lab-profile",
    ),
    path(
        "setup/locations/laboratories/<int:laboratory_id>/contact-details/",
        lab_profile_views.lab_profile_edit,
        name="lab-profile-edit",
    ),
    path(
        "setup/locations/laboratories/<int:laboratory_id>/logo/",
        lab_profile_views.lab_logo_edit,
        name="lab-logo-edit",
    ),
    path(
        "setup/locations/laboratories/<int:laboratory_id>/logo/remove/",
        lab_profile_views.lab_logo_remove,
        name="lab-logo-remove",
    ),
    path(
        "lab/profile/logo/<str:sha256>/",
        lab_profile_views.lab_logo_image,
        name="lab-logo-image",
    ),
    path(
        "setup/locations/laboratories/<int:laboratory_id>/certificates/new/",
        lab_profile_views.lab_certificate_edit,
        name="lab-certificate-create",
    ),
    path(
        "setup/locations/laboratories/<int:laboratory_id>/certificates/<int:pk>/",
        lab_profile_views.lab_certificate_edit,
        name="lab-certificate-edit",
    ),
    path(
        "setup/locations/laboratories/<int:laboratory_id>/certificates/<int:pk>/remove/",
        lab_profile_views.lab_certificate_remove,
        name="lab-certificate-remove",
    ),
    path(
        "setup/locations/laboratories/<int:laboratory_id>/certificates/files/<int:file_id>/",
        lab_profile_views.lab_certificate_file,
        name="lab-certificate-file",
    ),
    path("lab/modules/<slug:key>/", lab_profile_views.lab_module, name="lab-module"),
    path(
        "setup/locations/laboratories/<int:laboratory_id>/contacts/<slug:kind>/",
        lab_profile_views.lab_contact_edit,
        name="lab-contact-edit",
    ),
    path(
        "lab/security/",
        security_settings_views.security_settings_page,
        name="security-settings",
    ),
    path("lab/security/reasons/", change_reason_views.reason_list, name="change-reason-list"),
    path("lab/security/reasons/new/", change_reason_views.reason_form, name="change-reason-create"),
    path(
        "lab/security/reasons/<int:pk>/", change_reason_views.reason_form, name="change-reason-edit"
    ),
    path(
        "lab/security/signing-policy/",
        signature_policy_views.signing_policy_edit,
        name="signing-policy-edit",
    ),
    path(
        "lab/security/second-factor/",
        security_settings_views.second_factor_edit,
        name="second-factor-edit",
    ),
    path(
        "lab/security/reveal-confirmation/",
        security_settings_views.reveal_confirmation_edit,
        name="reveal-confirmation-edit",
    ),
    path(
        "lab/security/sessions/<slug:audience>/",
        security_settings_views.session_limits_edit,
        name="session-limits-edit",
    ),
    path("ready/", views.ready, name="ready"),
    path("lookups/<slug:name>/", lookups.lookup, name="lookup"),
    path("preferences/", preferences.preference, name="preference"),
    # allauth's pages that change the person's sign-in factors, at its paths and names, with the
    # audit event and the email notice in the change's transaction (accounts.mfa_views).
    path("accounts/2fa/", include("accounts.mfa_urls")),
    path("accounts/staff/sign-in/", staff_sso_views.begin, name="staff_sso_begin"),
    path("accounts/staff/callback/", staff_sso_views.callback, name="staff_sso_callback"),
    path("accounts/", include("allauth.urls")),
    path("admin/", admin.site.urls),
    path("clients/", include("clients.urls")),
    path("client-notices/", include("client_notices.urls")),
    path("portal/", include("clients.portal_urls")),
    path("requests/", include("desk.urls")),
    path("teams/", include("teams.urls")),
    path("setup/rules/", include("routing.urls")),
    path("setup/rule-tables/", include("decision_tables.urls")),
    path("setup/locations/", include("locations.urls")),
    path("setup/region-access/", include("region_access.urls")),
    path("setup/categories/", include("taxonomy.urls")),
    path("setup/service-levels/", include("service_levels.urls")),
    path("setup/systems/", include("links.urls")),
    path("import/", include("dataimport.urls")),
    path("links/", include("links.record_urls")),
    # Request forms
    path("approvals/", include("approvals.urls")),
    path("client-approvals/", include("approvals.client_urls")),
    path("task-work/", include("ticket_tasks.urls")),
    path("time/", include("work_time.urls")),
    path("due/", include("due.urls")),
    path("setup/ticket-tags/", include("desk.tagging.urls")),
    path("setup/problem-reasons/", include("desk.problem_reasons.urls")),
    path("setup/reply-templates/", include("desk.reply_templates.urls")),
    path("setup/request-forms/", include("request_forms.urls")),
    path("request-forms/", include("request_forms.request_urls")),
    path("portal/forms/", include("request_forms.portal_urls")),
    path("attachments/", include("attachments.urls")),
    # Optional modules (core.modules): their pages answer 404 while the module is off.
    # Optional module: its addresses are Not found while it is off (core.modules).
    path("quality/", include("nonconformance.urls")),
    path("documents/", include("documents.urls")),
    path("training/", include("training.urls")),
    path("audits/", include("internal_audits.urls")),
    path("management-reviews/", include("management_reviews.urls")),
    path("checklists/", include("checklists.urls")),
    path("equipment/", include("equipment.urls")),
    path("inventory/", include("inventory.urls")),
    path("agreements/", include("agreements.urls")),
    path("pickups/", include("pickups.urls")),
    path("continuity/", include("continuity.urls")),
    path("validation/", include("labeval.urls")),
    path("privacy/", include("privacy.urls")),
    path("audit-review/", include("audit_review.urls")),
    path("access-review/", include("audit_review.access_urls")),
]
