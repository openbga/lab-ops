"""Editing surface metadata for progressive enhancement, never authorization policy."""

import re
from dataclasses import dataclass
from functools import cache

from django.urls import URLResolver, get_resolver

# Dedicated editing pages only. Record pages with inline actions remain record pages.
FORM_SURFACES = {
    "labeval:system-create": "lg",
    "labeval:system-owner": "lg",
    "labeval:version-add": "lg",
    "labeval:version-withdraw": "lg",
    "labeval:risk-add": "lg",
    "labeval:risk-retire": "lg",
    "labeval:record-unlink": "lg",
    "labeval:exception-add": "lg",
    "labeval:exception-resolve": "lg",
    "labeval:readiness-add": "lg",
    "labeval:readiness-answer": "lg",
    "labeval:release-sign": "lg",
    "labeval:release-confirm": "lg",
    "labeval:change-add": "lg",
    "labeval:change-waive": "lg",
    "labeval:change-validate": "lg",
    "labeval:review-interval": "lg",
    "labeval:review-sign": "lg",
    "labeval:record-link": "lg",
    "labeval:system-retire": "lg",
    "labeval:plan-create": "lg",
    "labeval:plan-edit": "lg",
    "labeval:plan-approve": "lg",
    "labeval:requirement-add": "lg",
    "labeval:requirement-edit": "lg",
    "labeval:requirement-remove": "lg",
    "labeval:test-add": "lg",
    "labeval:run-add": "lg",
    "labeval:run-correct": "lg",
    "clients:client-create": "lg",
    "clients:client-edit": "lg",
    "clients:contact-create": "lg",
    "clients:contact-edit": "lg",
    "clients:site-create": "lg",
    "clients:site-edit": "lg",
    "clients:portal-access-edit": "lg",
    "announcement-create": "lg",
    "announcement-edit": "lg",
    "lab-profile-edit": "lg",
    "lab-logo-edit": "lg",
    "lab-certificate-create": "lg",
    "lab-certificate-edit": "lg",
    "jobs:settings-edit": "lg",
    "dashboard-settings": "lg",
    "lab-contact-edit": "lg",
    "session-limits-edit": "lg",
    "second-factor-edit": "lg",
    "signing-policy-edit": "lg",
    "change-reason-create": "lg",
    "change-reason-edit": "lg",
    "reveal-confirmation-edit": "lg",
    # Training records (optional module)
    "training:create": "lg",
    "training:correct": "lg",
    "training:review": "lg",
    # Controlled documents (optional module)
    "documents:create": "lg",
    "documents:edit": "lg",
    "documents:retire": "lg",
    "documents:version-add": "lg",
    "documents:version-submit": "lg",
    "documents:version-approve": "lg",
    "documents:version-return": "lg",
    "documents:version-withdraw": "lg",
    "documents:version-schedule": "lg",
    "documents:review-period": "lg",
    "documents:version-review": "lg",
    "documents:reading-assign": "lg",
    "documents:reading-remove": "lg",
    "documents:acknowledge": "lg",
    # Internal audits (optional module)
    "internal_audits:create": "lg",
    "internal_audits:plan": "lg",
    "internal_audits:manager": "lg",
    "internal_audits:statement": "lg",
    "internal_audits:start": "lg",
    "internal_audits:questions-add": "lg",
    "internal_audits:question-edit": "lg",
    "internal_audits:question-remove": "lg",
    "internal_audits:question-answer": "lg",
    "internal_audits:finding-add": "lg",
    "internal_audits:finding-edit": "lg",
    "internal_audits:finding-withdraw": "lg",
    "internal_audits:finding-link": "lg",
    "internal_audits:finding-unlink": "lg",
    "internal_audits:finding-nc": "lg",
    "internal_audits:finding-capa": "lg",
    "internal_audits:finding-close": "lg",
    "internal_audits:examined-add": "lg",
    "internal_audits:examined-record": "lg",
    "internal_audits:examined-remove": "lg",
    "internal_audits:files-add": "lg",
    "internal_audits:file-withdraw": "lg",
    "internal_audits:report-prepare": "lg",
    "internal_audits:report": "lg",
    "internal_audits:acknowledge": "lg",
    "internal_audits:programme-create": "lg",
    "internal_audits:programme-edit": "lg",
    "internal_audits:programme-item-add": "lg",
    "internal_audits:programme-item-edit": "lg",
    "internal_audits:programme-item-remove": "lg",
    "internal_audits:programme-approve": "lg",
    # Request desk
    "desk:request-create": "lg",
    "desk:request-assign": "lg",
    "desk:request-status": "lg",
    "desk:request-properties": "lg",
    "desk:request-country": "lg",
    "desk:complaint-mark": "lg",
    "desk:complaint-decision": "lg",
    "desk:complaint-record": "lg",
    "desk:complaint-review": "lg",
    "desk:request-emergency": "lg",
    "desk:request-emergency-open": "lg",
    "desk:entry-withdraw": "lg",
    "desk:view-create": "lg",
    "desk:view-edit": "lg",
    "privacy:request-register": "lg",
    "privacy:request-extend": "lg",
    "privacy:request-decide": "lg",
    "privacy:request-notify": "lg",
    "privacy:request-correct": "lg",
    "privacy:check-record": "lg",
    "privacy:check-correct": "lg",
    "privacy:period-edit": "lg",
    "privacy:method-add": "lg",
    "privacy:method-retire": "lg",
    "privacy:method-restore": "lg",
    "privacy:disclosure-add": "lg",
    "privacy:disclosure-correct": "lg",
    "privacy:incident-create": "lg",
    "privacy:incident-update": "lg",
    "ticket_mail:edit": "lg",
    "ticket_mail:release": "lg",
    "ticket_mail:dismiss": "lg",
    "teams:policy-edit": "lg",
    "region_access:policy-edit": "lg",
    "region_access:grant-add": "lg",
    "region_access:grant-edit": "lg",
    "region_access:grant-remove": "lg",
    "locations:region-create": "lg",
    "locations:region-edit": "lg",
    "locations:laboratory-create": "lg",
    "locations:laboratory-edit": "lg",
    "teams:team-create": "lg",
    "teams:team-edit": "lg",
    # Setup and links
    "approvals:decide": "lg",
    "approvals:withdraw": "lg",
    "approvals:ask-again": "lg",
    "approvals:setup-add": "xl",
    "approvals:setup-edit": "xl",
    "ticket_tasks:add": "lg",
    "ticket_tasks:finish": "lg",
    "ticket_tasks:recipe-add": "lg",
    "ticket_tasks:recipe-edit": "lg",
    "assistants:edit": "lg",
    "assistants:client-add": "lg",
    "assistants:client-edit": "lg",
    "assistants:end": "lg",
    "routing:rule-create": "xl",
    "routing:rule-change": "xl",
    "routing:rule-move": "lg",
    "routing:rule-retire": "lg",
    "routing:placement-create": "lg",
    "routing:placement-change": "lg",
    "routing:placement-retire": "lg",
    "routing:placement-import": "lg",
    "decision_tables:table-create": "lg",
    "decision_tables:table-import": "lg",
    "taxonomy:category-create": "lg",
    "taxonomy:group-create": "lg",
    "taxonomy:category-edit": "lg",
    "service_levels:target-create": "lg",
    "service_levels:target-edit": "lg",
    "service_levels:calendar-create": "lg",
    "service_levels:calendar-edit": "lg",
    "service_levels:holiday-create": "lg",
    "service_levels:holiday-remove": "lg",
    "links:system-create": "lg",
    "links:system-edit": "lg",
    "inbound_admin:connect": "lg",
    "inbound_admin:policy": "xl",
    "inbound_admin:revoke": "lg",
    "link_records:request-link-add": "lg",
    "link_records:client-link-add": "lg",
    "link_records:attachment-remove": "lg",
    "link_records:link-edit": "lg",
    # Attachments (M2-B)
    "attachments:withdraw": "lg",
    # Optional modules
    "lab-module": "lg",
    "nonconformance:create": "lg",
    "nonconformance:from-ticket": "lg",
    "nonconformance:edit": "lg",
    "nonconformance:owner": "lg",
    "nonconformance:status": "lg",
    "nonconformance:investigation": "lg",
    "nonconformance:impact": "lg",
    "nonconformance:effectiveness": "lg",
    "nonconformance:close": "lg",
    "nonconformance:reopen": "lg",
    "nonconformance:action-add": "lg",
    "nonconformance:action-edit": "lg",
    "nonconformance:action-done": "lg",
    "nonconformance:action-cancel": "lg",
    "nonconformance:ticket-link": "lg",
    "nonconformance:ticket-unlink": "lg",
    "nonconformance:record-link": "lg",
    "nonconformance:record-unlink": "lg",
    "nonconformance:relation-add": "lg",
    "nonconformance:relation-remove": "lg",
    "nonconformance:files-add": "lg",
    "nonconformance:file-withdraw": "lg",
    "nonconformance:capa-from-nc": "lg",
    "nonconformance:capa-decision": "lg",
    "nonconformance:capa-create": "lg",
    "nonconformance:capa-edit": "lg",
    "nonconformance:capa-owner": "lg",
    "nonconformance:capa-status": "lg",
    "nonconformance:capa-investigation": "lg",
    "nonconformance:capa-link": "lg",
    "nonconformance:capa-unlink": "lg",
    "nonconformance:capa-action-add": "lg",
    "nonconformance:capa-action-edit": "lg",
    "nonconformance:capa-action-remove": "lg",
    "nonconformance:capa-action-done": "lg",
    "nonconformance:capa-action-verify": "lg",
    "nonconformance:capa-action-extend": "lg",
    "nonconformance:capa-evidence-add": "lg",
    "nonconformance:capa-evidence-link": "lg",
    "nonconformance:capa-evidence-unlink": "lg",
    "nonconformance:capa-evidence-withdraw": "lg",
    "nonconformance:capa-extension-decide": "lg",
    "nonconformance:capa-submit": "lg",
    "nonconformance:capa-return": "lg",
    "nonconformance:capa-approve": "lg",
    "nonconformance:capa-reject": "lg",
    "nonconformance:capa-check-plan": "lg",
    "nonconformance:capa-effectiveness": "lg",
    "nonconformance:capa-close": "lg",
    "nonconformance:capa-reopen": "lg",
    "nonconformance:trend-rule-create": "lg",
    "nonconformance:trend-rule-edit": "lg",
    "nonconformance:trend-rule-retire": "lg",
    "nonconformance:trend-capa": "lg",
    "nonconformance:trend-decision": "lg",
    "nonconformance:recurrence-decision": "lg",
    # Audit review records
    "audit_review:review-create": "lg",
    "audit_review:review-note": "lg",
    "audit_review:review-interval": "lg",
    "access_review:unused-period": "lg",
    "access_review:review-schedule": "lg",
    "due:reminders": "lg",
}


