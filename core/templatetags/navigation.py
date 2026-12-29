"""Application navigation: which sidebar or portal item each page marks, and the section tab sets.

This module is the one declaration of the route-to-item mapping (docs/ui-standards.md section 3,
rule 4). Every page beneath a list marks that list's item, so each item names the routes it owns
besides its own list. A route appears under one item at most; routes reached from the user menu
(account pages) mark none. tests/test_navigation.py checks that every HTML route is declared here
or in its own exemption lists, and that each item's label equals its list page's title.

Templates use:
  {% load navigation %}
  {% nav_item "clients" %}            one sidebar item (includes/nav_link.html)
  {% portal_nav_item "portal-home" %}  one client-portal item (same include, portal markup)
  {% section_tabs "<name>" %}          a declared tab set (includes/section_tabs.html)

Staff menu visibility follows work capabilities below; views still enforce record access.
"""

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from functools import cache, lru_cache

from django import template
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.urls import NoReverseMatch, reverse
from django.utils.translation import gettext_lazy, pgettext_lazy

from accounts.roles import ROLES, roles_and_capabilities
from core.modules import enabled_for
from core.page_docs import documents

register = template.Library()


@dataclass(frozen=True)
class NavItem:
    key: str
    label: str
    url_name: str  # the list or overview the item opens; it marks the item too
    icon: str = ""
    routes: tuple[str, ...] = ()  # further view names (record, form, action pages) it marks
    search_terms: str = ""  # familiar names, and what is set up or recorded beneath it


@dataclass(frozen=True)
class Tab:
    label: str
    url_name: str


@dataclass(frozen=True)
class TabSet:
    label: str  # accessible name of the <nav>
    tabs: tuple[Tab, ...]


STAFF_NAV = (
    NavItem(
        "dashboard",
        "Dashboard",
        "dashboard",
        "house",
        ("dashboard-settings",),
        search_terms="home overview workload counts settings",
    ),
    NavItem(
        "due",
        "Due",
        "due:work",
        "calendar3",
        ("due:reminders",),
        search_terms="reminders deadlines upcoming overdue dates",
    ),
    # Desk
    NavItem(
        "requests",
        "Tickets",
        "desk:request-list",
        "inbox",
        (
            "desk:request-create",
            "desk:request-find",
            "desk:request-detail",
            "desk:request-tags",
            "desk:request-problem-reason",
            "client_approvals:record-external",
            "client_approvals:request-change",
            "desk:request-assign",
            "desk:request-status",
            "desk:request-duplicate",
            "desk:request-properties",
            "desk:request-fulfilment",
            "pickups:outcome",
            "work_time:add",
            "work_time:correct",
            "desk:request-country",
            "desk:complaint-mark",
            "desk:complaint-decision",
            "desk:complaint-record",
            "desk:complaint-review",
            "desk:entry-withdraw",
            "desk:request-history",
            "desk:request-export",
            "desk:request-access",
            "desk:request-emergency",
            "desk:request-emergency-open",
            "desk:view-create",
            "desk:view-edit",
            # A complaint's nonconformance, opened from the ticket (optional module).
            "nonconformance:from-ticket",
            # Links to external records, opened from a ticket.
            "link_records:request-link-add",
            "link_records:attachment-remove",
            "link_records:link-detail",
            "link_records:link-edit",
            "link_records:person-search",
            # A ticket's form details.
            "request_details:edit",
            # Files on ticket entries (attachments).
            "attachments:withdraw",
        ),
        search_terms=(
            "requests cases queue complaints duplicates bulk saved views split view "
            "keyboard shortcuts patient key"
        ),
    ),
    NavItem(
        "desk-reports",
        "Desk reports",
        "desk:reports",
        "layout-three-columns",
        ("desk:approval-reports", "desk:rating-settings"),
        search_terms="statistics metrics satisfaction csat complaints",
    ),
    NavItem(
        "to-decide",
        "To decide",
        "approvals:todo",
        "check2",
        ("approvals:decide", "approvals:withdraw", "approvals:ask-again"),
        search_terms="approvals decisions approve pending",
    ),
    NavItem(
        "my-tasks",
        "My tasks",
        "ticket_tasks:mine",
        "list-check",
        ("ticket_tasks:team", "ticket_tasks:add", "ticket_tasks:finish"),
        search_terms="todo",
    ),
    NavItem(
        "teams",
        "Teams",
        "teams:team-list",
        "people",
        (
            "teams:team-create",
            "teams:team-detail",
            "teams:team-edit",
            "teams:supply-stock",
            "teams:supply-stock-item",
        ),
        search_terms="departments supply stock supplies inventory team leads",
    ),
    # Clients
    NavItem(
        "clients",
        "Client organizations",
        "clients:client-list",
        "building",
        (
            "clients:client-create",
            "clients:client-detail",
            "clients:client-edit",
            "clients:contact-create",
            "clients:contact-edit",
            "link_records:client-link-add",  # opened from the organization page
            "clients:portal-access-edit",
            "clients:site-create",
            "clients:site-edit",
            "pickups:site",
            "pickups:create",
            "pickups:stop",
            "clients:client-timeline",
            "agreements:client-list",
            "agreements:client-create",
            "agreements:detail",
            "agreements:change",
            "agreements:review",
            "agreements:end",
            "checklists:onboarding-list",
            "checklists:onboarding-detail",
            "checklists:onboarding-start",
            "checklists:onboarding-assign",
            "checklists:onboarding-record",
            "checklists:onboarding-finish",
            "checklists:onboarding-cancel",
        ),
        search_terms=(
            "contacts sites organisations onboarding customers portal access standing "
            "pickups agreements contracts timeline account owner code"
        ),
    ),
    NavItem(
        "client-notices",
        "Client notices",
        "client_notices:list",
        "megaphone",
        (
            "client_notices:detail",
            "client_notices:create",
            "client_notices:withdraw",
            "client_notices:follow-up",
        ),
        search_terms="bulletins broadcast notifications",
    ),
    # Import (milestone 2, M2-A): spreadsheet import of organizations, sites and contacts
    NavItem(
        "import",
        "Spreadsheet import",
        "dataimport:index",
        "file-earmark-arrow-up",
        ("dataimport:upload",),
        search_terms="upload bulk load migration",
    ),
    # Quality (optional module "nonconformance", core.modules)
    NavItem(
        "indicators",
        "Quality indicators",
        "nonconformance:indicator-list",
        "layout-three-columns",
        (
            "nonconformance:indicator-create",
            "nonconformance:indicator-edit",
            "nonconformance:indicator-detail",
            "nonconformance:indicator-retire",
            "nonconformance:indicator-value",
            "nonconformance:indicator-review",
        ),
        search_terms="kpis metrics measures",
    ),
    NavItem(
        "service-risks",
        "Service risks",
        "nonconformance:risk-list",
        "journal-text",
        (
            "nonconformance:risk-create",
            "nonconformance:risk-detail",
            "nonconformance:risk-review",
        ),
        search_terms="register risk assessment mitigation",
    ),
    NavItem(
        "proficiency",
        "Proficiency testing",
        "nonconformance:proficiency-list",
        "list-check",
        (
            "nonconformance:proficiency-create",
            "nonconformance:proficiency-edit",
            "nonconformance:proficiency-detail",
            "nonconformance:proficiency-analyst",
            "nonconformance:proficiency-director",
            "nonconformance:proficiency-evaluate",
        ),
        search_terms="eqa pt external quality assessment surveys",
    ),
    NavItem(
        "nonconformances",
        "Nonconformances",
        "nonconformance:list",
        "exclamation-triangle",
        (
            "equipment:link",
            "equipment:unlink",
            "nonconformance:action-list",
            "nonconformance:summary",
            "record_history:detail",
            "nonconformance:create",
            "nonconformance:detail",
            "nonconformance:edit",
            "nonconformance:owner",
            "nonconformance:status",
            "nonconformance:investigation",
            "nonconformance:impact",
            "nonconformance:effectiveness",
            "nonconformance:close",
            "nonconformance:reopen",
            "nonconformance:action-add",
            "nonconformance:action-edit",
            "nonconformance:action-done",
            "nonconformance:action-cancel",
            "nonconformance:ticket-link",
            "nonconformance:ticket-unlink",
            "nonconformance:record-link",
            "nonconformance:record-unlink",
            "nonconformance:relation-add",
            "nonconformance:relation-remove",
            "nonconformance:files-add",
            "nonconformance:file-downloads",
            "nonconformance:file-withdraw",
            "nonconformance:capa-from-nc",
            "nonconformance:capa-decision",
            "nonconformance:capa-list",
            "nonconformance:capa-create",
            "nonconformance:capa-action-list",
            "nonconformance:capa-settings",
            "nonconformance:capa-detail",
            "nonconformance:capa-edit",
            "nonconformance:capa-owner",
            "nonconformance:capa-status",
            "nonconformance:capa-investigation",
            "nonconformance:capa-link",
            "nonconformance:capa-unlink",
            "nonconformance:capa-action-add",
            "nonconformance:capa-action-edit",
            "nonconformance:capa-action-remove",
            "nonconformance:capa-action-done",
            "nonconformance:capa-action-verify",
            "nonconformance:capa-action-extend",
            "nonconformance:capa-evidence-add",
            "nonconformance:capa-evidence-link",
            "nonconformance:capa-evidence-unlink",
            "nonconformance:capa-evidence-withdraw",
            "nonconformance:capa-evidence-downloads",
            "nonconformance:capa-extension-decide",
            "nonconformance:capa-submit",
            "nonconformance:capa-return",
            "nonconformance:capa-approve",
            "nonconformance:capa-reject",
            "nonconformance:capa-check-plan",
            "nonconformance:capa-effectiveness",
            "nonconformance:capa-close",
            "nonconformance:capa-reopen",
            "nonconformance:trend-list",
            "nonconformance:trend-rules",
            "nonconformance:trend-rule-create",
            "nonconformance:trend-rule-edit",
            "nonconformance:trend-rule-retire",
            "nonconformance:trend-detail",
            "nonconformance:trend-capa",
            "nonconformance:trend-decision",
            "nonconformance:recurrence-list",
            "nonconformance:recurrence-decision",
        ),
        search_terms=(
            "ncr nonconformity nonconformities deviations root cause investigation "
            "effectiveness rules"
        ),
    ),
    # Quality (optional module "documents", core.modules)
    NavItem(
        "documents",
        "Controlled documents",
        "documents:list",
        "file-earmark-text",
        (
            "documents:create",
            "documents:detail",
            "documents:edit",
            "documents:retire",
            "documents:version-add",
            "documents:version-submit",
            "documents:version-approve",
            "documents:version-return",
            "documents:version-withdraw",
            "documents:version-schedule",
            "documents:review-period",
            "documents:version-review",
            "documents:to-read",
            "documents:acknowledge",
            "documents:version-reading",
            "documents:reading-assign",
            "documents:reading-remove",
        ),
        search_terms=(
            "sops procedures policies manuals document control versions work instructions"
        ),
    ),
    NavItem(
        "change-control",
        "Change control",
        "documents:changes:list",
        "pencil-square",
        (
            "documents:changes:create",
            "documents:changes:from-action",
            "documents:changes:detail",
            "documents:changes:edit",
            "documents:changes:approve",
            "documents:changes:close",
            "documents:changes:withdraw",
        ),
        search_terms="change request moc deviations proposals",
    ),
    NavItem(
        "training",
        "Training",
        "training:list",
        "journal-text",
        (
            "training:people",
            "training:person",
            "training:create",
            "training:detail",
            "training:correct",
            "training:review",
            "training:competence:list",
            "training:competence:assessment",
            "training:competence:authorization",
            "training:competence:record",
            "training:competence:reassess",
            "training:competence:correct",
            "training:competence:void",
            "training:competence:grant",
            "training:competence:regrant",
            "training:competence:withdraw",
            "training:personnel:supervisor",
            "training:personnel:position",
            "training:personnel:create",
            "training:personnel:edit",
            "training:personnel:withdraw",
            "training:personnel:detail",
        ),
        search_terms=(
            "competency competence assessment task authorizations credentials "
            "qualifications personnel position job descriptions"
        ),
    ),
    NavItem(
        "staff-declarations",
        "Staff declarations",
        "training:declarations:list",
        "pencil-square",
        (
            "training:declarations:assign",
            "training:declarations:detail",
            "training:declarations:sign",
            "training:declarations:review",
            "training:declarations:stop",
        ),
        search_terms="conflicts of interest coi statements",
    ),
    # Quality (optional module "internal_audits", core.modules)
    NavItem(
        "internal-audits",
        "Internal audits",
        "internal_audits:list",
        "check2",
        (
            "internal_audits:create",
            "internal_audits:finding-list",
            "internal_audits:classes",
            "internal_audits:summary",
            "internal_audits:detail",
            "internal_audits:plan",
            "internal_audits:manager",
            "internal_audits:statement",
            "internal_audits:start",
            "internal_audits:questions-add",
            "internal_audits:question-edit",
            "internal_audits:question-remove",
            "internal_audits:question-answer",
            "internal_audits:finding-add",
            "internal_audits:finding-edit",
            "internal_audits:finding-withdraw",
            "internal_audits:finding-link",
            "internal_audits:finding-unlink",
            "internal_audits:finding-nc",
            "internal_audits:finding-capa",
            "internal_audits:finding-close",
            "internal_audits:examined-add",
            "internal_audits:examined-record",
            "internal_audits:examined-remove",
            "internal_audits:files-add",
            "internal_audits:file-withdraw",
            "internal_audits:file-downloads",
            "internal_audits:report-prepare",
            "internal_audits:report",
            "internal_audits:acknowledge",
            "internal_audits:programme-list",
            "internal_audits:programme-create",
            "internal_audits:programme-detail",
            "internal_audits:programme-edit",
            "internal_audits:programme-item-add",
            "internal_audits:programme-item-edit",
            "internal_audits:programme-item-remove",
            "internal_audits:programme-approve",
            "internal_audits:programme-revision",
        ),
        search_terms="audit programme auditors independence report questions findings",
    ),
    NavItem(
        "external-assessments",
        "External assessments",
        "internal_audits:assessment-list",
        "file-earmark-text",
        (
            "internal_audits:assessment-detail",
            "internal_audits:assessment-create",
            "internal_audits:assessment-edit",
            "internal_audits:external-finding-add",
            "internal_audits:external-finding-edit",
            "internal_audits:external-finding-complete",
            "internal_audits:external-finding-withdraw",
            "internal_audits:external-finding-nc",
            "internal_audits:external-finding-capa",
            "internal_audits:external-link-remove",
        ),
        search_terms="inspections accreditation visits regulators inspectors",
    ),
    NavItem(
        "service-disruptions",
        "Service disruptions",
        "continuity:list",
        "exclamation-triangle",
        (
            "continuity:detail",
            "continuity:create",
            "continuity:edit",
            "continuity:exercises",
            "continuity:exercise",
            "continuity:exercise-create",
            "continuity:exercise-edit",
        ),
        search_terms="downtime interruptions bcp business contingency drills",
    ),
    NavItem(
        "suppliers",
        "Suppliers",
        "agreements:list",
        "building",
        (
            "agreements:supplier",
            "agreements:create",
            "agreements:edit",
            "agreements:retire",
            "agreements:supplier-create",
        ),
        search_terms=("vendors purchasing procurement agreements contracts"),
    ),
    NavItem(
        "inventory",
        gettext_lazy("Inventory"),
        "inventory:list",
        "archive",
        (
            "inventory:item",
            "inventory:lot",
            "inventory:create",
            "inventory:edit-item",
            "inventory:edit-lot",
            "inventory:receive-lot",
            "inventory:receive",
            "inventory:issue",
            "inventory:recount",
        ),
        search_terms="internal supplies stock consumables lots expiry receipts recounts",
    ),
    NavItem(
        "equipment",
        "Equipment",
        "equipment:list",
        "tools",
        (
            "equipment:detail",
            "equipment:create",
            "equipment:edit",
            "equipment:retire",
            "equipment:record",
            "equipment:correct",
        ),
        search_terms="instruments analyzers analysers assets repairs servicing",
    ),
    NavItem(
        "checklists",
        "Checklists",
        "checklists:list",
        "journal-text",
        (
            "checklists:templates",
            "checklists:template",
            "checklists:create",
            "checklists:retire",
            "checklists:detail",
            "checklists:result",
            "checklists:sign",
            "checklists:cancel",
            "checklists:ticket",
            "checklists:nonconformance",
        ),
        search_terms="daily checks rounds routines",
    ),
    NavItem(
        "management-reviews",
        "Management reviews",
        "management_reviews:list",
        "journal-text",
        (
            "management_reviews:my-actions",
            "management_reviews:detail",
            "management_reviews:create",
            "management_reviews:edit",
            "management_reviews:action-add",
            "management_reviews:action-detail",
            "management_reviews:action-edit",
            "management_reviews:action-complete",
            "management_reviews:action-withdraw",
        ),
        search_terms="meetings minutes agenda",
    ),
    NavItem(
        "lab-eval",
        "Lab eVal",
        "labeval:system-list",
        "journal-text",
        (
            "labeval:system-detail",
            "labeval:system-create",
            "labeval:system-owner",
            "labeval:version-add",
            "labeval:version-withdraw",
            "labeval:risk-list",
            "labeval:risk-add",
            "labeval:risk-retire",
            "labeval:record-unlink",
            "labeval:release-detail",
            "labeval:history",
            "labeval:review-list",
            "labeval:review-detail",
            "labeval:exception-add",
            "labeval:exception-resolve",
            "labeval:readiness-add",
            "labeval:readiness-answer",
            "labeval:release-sign",
            "labeval:release-confirm",
            "labeval:change-add",
            "labeval:change-waive",
            "labeval:change-validate",
            "labeval:review-interval",
            "labeval:review-sign",
            "labeval:record-link",
            "labeval:system-retire",
            "labeval:plan-list",
            "labeval:plan-detail",
            "labeval:coverage",
            "labeval:test-detail",
            "labeval:plan-create",
            "labeval:plan-edit",
            "labeval:plan-approve",
            "labeval:requirement-add",
            "labeval:requirement-edit",
            "labeval:requirement-remove",
            "labeval:test-add",
            "labeval:run-add",
            "labeval:run-correct",
        ),
        search_terms=(
            "software systems computerized computerised validation plans requirements "
            "tests risk scale exceptions release"
        ),
    ),
    # Oversight: the audit review workspace (audit_review), for holders of its capability
    NavItem(
        "audit-review",
        "Audit review",
        "audit_review:changes",
        "journal-text",
        (
            "audit_review:access",
            "audit_review:sign-ins",
            "audit_review:assistants",
            "audit_review:inbound",
            "audit_review:people",
            "audit_review:uses",
            "audit_review:reviews",
            "audit_review:review",
            "audit_review:review-create",
            "audit_review:review-note",
            "audit_review:review-interval",
        ),
        search_terms="audit trail log activity logins",
    ),
    # Oversight: the Access review section (audit_review.access_report), for the same holders
    NavItem(
        "access-review",
        "Access review",
        "access_review:accounts",
        "key",
        (
            "access_review:unused",
            "access_review:unused-period",
            "access_review:reviews",
            "access_review:review",
            "access_review:review-create",
            "access_review:review-schedule",
            "access_review:emergency",
            "access_review:emergency-use",
        ),
        search_terms="permissions recertification entitlements privileges break glass",
    ),
    NavItem(
        "locations",
        "Regions and laboratories",
        "locations:overview",
        "building",
        (
            "locations:region-create",
            "locations:region-edit",
            "locations:laboratory-create",
            "locations:laboratory-edit",
            "locations:certificates",
            "lab-profile",
            "lab-profile-edit",
            "lab-logo-edit",
            "lab-certificate-create",
            "lab-certificate-edit",
            "lab-certificate-remove",
            "lab-module",
            "lab-contact-edit",
        ),
        search_terms=(
            "laboratory locations branches facilities modules features certificates "
            "licences logo profile address short code director countries"
        ),
    ),
    NavItem(
        "privacy-requests",
        "Privacy requests",
        "privacy:request-list",
        "lock",
        (
            "privacy:request-detail",
            "privacy:request-register",
            "privacy:request-extend",
            "privacy:request-decide",
            "privacy:request-notify",
            "privacy:request-correct",
            "privacy:check-record",
            "privacy:check-correct",
        ),
        search_terms=(
            "patient rights access amendment restriction confidential communication "
            "accounting complaint"
        ),
    ),
    NavItem(
        "disclosures",
        "Disclosure log",
        "privacy:disclosures",
        "journal-text",
        (
            "privacy:disclosure-ticket",
            "privacy:disclosure-add",
            "privacy:disclosure-correct",
            "privacy:disclosure-accounting",
        ),
        search_terms="accounting release of information patient information",
    ),
    NavItem(
        "incidents",
        "Incidents",
        "privacy:incident-list",
        "exclamation-triangle",
        ("privacy:incident-create", "privacy:incident-detail", "privacy:incident-update"),
        search_terms="data breaches breach notification",
    ),
    NavItem(
        "ticket-email",
        "Ticket email",
        "ticket_mail:settings",
        "envelope",
        ("ticket_mail:edit",),
        search_terms="mailbox email channel pop3 polling mail",
    ),
    NavItem(
        "held-email",
        "Held email",
        "ticket_mail:held",
        "inbox",
        ("ticket_mail:review", "ticket_mail:release", "ticket_mail:dismiss"),
        search_terms="quarantine messages release dismiss sender verification",
    ),
    NavItem(
        "privacy-settings",
        "Privacy settings",
        "privacy:settings",
        "sliders",
        (
            "privacy:period-edit",
            "privacy:method-add",
            "privacy:method-retire",
            "privacy:method-restore",
        ),
        search_terms="response periods identity authority check methods verification",
    ),
    NavItem(
        "team-access",
        "Team access",
        "teams:access-overview",
        "people",
        ("teams:policy-edit",),
        search_terms="restrict limit visibility cross team",
    ),
    NavItem(
        "region-access",
        "Region access",
        "region_access:overview",
        "key",
        (
            "region_access:policy-edit",
            "region_access:grant-add",
            "region_access:grant-edit",
            "region_access:grant-remove",
        ),
        search_terms="grants restrict limit visibility coverage",
    ),
    # Setup
    NavItem(
        "ticket-rules",
        "Ticket rules",
        "routing:rule-list",
        "arrow-down-up",
        (
            "routing:rule-create",
            "routing:rule-detail",
            "routing:rule-change",
            "routing:rule-move",
            "routing:rule-retire",
            "routing:rule-try",
            "routing:placement-list",
            "routing:placement-create",
            "routing:placement-change",
            "routing:placement-retire",
            "routing:placement-try",
            "routing:placement-import",
            "decision_tables:table-list",
            "decision_tables:table-detail",
            "decision_tables:table-create",
            "decision_tables:table-import",
            "decision_tables:table-reference",
            "decision_tables:column-reference",
        ),
        search_terms=(
            "routing automatic assignment assign tickets placement decision tables lookup "
            "automation triggers conditions actions events escalation notify "
            "notifications workflows timed"
        ),
    ),
    NavItem(
        "request-categories",
        "Ticket categories",
        "taxonomy:category-list",
        "tag",
        (
            "taxonomy:category-create",
            "taxonomy:group-create",
            "taxonomy:category-edit",
            "taxonomy:preset-load",
        ),
        search_terms="category groups taxonomy default priority presets client label",
    ),
    NavItem(
        "problem-reasons",
        "Problem reasons",
        "problem_reasons:list",
        "exclamation-triangle",
        (
            "problem_reasons:create",
            "problem_reasons:detail",
            "problem_reasons:edit",
            "problem_reasons:retire",
        ),
        search_terms="rejection specimen sample problems causes",
    ),
    NavItem(
        "ticket-tags",
        "Ticket tags",
        "ticket_tags:list",
        "tag",
        ("ticket_tags:create", "ticket_tags:detail", "ticket_tags:edit", "ticket_tags:retire"),
        search_terms="labels keywords",
    ),
    NavItem(
        "reply-templates",
        "Reply templates",
        "reply_templates:list",
        "reply",
        (
            "reply_templates:create",
            "reply_templates:detail",
            "reply_templates:edit",
            "reply_templates:retire",
        ),
        search_terms="canned responses macros snippets saved replies boilerplate text",
    ),
    NavItem(
        "work-time",
        "Time worked settings",
        "work_time:settings",
        "clock-history",
        search_terms="time tracking timesheets effort record time",
    ),
    NavItem(
        "service-targets",
        "Service targets",
        "service_levels:target-list",
        "clock-history",
        ("service_levels:target-create", "service_levels:target-edit"),
        search_terms="service clocks slas service levels response times deadlines",
    ),
    NavItem(
        "business-calendars",
        "Business calendars",
        "service_levels:calendar-list",
        "calendar3",
        (
            "service_levels:calendar-create",
            "service_levels:calendar-detail",
            "service_levels:calendar-edit",
            "service_levels:holiday-create",
            "service_levels:holiday-remove",
        ),
        search_terms="working hours days holidays time zones closures",
    ),
    NavItem(
        "external-systems",
        "External systems",
        "links:system-list",
        "tools",
        (
            "links:system-create",
            "links:system-edit",
            "inbound_admin:index",
            "inbound_admin:connect",
            "inbound_admin:detail",
            "inbound_admin:policy",
            "inbound_admin:issue",
            "inbound_admin:revoke",
            "webhooks:detail",
            "webhooks:configure",
            "webhooks:stop",
        ),
        search_terms=(
            "integrations interfaces lis lims api inbound tokens keys webhooks outbound "
            "connected access policy"
        ),
    ),
    # Ticket forms
    NavItem(
        "request-forms",
        "Ticket forms",
        "request_forms:template-list",
        "list-check",
        (
            "approvals:setup-add",
            "approvals:setup-edit",
            "approvals:setup-trial",
            "ticket_tasks:recipe-add",
            "ticket_tasks:recipe-edit",
            "request_forms:template-create",
            "request_forms:template-detail",
            "request_forms:template-edit",
            "request_forms:template-preview",
            "request_forms:template-copy",
            "request_forms:field-create",
            "request_forms:field-edit",
            "request_forms:preset-load",
            "request_forms:catalog-list",
            "request_forms:catalog-create",
            "request_forms:catalog-detail",
            "request_forms:catalog-edit",
            "request_forms:item-create",
            "request_forms:item-edit",
        ),
        search_terms=(
            "catalogs catalog items form builder custom fields questions approval steps tasks"
        ),
    ),
    NavItem(
        "assistant-access",
        "Assistant access",
        "assistants:settings",
        "key",
        (
            "assistants:edit",
            "assistants:client-add",
            "assistants:client-edit",
            "assistants:all-connections",
            "assistants:end",
        ),
        search_terms="ai agents connectors connections mcp oauth look ups",
    ),
    NavItem(
        "security-settings",
        "Security settings",
        "security-settings",
        "shield-lock",
        (
            "session-limits-edit",
            "second-factor-edit",
            "reveal-confirmation-edit",
            "signing-policy-edit",
            "change-reason-list",
            "change-reason-create",
            "change-reason-edit",
        ),
        search_terms=(
            "login two factor authentication MFA 2fa passkeys security keys authenticator "
            "session limits timeout sso single sign on electronic signatures signing "
            "policy encryption saved reasons attachment scanning"
        ),
    ),
    NavItem(
        "record-retention",
        "Record retention",
        "record-retention",
        "archive",
        ("retention:review", "retention:period", "retention:hold", "retention:release"),
        search_terms=("holds periods record classes"),
    ),
    NavItem(
        "scheduled-jobs",
        "Scheduled jobs",
        "jobs:overview",
        "arrow-counterclockwise",
        ("jobs:settings-edit",),
        search_terms=("background cron workers auto close outbox email queue failed delivery"),
    ),
    NavItem(
        "menu-defaults",
        gettext_lazy("Menu defaults"),
        "menu-defaults",
        "sliders",
        search_terms="menu defaults favorites favourites roles top bar shortcuts stars",
    ),
    NavItem(
        "announcements",
        "Announcements",
        "announcement-list",
        "megaphone",
        ("announcement-create", "announcement-edit"),
        search_terms="banners news messages maintenance alerts",
    ),
    # Django admin renders its own chrome, so no shell page marks this item.
    NavItem(
        "accounts-roles",
        "Accounts & roles",
        "admin:index",
        "people",
        search_terms=(
            "users permissions admin console administration passwords reset groups "
            "authenticators deactivate"
        ),
    ),
)