@dataclass(frozen=True)
class FormSurface:
    size: str


def surface_for_request(request):
    """Return presentation metadata for an already resolved request."""
    match = getattr(request, "resolver_match", None)
    size = FORM_SURFACES.get(match.view_name) if match is not None else None
    return FormSurface(size) if size else None


@cache
def form_route_patterns():
    """Return JavaScript-compatible path regexes from Django's canonical routes.

    The current application's converters use regex syntax shared by Python and JS.
    Remove Python's named-group spelling and end anchor before exposing the patterns.
    Callers match URL.pathname, without its query string or fragment.
    """
    result = []

    def visit(resolver, prefix="", namespaces=()):
        for route in resolver.url_patterns:
            regex = route.pattern.regex.pattern.removeprefix("^")
            if isinstance(route, URLResolver):
                child_namespaces = namespaces + ((route.namespace,) if route.namespace else ())
                visit(route, prefix + regex, child_namespaces)
                continue
            name = ":".join((*namespaces, route.name)) if route.name else ""
            if name not in FORM_SURFACES:
                continue
            pattern = re.sub(r"\(\?P<[^>]+>", "(?:", prefix + regex)
            pattern = pattern.replace(r"\Z", "$")
            if not pattern.endswith("$"):
                pattern += "$"
            result.append({"pattern": "^/" + pattern, "size": FORM_SURFACES[name]})

    visit(get_resolver())
    return result