# The portal's labels follow the account's language (core.languages).
PORTAL_NAV = (
    NavItem("portal-home", pgettext_lazy("portal menu", "Home"), "portal:home"),
    # Portal
    NavItem(
        "portal-requests",
        pgettext_lazy("portal menu", "Tickets"),
        "portal:request-list",
        "",
        (
            "portal:request-create",
            "portal:request-detail",
            "portal:request-reply",
            "client_approvals:decide",
            # Ticket forms
            "portal_forms:choose",
            "portal_forms:raise",
        ),
    ),
    NavItem(
        "portal-notices",
        pgettext_lazy("portal menu", "Notices"),
        "portal:notices",
        "",
        ("portal:notice",),
    ),
    NavItem(
        "portal-instructions",
        pgettext_lazy("portal menu", "Instructions"),
        "portal:instructions",
        "",
        ("portal:instruction-file",),
    ),
)

# Work destinations, not a second authorization policy. Staff may still follow related-record
# links to readable pages outside their menu. Admin's operational roles are expanded by
# effective_roles. Section keys identify the menu panels and the groups below.
STAFF_SECTIONS = (
    ("home", "", ("dashboard", "due")),
    (
        "desk",
        "Service desk",
        ("requests", "desk-reports", "to-decide", "my-tasks", "held-email", "teams"),
    ),
    ("clients", "Clients", ("clients", "client-notices", "import")),
    (
        "quality",
        "Quality",
        (
            "nonconformances",
            "service-risks",
            "proficiency",
            "indicators",
            "documents",
            "change-control",
            "training",
            "staff-declarations",
            "internal-audits",
            "external-assessments",
            "equipment",
            "inventory",
            "suppliers",
            "service-disruptions",
            "checklists",
            "management-reviews",
            "lab-eval",
        ),
    ),
    ("privacy", "Privacy", ("privacy-requests", "disclosures", "incidents")),
    ("oversight", "Oversight", ("audit-review", "access-review")),
    (
        "setup",
        "Setup",
        (
            "request-categories",
            "ticket-rules",
            "service-targets",
            "work-time",
            "ticket-tags",
            "problem-reasons",
            "reply-templates",
            "business-calendars",
            "external-systems",
            "request-forms",
            "locations",
            "region-access",
            "privacy-settings",
            "ticket-email",
            "team-access",
            "assistant-access",
            "security-settings",
            "record-retention",
            "scheduled-jobs",
            "menu-defaults",
            "announcements",
            "accounts-roles",
        ),
    ),
)
STAFF_MENU_ROLES = {
    "dashboard": ROLES,
    "due": ROLES,
    # Desk items: every staff role works tickets and reads teams
    "requests": ROLES,
    "desk-reports": ROLES,
    "to-decide": ROLES,
    "my-tasks": ROLES,
    "teams": ROLES,
    "client-notices": ("supervisor",),
    "clients": ROLES,  # every staff role reads client organizations; CLIENT_ROLES change them
    "import": ("account_manager", "client_services"),  # clients.permissions.MANAGE_ROLES
    # Quality: every staff role raises and reads nonconformances, while the module is on
    "nonconformances": ROLES,
    "service-risks": ROLES,
    "proficiency": ROLES,
    "indicators": ("supervisor",),
    # Every staff role reads controlled documents, while the module is on
    "documents": ROLES,
    "change-control": ("supervisor",),
    "training": ROLES,
    "staff-declarations": ROLES,
    # Every staff role reads internal audits, while the module is on
    "internal-audits": ROLES,
    "external-assessments": ROLES,
    "equipment": ROLES,
    "inventory": ROLES,
    "suppliers": ("supervisor",),
    "service-disruptions": ("supervisor",),
    "checklists": ROLES,
    "management-reviews": ROLES,
    "lab-eval": ROLES,
    # Oversight: any staff role, with the capability below (CAPABILITY_ITEMS)
    "audit-review": ROLES,
    "access-review": ROLES,
    # Setup items: the admin role sets up the taxonomy, clocks and systems
    "request-categories": ("admin",),
    "ticket-rules": ("supervisor",),  # supervisors may inspect runs, administrators publish
    "service-targets": ("admin",),
    "work-time": ("admin",),
    "ticket-tags": ("admin",),
    "problem-reasons": ("admin",),
    "reply-templates": ("admin",),
    "business-calendars": ("admin",),
    "external-systems": ("admin",),
    "request-forms": ("admin",),
    "locations": ROLES,
    "region-access": ("admin",),
    "privacy-requests": ROLES,
    "disclosures": ROLES,
    "incidents": ("supervisor",),
    "ticket-email": ("admin",),
    "held-email": ("supervisor",),
    "privacy-settings": ("admin",),
    "team-access": ("admin",),
    "assistant-access": ("admin",),
    "security-settings": ("admin",),  # core.security_settings.SECURITY_ROLES
    "record-retention": ("admin",),
    "scheduled-jobs": ("admin",),
    "menu-defaults": ("admin",),
    "announcements": ("admin",),
    "accounts-roles": (),  # deployment-owner access is separate from lab roles
}


# Items of an optional module (core.modules key): shown only while the module is on.
MODULE_ITEMS = {
    "nonconformances": "nonconformance",
    "service-risks": "nonconformance",
    "proficiency": "nonconformance",
    "indicators": "nonconformance",
    "documents": "documents",
    "change-control": "documents",
    "training": "training",
    "staff-declarations": "training",
    "internal-audits": "internal_audits",
    "external-assessments": "internal_audits",
    "equipment": "equipment",
    "inventory": "inventory",
    "suppliers": "agreements",
    "service-disruptions": "continuity",
    "checklists": "checklists",
    "management-reviews": "management_reviews",
    "lab-eval": "labeval",
    "privacy-requests": "privacy",
    "disclosures": "privacy",
    "incidents": "privacy",
    "privacy-settings": "privacy",
}
# Items that also need an explicit capability (accounts.roles.CAPABILITIES): shown only to an
# account that holds it, directly or through a group.
CAPABILITY_ITEMS = {
    "held-email": "view_patient_information",
    "privacy-requests": "view_patient_information",
    "disclosures": "view_patient_information",
    "incidents": "view_patient_information",
    "audit-review": "review_audit_records",
    "access-review": "review_audit_records",
}


def visible_staff_items(user, roles=None, request=None, capabilities=None, *, reports=None):
    """Keys of the staff menu items this account's current work capabilities show, without the
    items of an optional module that is off (in `request`'s one reading of the switches, so the
    menu agrees with the page; core.modules.states_for). `roles` and `capabilities` as
    accounts.roles.roles_and_capabilities reads them, which this reads when either is not given."""
    if roles is None or capabilities is None:
        roles, capabilities = roles_and_capabilities(user)
    visible = {key for key, allowed in STAFF_MENU_ROLES.items() if roles.intersection(allowed)}
    if "desk-reports" in visible:
        if reports is None:
            from core.desk_oversight import report_readers

            reports = report_readers(user, roles).exists()
        if not reports:
            visible.remove("desk-reports")
    for key, codename in CAPABILITY_ITEMS.items():
        if codename not in capabilities:
            visible.discard(key)
    for key, module in MODULE_ITEMS.items():
        if key in visible and not enabled_for(request, module):
            visible.discard(key)
    unrestricted_items = {
        "inventory",
        "service-disruptions",
        "suppliers",
        "indicators",
        "client-notices",
        "ticket-email",
        "held-email",
        "work-time",
        "reply-templates",
        "ticket-tags",
        "problem-reasons",
    }
    if visible.intersection(unrestricted_items):
        from accounts.directory import human_accounts
        from accounts.models import User
        from region_access.scope import unrestricted_regions
        from ticket_mail import policy

        all_regions = getattr(user, "menu_all_regions", None)
        if all_regions is None:
            all_regions = human_accounts(
                User.objects.filter(
                    unrestricted_regions(user), pk=user.pk, is_active=True, client=None
                )
            ).exists()
        if not all_regions:
            visible.difference_update(unrestricted_items)
        elif "held-email" in visible and not policy.active():
            visible.discard("held-email")
    if (
        user.is_authenticated
        and user.is_active
        and user.client_id is None
        and user.is_staff
        and user.is_superuser
    ):
        visible.add("accounts-roles")
    return visible


# Presentation only. Intersect each group with the same authorized section used for search.
MENU_GROUPS = {
    "quality": (
        (
            gettext_lazy("Improvement"),
            (
                "nonconformances",
                "service-risks",
                "indicators",
                "proficiency",
                "service-disruptions",
            ),
        ),
        (
            gettext_lazy("Documents and staff"),
            ("documents", "change-control", "training", "staff-declarations", "checklists"),
        ),
        (
            gettext_lazy("Reviews and resources"),
            (
                "internal-audits",
                "external-assessments",
                "management-reviews",
                "equipment",
                "inventory",
                "suppliers",
                "lab-eval",
            ),
        ),
    ),
    "setup": (
        (
            gettext_lazy("Ticket configuration"),
            (
                "request-categories",
                "request-forms",
                "ticket-rules",
                "ticket-tags",
                "problem-reasons",
                "reply-templates",
                "ticket-email",
            ),
        ),
        (
            gettext_lazy("Laboratory operations"),
            (
                "locations",
                "business-calendars",
                "service-targets",
                "work-time",
                "external-systems",
                "scheduled-jobs",
                "menu-defaults",
                "announcements",
            ),
        ),
        (
            gettext_lazy("Access and data"),
            (
                "team-access",
                "region-access",
                "assistant-access",
                "security-settings",
                "privacy-settings",
                "record-retention",
                "accounts-roles",
            ),
        ),
    ),
}


def _menu_section(key, label, items):
    groups = MENU_GROUPS.get(key, (("", items),))
    return {
        "key": key,
        "label": label or gettext_lazy("Workspace"),
        # Stack shorter sections together in the wide menu, in reading order.
        "column": {"clients": "desk", "privacy": "setup", "oversight": "setup"}.get(key, key),
        "icon": "sliders" if key == "setup" else ITEMS[items[0]].icon,
        "items": items,
        "groups": [
            (title, shown)
            for title, keys in groups
            if (shown := [item for item in keys if item in items])
        ],
    }


@register.simple_tag(takes_context=True)
def staff_nav_sections(context):
    """Return nonempty menu sections for this account's current work capabilities."""
    request = context["request"]
    visible = visible_staff_items(
        request.user,
        context.get("user_roles"),
        request,
        context.get("user_capabilities"),
        reports=context.get("can_read_desk_reports"),
    )
    return [
        _menu_section(key, label, items)
        for key, label, keys in STAFF_SECTIONS
        if (items := [item for item in keys if item in visible])
    ]


@register.simple_tag(takes_context=True)
def favorite_defaults(context, sections):
    """Hand the browser only role defaults available in this response's staff menu."""
    from core.menu_defaults import for_roles

    visible = {key for section in sections for key in section["items"]}
    defaults = for_roles(
        context.get("user_roles", ()), getattr(context.get("lab"), "menu_defaults", {})
    )
    return " ".join(key for key in defaults if key in visible)


@register.filter
def destination_count(sections):
    return sum(len(section["items"]) for section in sections)


# Pages reached from the user menu or the top bar (What's new): they render inside the user's
# shell and mark no item.
ACCOUNT_ROUTES = frozenset(
    {
        "whats-new",
        "email-notices",
        "account-sessions",
        "account-sign-ins",
        "account-time-zone",
        "account-language",
        "assistants:connections",
        "assistants:authorize",
        "account-second-factor",
        "account-new-password",
        "account-confirm-reveal",
        "account_change_password",
        "account_set_password",
        "account_email",
        "account_logout",
        "mfa_index",
        "mfa_list_webauthn",
        "mfa_add_webauthn",
        "mfa_edit_webauthn",
        "mfa_remove_webauthn",
        "mfa_activate_totp",
        "mfa_deactivate_totp",
        "mfa_view_recovery_codes",
        "mfa_generate_recovery_codes",
    }
)

# Section tabs: one sidebar item whose content is two to six sibling lists (standard section 3,
# rule 2). Every list in a set marks the same sidebar item.
SECTION_TABS = {
    "audit-review": TabSet(
        "Audit review lists",
        (
            Tab("Changes", "audit_review:changes"),
            Tab("Access records", "audit_review:access"),
            Tab("Sign-ins", "audit_review:sign-ins"),
            Tab("Assistants", "audit_review:assistants"),
            Tab("Inbound API", "audit_review:inbound"),
            Tab("People", "audit_review:people"),
            Tab("Workspace use", "audit_review:uses"),
            Tab("Reviews", "audit_review:reviews"),
        ),
    ),
    "access-review": TabSet(
        "Access review lists",
        (
            Tab("Accounts", "access_review:accounts"),
            Tab("Unused accounts", "access_review:unused"),
            Tab("Reviews", "access_review:reviews"),
            Tab("Emergency access", "access_review:emergency"),
        ),
    ),
    "continuity": TabSet(
        "Service disruptions and exercises",
        (
            Tab("Service disruptions", "continuity:list"),
            Tab("Continuity exercises", "continuity:exercises"),
        ),
    ),
    "documents": TabSet(
        "Controlled documents lists",
        (
            Tab("Documents", "documents:list"),
            Tab("To read", "documents:to-read"),
        ),
    ),
    "management-reviews": TabSet(
        "Management review lists",
        (
            Tab("Reviews", "management_reviews:list"),
            Tab("My actions", "management_reviews:my-actions"),
        ),
    ),
    "quality": TabSet(
        "Quality lists",
        (
            Tab("Nonconformances", "nonconformance:list"),
            Tab("Corrective actions", "nonconformance:action-list"),
            Tab("CAPAs", "nonconformance:capa-list"),
            Tab("CAPA actions", "nonconformance:capa-action-list"),
            Tab("Trends", "nonconformance:trend-list"),
            Tab("Recurrences", "nonconformance:recurrence-list"),
            Tab("Summary", "nonconformance:summary"),
        ),
    ),
}

# Routes whose page belongs to another item depending on the record it shows. The route is
# declared under its usual item above; its view may name one of the alternatives listed here as
# "nav_item" in the template context (a contact page that belongs to another item, say).
# Any other value is ignored.
SHARED_ROUTES = {
    "agreements:detail": {"suppliers"},
    "agreements:change": {"suppliers"},
    "agreements:end": {"suppliers"},
    "record_history:detail": {
        "clients",
        "change-control",
        "training",
        "staff-declarations",
        "documents",
        "internal-audits",
        "external-assessments",
        "service-risks",
        "proficiency",
        "indicators",
        "equipment",
        "suppliers",
        "service-disruptions",
        "checklists",
        "management-reviews",
        "lab-eval",
        "requests",
        "request-forms",
        "security-settings",
    },
}

ITEMS = {item.key: item for item in STAFF_NAV + PORTAL_NAV}


def _route_items():
    mapping = {}
    for item in STAFF_NAV + PORTAL_NAV:
        for route in (item.url_name, *item.routes):
            if route in mapping:
                raise ImproperlyConfigured(
                    f"Route {route!r} marks both {mapping[route]!r} and {item.key!r}."
                )
            mapping[route] = item.key
    if len(ITEMS) != len(STAFF_NAV) + len(PORTAL_NAV):
        raise ImproperlyConfigured("Navigation item keys must be unique.")
    return mapping


ROUTE_ITEMS = _route_items()


def current_item_key(request, chosen=None):
    """The key of the item the request's page marks, or None (account, error, unmapped).

    `chosen` is the view's "nav_item" context value; it counts only for a declared shared route.
    """
    match = getattr(request, "resolver_match", None)
    if not match:
        return None
    if chosen in SHARED_ROUTES.get(match.view_name, ()):
        return chosen
    return ROUTE_ITEMS.get(match.view_name)


def _url(url_name):
    try:
        return reverse(url_name)
    except NoReverseMatch:  # not mounted: the item renders as "Planned"
        return ""


# These are the same sibling lists offered by the destination's section tabs.
MENU_TABS = {group.tabs[0].url_name: group for group in SECTION_TABS.values()}


def _words(text):
    """The words Search menu compares (normalize in static/js/sidebar.js)."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return re.findall(r"[^\W_]+", plain.lower())


def menu_names():
    """Each staff destination's name as Search menu builds it (setupMenu in static/js/sidebar.js):
    its group, its label and its search terms."""
    names = {}
    for key, label, keys in STAFF_SECTIONS:
        group = f"{label or 'My work'}{' configuration configure' if key == 'setup' else ''}"
        for item in (ITEMS[item_key] for item_key in keys):
            names[item.key] = " ".join(_words(f"{group} {item.label} {item.search_terms}"))
    return names


def _menu_guides():
    """Search text for each staff destination, from its own guide before shared Help is appended.

    Exclude route arguments, record pages, authoring metadata and shared workspace controls.
    A section heading or item label is included when only this destination uses its words:
    "Custodian" belongs to Equipment, whereas most pages have "Status" and "Cancel",
    and "Business calendars" on the Service targets page names another destination.
    """
    landing = {item.url_name: item.key for item in STAFF_NAV}
    pages = {}
    used = defaultdict(set)  # the destinations whose guides have a word in a heading or label
    for page in documents():
        names = [
            name
            for section in page["sections"]
            for name in (section["title"], *(item["label"] for item in section["items"]))
        ]
        # Shared Help and account pages belong to no destination, so their words tell none apart.
        owners = {ROUTE_ITEMS[route] for route in page["routes"] if route in ROUTE_ITEMS} or {None}
        for word in {word for name in names for word in _words(name)}:
            used[word].update(owners)
        if not page.get("match"):
            pages.update(
                {landing[route]: (page, names) for route in landing.keys() & page["routes"]}
            )
    found_by = menu_names()
    for route, tabs in MENU_TABS.items():
        if route in landing:
            labels = " ".join(tab.label for tab in tabs.tabs)
            found_by[landing[route]] += " " + " ".join(_words(labels))

    @cache
    def elsewhere(word):
        """Destinations that typing this word finds by name, or whose name finds this word."""
        return {
            key
            for key, name in found_by.items()
            if word in name
            or any(len(other) > 2 and word.startswith(other) for other in name.split())
        }

    def distinctive(name, key):
        words = [word for word in _words(name) if len(word) > 2 and word not in {"and", "the"}]
        return bool(words) and all(
            used[word] <= {key} and elsewhere(word) <= {key} for word in words
        )

    result = {}
    for key, (page, names) in pages.items():
        # Keep the descriptions separate. Matching words in unrelated fields would
        # turn a query like "opening hours" into a match for unrelated pages.
        descriptions = [page["purpose"], page.get("summary", ""), page["title"]]
        descriptions.extend(task["title"] for task in page.get("tasks", []))
        descriptions.extend(name for name in names if distinctive(name, key))
        result[ITEMS[key].url_name] = " | ".join(
            dict.fromkeys(text for text in descriptions if text)
        )
    return result


_release_menu_guides = lru_cache(maxsize=1)(_menu_guides)


@register.simple_tag
def menu_descriptions(sections):
    """Use only the guides for visible menu destinations."""
    # Like documents(): authors see guide edits on refresh, a release reads its files once.
    guides = _menu_guides() if settings.DEBUG else _release_menu_guides()
    routes = {ITEMS[key].url_name for section in sections for key in section["items"]}
    return {route: guides[route] for route in routes.intersection(guides)}


def _tab_links(context, tab_set):
    match = getattr(context.get("request"), "resolver_match", None)
    view_name = match.view_name if match else None
    return [
        {"label": tab.label, "url": _url(tab.url_name), "current": tab.url_name == view_name}
        for tab in tab_set.tabs
    ]


def _queue_links(context, url):
    """Only index system queues. Saved views belong to the account's Workspace."""
    from desk.lists import SYSTEM_VIEWS

    # The list has already resolved the selection, including saved views. The shell
    # also renders on a 400, when reading the query string again could itself fail.
    match = getattr(context.get("request"), "resolver_match", None)
    if match and match.view_name == "desk:request-list" and "views" in context:
        return context["views"]
    return [
        {"label": label, "url": f"{url}?view={key}", "current": False}
        for key, (label, _) in SYSTEM_VIEWS.items()
    ]


def _item_context(context, key, portal):
    item = ITEMS[key]
    tabs = MENU_TABS.get(item.url_name) if not portal else None
    request = context.get("request")
    url = _url(item.url_name)
    menu_tabs = _tab_links(context, tabs) if tabs else ()
    if not portal and key == "requests" and url:
        menu_tabs = _queue_links(context, url)
    return {
        "key": key,
        "url": url,
        "label": item.label,
        "icon": item.icon,
        "current": request is not None
        and current_item_key(request, context.get("nav_item")) == key,
        "portal": portal,
        "description": context.get("menu_guides", {}).get(item.url_name),
        "search_terms": item.search_terms,
        "menu_tabs": menu_tabs,
    }


@register.inclusion_tag("includes/nav_link.html", takes_context=True)
def nav_item(context, key):
    """One staff menu item, marked current when the page belongs to it."""
    return _item_context(context, key, portal=False)


@register.inclusion_tag("includes/nav_link.html", takes_context=True)
def portal_nav_item(context, key):
    """One client-portal top-bar item, marked current when the page belongs to it."""
    if key == "portal-instructions":
        from documents.client_instructions import portal_reader

        request = context["request"]
        if not enabled_for(request, "documents") or not portal_reader(request.user):
            return {"portal": True, "url": ""}
    return _item_context(context, key, portal=True)


@register.inclusion_tag("includes/section_tabs.html", takes_context=True)
def section_tabs(context, name):
    """A declared tab set rendered through includes/section_tabs.html."""
    tab_set = SECTION_TABS[name]
    return {"label": tab_set.label, "tabs": _tab_links(context, tab_set)}
