"""Verify the history triggers shipped by this release, even for modules switched off."""

from dataclasses import dataclass

from django.apps import apps
from django.db import DatabaseError, connection, transaction

from accounts.roles import require_role

from .security_settings import SECURITY_ROLES

# pg_trigger.tgtype: the low bit denotes a row trigger rather than a statement trigger.
AFTER_STATEMENT = 0
AFTER = 1
BEFORE = 1 | 2
INSERT = 4
DELETE = 8
UPDATE = 16
BEFORE_CHANGE = BEFORE | UPDATE | DELETE
BEFORE_WRITE = BEFORE_CHANGE | INSERT

# Keep the expected table and trigger together. A trigger elsewhere with the same name
# cannot protect this table. Include the triggers that keep a published set complete,
# prevent late additions to a signed record, and append history for older writers.
TRIGGERS = {
    ("accounts_accountsession", "accounts_session_ended"): AFTER | UPDATE,
    ("accounts_accountsession", "accounts_session_started"): AFTER | INSERT,
    ("accounts_deactivation", "accounts_deactivation_immutable"): BEFORE_CHANGE,
    ("accounts_signinevent", "accounts_sign_in_event_immutable"): BEFORE_CHANGE,
    ("accounts_staffidentity", "accounts_staff_identity_history"): BEFORE_WRITE,
    ("agreements_agreement", "agreements_agreement_history"): BEFORE_WRITE,
    ("agreements_agreement", "agreements_agreement_revision"): AFTER | INSERT | UPDATE,
    ("agreements_agreementfile", "agreements_file_history"): BEFORE_WRITE,
    ("agreements_review", "agreements_review_history"): BEFORE_WRITE,
    ("agreements_supplier", "agreements_supplier_history"): BEFORE_WRITE,
    ("agreements_supplier", "agreements_supplier_revision"): AFTER | INSERT | UPDATE,
    ("approvals_attempt", "approval_attempt_immutable"): BEFORE_CHANGE,
    ("approvals_end", "approval_end_immutable"): BEFORE_CHANGE,
    ("approvals_end", "approval_end_signature"): BEFORE | INSERT,
    ("approvals_reminder", "approval_reminder_immutable"): BEFORE_CHANGE,
    ("approvals_slot", "approval_slot_immutable"): BEFORE_CHANGE,
    ("assistants_actionreceipt", "assistant_action_receipt_history"): BEFORE_CHANGE,
    ("assistants_activity", "assistant_activity_history"): BEFORE_CHANGE,
    ("assistants_connection", "assistant_approval_terms"): BEFORE | UPDATE,
    ("assistants_connection", "assistant_connection_history"): BEFORE | DELETE,
    ("assistants_credential", "assistant_credential_once"): BEFORE | UPDATE,
    ("attachments_attachment", "attachments_immutable"): BEFORE_CHANGE,
    ("attachments_attachmentblob", "attachments_blob_immutable"): BEFORE_CHANGE,
    ("attachments_scanrequest", "attachments_scan_request_immutable"): BEFORE_CHANGE,
    ("attachments_scanresult", "attachments_scan_result_immutable"): BEFORE_CHANGE,
    ("audit_review_accessreview", "access_review_immutable"): BEFORE_CHANGE,
    ("audit_review_accessreviewitem", "access_review_item_immutable"): BEFORE_CHANGE,
    ("audit_review_review", "review_immutable"): BEFORE_CHANGE,
    ("audit_review_reviewnote", "review_note_immutable"): BEFORE_CHANGE,
    ("audit_review_workspaceuse", "workspace_use_immutable"): BEFORE_CHANGE,
    ("checklists_checklisttemplate", "checklist_template_history"): BEFORE_WRITE,
    ("checklists_checklistrun", "checklist_run_history"): BEFORE_WRITE,
    ("checklists_itemresult", "checklist_result_history"): BEFORE_WRITE,
    ("checklists_followup", "checklist_followup_history"): BEFORE_WRITE,
    ("checklists_onboardingrun", "onboarding_run_history"): BEFORE_WRITE,
    ("checklists_onboardingrun", "onboarding_revision"): AFTER | INSERT | UPDATE,
    ("checklists_onboardingstep", "onboarding_step_history"): BEFORE_WRITE,
    ("client_notices_acknowledgement", "client_notices_acknowledgement_history"): BEFORE_CHANGE,
    ("client_notices_delivery", "client_notice_delivery_immutable"): BEFORE_CHANGE,
    ("client_notices_followup", "client_notices_follow_up_immutable"): BEFORE_CHANGE,
    ("client_notices_notice", "client_notices_notice_history"): BEFORE_CHANGE,
    ("client_notices_notice", "client_notices_audience"): AFTER | INSERT,
    ("client_notices_recipient", "client_notices_recipient_history"): BEFORE_CHANGE,
    ("client_notices_recipient", "client_notices_recipients"): AFTER_STATEMENT | INSERT,
    ("client_notices_withdrawal", "client_notices_withdrawal_history"): BEFORE_CHANGE,
    ("continuity_disruption", "continuity_disruption_history"): BEFORE_WRITE,
    ("continuity_disruption", "continuity_disruption_revision"): AFTER | INSERT | UPDATE,
    ("continuity_exercise", "continuity_exercise_history"): BEFORE_WRITE,
    ("continuity_exercise", "continuity_exercise_revision"): AFTER | INSERT | UPDATE,
    ("core_accessrecord", "access_record_immutable"): BEFORE_CHANGE,
    ("core_auditevent", "audit_immutable"): BEFORE_CHANGE,
    ("core_auditseal", "audit_seal_immutable"): BEFORE_CHANGE,
    ("core_auditsealmember", "audit_member_immutable"): BEFORE_CHANGE,
    ("core_changereason", "change_reason_no_delete"): BEFORE | DELETE,
    ("core_labcertificatefile", "lab_certificate_file_immutable"): BEFORE_CHANGE,
    ("core_lablogo", "lab_logo_immutable"): BEFORE_CHANGE,
    ("core_recordrevision", "record_revision_immutable"): BEFORE_CHANGE,
    ("core_signoff", "sign_off_immutable"): BEFORE_CHANGE,
    ("decision_tables_decisiontable", "decision_table_no_delete"): BEFORE | DELETE,
    ("decision_tables_decisiontable", "decision_table_published"): AFTER | INSERT | UPDATE,
    ("decision_tables_decisiontable", "decision_table_purpose_fixed"): BEFORE | UPDATE,
    ("decision_tables_decisiontablerecipient", "decision_recipient_immutable"): BEFORE_CHANGE,
    ("decision_tables_decisiontablerecipient", "decision_recipient_named"): BEFORE | INSERT,
    ("decision_tables_decisiontablerow", "decision_row_immutable"): BEFORE_CHANGE,
    ("decision_tables_decisiontablerow", "decision_row_limit"): BEFORE | INSERT,
    ("decision_tables_decisiontableversion", "decision_table_outputs"): AFTER | INSERT,
    ("decision_tables_decisiontableversion", "decision_version_immutable"): BEFORE_CHANGE,
    ("decision_tables_decisiontableversion", "decision_version_published"): AFTER | INSERT,
    ("desk_emergencyaccess", "emergency_access_immutable"): BEFORE_CHANGE,
    ("desk_emergencyreview", "emergency_review_allowed"): BEFORE | INSERT,
    ("desk_emergencyreview", "emergency_review_immutable"): BEFORE_CHANGE,
    ("desk_fulfilmentchange", "desk_fulfilment_immutable"): BEFORE_CHANGE,
    ("desk_fulfilmentline", "desk_fulfilment_line_immutable"): BEFORE_CHANGE,
    ("desk_notemention", "desk_note_mention_immutable"): BEFORE_CHANGE,
    ("desk_problemreason", "desk_problem_reason_history"): BEFORE_CHANGE,
    ("desk_ratingdecision", "desk_rating_decision_immutable"): BEFORE_CHANGE,
    ("desk_ratinginvitation", "desk_rating_invitation_immutable"): BEFORE_CHANGE,
    ("desk_replytemplate", "desk_reply_template_history"): BEFORE_CHANGE,
    ("desk_requestentry", "desk_entry_capacity"): BEFORE | INSERT,
    ("desk_requestentry", "desk_entry_immutable"): BEFORE_CHANGE,
    ("desk_servicerequest", "desk_duplicate"): BEFORE_WRITE,
    ("desk_servicerequest", "desk_ticket_reason"): BEFORE | INSERT | UPDATE,
    ("desk_shifthandover", "desk_shift_handover_immutable"): BEFORE_CHANGE,
    ("desk_shifthandoverend", "desk_shift_handover_end_immutable"): BEFORE_CHANGE,
    ("desk_ticketfollow", "desk_ticket_follow_history"): BEFORE_CHANGE,
    ("desk_tickettag", "desk_ticket_tag_history"): BEFORE_CHANGE,
    ("documents_changedocument", "change_document_guard"): BEFORE_WRITE,
    ("documents_changeplan", "change_plan_guard"): BEFORE_WRITE,
    ("documents_changerecord", "change_record_guard"): BEFORE_WRITE,
    ("documents_changerecord", "change_record_revision"): AFTER | INSERT | UPDATE,
    ("documents_trainingneed", "change_training_guard"): BEFORE_WRITE,
    ("documents_document", "document_guard"): BEFORE_CHANGE,
    ("documents_document", "document_laboratory_guard"): BEFORE | UPDATE,
    ("documents_readingassignment", "document_reading_assignment_guard"): BEFORE_CHANGE,
    ("documents_readingrequest", "document_reading_request_guard"): BEFORE_WRITE,
    ("documents_review", "document_review_immutable"): BEFORE_CHANGE,
    ("documents_review", "document_review_insert"): BEFORE | INSERT,
    ("documents_version", "document_version_guard"): BEFORE_CHANGE,
    ("documents_version", "document_version_reading"): BEFORE | INSERT | UPDATE,
    ("documents_version", "document_version_rejection_guard"): BEFORE | INSERT | UPDATE,
    ("documents_versionfile", "document_version_file_immutable"): BEFORE_CHANGE,
    ("equipment_asset", "equipment_asset_history"): BEFORE_WRITE,
    ("equipment_asset", "equipment_revision"): AFTER | INSERT | UPDATE,
    ("equipment_event", "equipment_event_history"): BEFORE_WRITE,
    ("internal_audits_audit", "internal_audit_guard"): BEFORE_CHANGE,
    ("internal_audits_audit", "internal_audit_laboratory_guard"): BEFORE | UPDATE,
    ("internal_audits_audit", "internal_audit_signs_examined"): BEFORE | INSERT | UPDATE,
    ("internal_audits_auditauditor", "internal_audit_auditor_guard"): BEFORE_CHANGE,
    ("internal_audits_auditauditor", "internal_audit_auditor_insert"): BEFORE | INSERT,
    ("internal_audits_auditcoverage", "internal_audit_coverage_guard"): BEFORE_WRITE,
    ("internal_audits_auditfile", "internal_audit_file_guard"): BEFORE_WRITE,
    ("internal_audits_auditfileblob", "internal_audit_file_blob_immutable"): BEFORE_CHANGE,
    ("internal_audits_auditfiledownload", "internal_audit_file_download_immutable"): BEFORE_CHANGE,
    ("internal_audits_auditsettings", "internal_audit_settings_guard"): BEFORE | DELETE,
    ("internal_audits_checklistquestion", "internal_audit_question_guard"): BEFORE_CHANGE,
    ("internal_audits_checklistquestion", "internal_audit_question_insert"): BEFORE | INSERT,
    ("internal_audits_examinedrecord", "internal_audit_examined_guard"): BEFORE_WRITE,
    ("internal_audits_externalassessment", "external_assessment_guard"): BEFORE_CHANGE,
    ("internal_audits_externalfinding", "external_finding_guard"): BEFORE_WRITE,
    ("internal_audits_externalfindinglink", "external_finding_link_guard"): BEFORE_WRITE,
    ("internal_audits_finding", "internal_audit_finding_guard"): BEFORE_CHANGE,
    ("internal_audits_finding", "internal_audit_finding_insert"): BEFORE | INSERT,
    ("internal_audits_findinglink", "internal_audit_link_guard"): BEFORE_CHANGE,
    ("internal_audits_programme", "internal_audit_programme_guard"): BEFORE_WRITE,
    ("internal_audits_programmeapproval", "internal_audit_programme_approval_applied"): AFTER
    | INSERT,
    (
        "internal_audits_programmeapproval",
        "internal_audit_programme_approval_immutable",
    ): BEFORE_CHANGE,
    ("internal_audits_programmeapproval", "internal_audit_programme_approval_insert"): BEFORE
    | INSERT,
    ("internal_audits_programmeitem", "internal_audit_programme_item_guard"): BEFORE_WRITE,
    ("inventory_item", "inventory_item_history"): BEFORE_WRITE,
    ("inventory_item", "inventory_item_revision"): AFTER | UPDATE,
    ("inventory_itemedit", "inventory_edit_immutable"): BEFORE_CHANGE,
    ("inventory_itemedit", "inventory_edit_insert"): BEFORE | INSERT,
    ("inventory_lot", "inventory_lot_balance"): AFTER | INSERT | UPDATE,
    ("inventory_lot", "inventory_lot_history"): BEFORE_WRITE,
    ("inventory_movement", "inventory_movement_immutable"): BEFORE_CHANGE,
    ("inventory_movement", "inventory_movement_insert"): BEFORE | INSERT,
    ("labeval_changedecision", "eval_change_guard"): BEFORE_CHANGE,
    ("labeval_changedecision", "eval_change_version"): BEFORE | INSERT,
    ("labeval_changenotice", "eval_notice_guard"): BEFORE_CHANGE,
    ("labeval_exceptionresolution", "eval_resolution_guard"): BEFORE_CHANGE,
    ("labeval_exceptionresolution", "eval_resolution_insert"): BEFORE | INSERT,
    ("labeval_linkremoval", "eval_removal_guard"): BEFORE_CHANGE,
    ("labeval_readinessanswer", "eval_answer_guard"): BEFORE_CHANGE,
    ("labeval_readinessanswer", "eval_answer_insert"): BEFORE | INSERT,
    ("labeval_readinessitem", "eval_item_guard"): BEFORE_CHANGE,
    ("labeval_readinessitem", "eval_item_insert"): BEFORE | INSERT,
    ("labeval_releasedecision", "eval_decision_guard"): BEFORE_WRITE,
    ("labeval_requirement", "eval_requirement_guard"): BEFORE_WRITE,
    ("labeval_risklevel", "eval_risk_guard"): BEFORE_CHANGE,
    ("labeval_softwaresystem", "eval_system_guard"): BEFORE_CHANGE,
    ("labeval_softwareversion", "eval_approval_guard"): BEFORE | INSERT | UPDATE,
    ("labeval_softwareversion", "eval_version_guard"): BEFORE_WRITE,
    ("labeval_systemlink", "eval_link_guard"): BEFORE_CHANGE,
    ("labeval_systemreview", "eval_review_guard"): BEFORE_CHANGE,
    ("labeval_systemreview", "eval_signed_review"): BEFORE | INSERT,
    ("labeval_testrun", "eval_correction_guard"): BEFORE | INSERT,
    ("labeval_testrun", "eval_run_guard"): BEFORE_CHANGE,
    ("labeval_testrun", "eval_run_links"): AFTER | INSERT,
    ("labeval_testrun_evidence", "eval_run_evidence"): AFTER | INSERT,
    ("labeval_testrun_evidence", "eval_run_link_guard"): BEFORE_CHANGE,
    ("labeval_validationevidence", "eval_evidence_guard"): BEFORE_CHANGE,
    ("labeval_validationevidenceblob", "eval_evidence_blob_guard"): BEFORE_CHANGE,
    ("labeval_validationexception", "eval_exception_guard"): BEFORE_CHANGE,
    ("labeval_validationexception", "eval_exception_insert"): BEFORE | INSERT,
    ("labeval_validationplan", "eval_plan_guard"): BEFORE_WRITE,
    ("labeval_validationtest", "eval_test_guard"): BEFORE_CHANGE,
    ("labeval_validationtest", "eval_test_links"): AFTER | INSERT,
    ("labeval_validationtest_requirements", "eval_test_link_guard"): BEFORE_CHANGE,
    ("labeval_validationtest_requirements", "eval_test_requirements"): AFTER | INSERT,
    ("links_externalrecordlink", "internal_audit_examined_link_type"): BEFORE | UPDATE,
    ("links_externalrecordlink", "nonconformance_carried_link_type"): BEFORE | UPDATE,
    ("locations_performinglaboratory", "keep_laboratory"): BEFORE | DELETE,
    ("locations_region", "keep_region"): BEFORE | DELETE,
    ("management_reviews_action", "management_action_history"): BEFORE_WRITE,
    ("management_reviews_review", "management_review_history"): BEFORE_WRITE,
    ("nonconformance_capa", "capa_check_kept"): AFTER | UPDATE,
    ("nonconformance_capa", "nonconformance_capa_reopen_ends_watch"): AFTER | UPDATE,
    ("nonconformance_capaactionextension", "nonconformance_capa_extension_history"): BEFORE_CHANGE,
    ("nonconformance_capacheck", "capa_check_immutable"): BEFORE_CHANGE,
    ("nonconformance_capaclosing", "nonconformance_capa_closing_history"): BEFORE_CHANGE,
    ("nonconformance_capadecisionsignature", "nonconformance_capa_decision_history"): BEFORE_CHANGE,
    ("nonconformance_capaevidencedownload", "capa_evidence_download_immutable"): BEFORE_CHANGE,
    ("nonconformance_capaevidencefile", "capa_evidence_file_immutable"): BEFORE_CHANGE,
    ("nonconformance_capaevidencefileblob", "capa_evidence_file_blob_immutable"): BEFORE_CHANGE,
    ("nonconformance_capaevidencelink", "capa_evidence_link_history"): BEFORE_WRITE,
    ("nonconformance_capalink", "nonconformance_capa_link_history"): BEFORE_CHANGE,
    ("nonconformance_equipmentlink", "nonconformance_equipment_link_history"): BEFORE_WRITE,
    ("nonconformance_externallink", "nonconformance_external_link_history"): BEFORE_WRITE,
    ("nonconformance_filedownload", "nonconformance_file_download_immutable"): BEFORE_CHANGE,
    ("nonconformance_indicator", "indicator_history"): BEFORE_WRITE,
    ("nonconformance_indicatorreview", "indicator_review_history"): BEFORE_WRITE,
    ("nonconformance_indicatorvalue", "indicator_value_history"): BEFORE_WRITE,
    ("nonconformance_nonconformanceclosing", "nonconformance_closing_history"): BEFORE_CHANGE,
    ("nonconformance_planapproval", "nonconformance_plan_approval_history"): BEFORE_CHANGE,
    (
        "nonconformance_possiblerecurrence",
        "nonconformance_possible_recurrence_history",
    ): BEFORE_CHANGE,
    ("nonconformance_proficiencyevent", "nonconformance_proficiency_history"): BEFORE_WRITE,
    ("nonconformance_recordfile", "nonconformance_file_immutable"): BEFORE_CHANGE,
    ("nonconformance_recordfileblob", "nonconformance_file_blob_immutable"): BEFORE_CHANGE,
    ("nonconformance_recurrencewatch", "nonconformance_recurrence_watch_history"): BEFORE_WRITE,
    ("nonconformance_relation", "nonconformance_relation_history"): BEFORE_CHANGE,
    ("nonconformance_servicerisk", "service_risk_history"): BEFORE_WRITE,
    ("nonconformance_serviceriskreview", "service_risk_review_history"): BEFORE_WRITE,
    ("nonconformance_trend", "nonconformance_ticket_trend_history"): BEFORE | INSERT | UPDATE,
    ("nonconformance_trend", "nonconformance_trend_complete"): AFTER | INSERT,
    ("nonconformance_trend", "nonconformance_trend_history"): BEFORE_CHANGE,
    ("nonconformance_trendcount", "nonconformance_ticket_count_history"): BEFORE | INSERT,
    ("nonconformance_trendcount", "nonconformance_trend_count_history"): BEFORE_WRITE,
    ("nonconformance_trendrule", "nonconformance_ticket_rule_history"): BEFORE | UPDATE,
    ("nonconformance_trendrule", "nonconformance_trend_rule_history"): BEFORE_CHANGE,
    ("pickups_escalation", "pickups_escalation_immutable"): BEFORE_CHANGE,
    ("pickups_occurrence", "pickups_occurrence_immutable"): BEFORE_CHANGE,
    ("pickups_outcome", "pickups_outcome_immutable"): BEFORE_CHANGE,
    ("pickups_schedule", "pickups_schedule_immutable"): BEFORE_CHANGE,
    ("pickups_stop", "pickups_stop_immutable"): BEFORE_CHANGE,
    ("privacy_checkmethod", "privacy_method_history"): BEFORE_CHANGE,
    ("privacy_disclosure", "privacy_disclosure_history"): BEFORE_CHANGE,
    ("privacy_disclosure", "privacy_disclosure_target"): BEFORE | INSERT,
    ("privacy_incident", "incident_history"): BEFORE_CHANGE,
    ("privacy_incidentrecord", "incident_record_history"): BEFORE_CHANGE,
    ("privacy_incidentrecord", "incident_reference_guard"): BEFORE | INSERT,
    ("privacy_incidentrevision", "incident_revision_history"): BEFORE_CHANGE,
    ("privacy_methodchange", "privacy_method_changes"): BEFORE_CHANGE,
    ("privacy_privacyrequest", "privacy_request_history"): BEFORE_CHANGE,
    ("privacy_requestperiod", "privacy_period_history"): BEFORE_CHANGE,
    ("privacy_verification", "privacy_verification_history"): BEFORE_CHANGE,
    ("request_forms_fieldvalue", "request_forms_value_immutable"): BEFORE_CHANGE,
    ("request_forms_filledform", "request_forms_filled_immutable"): BEFORE_CHANGE,
    ("request_forms_supplystockcount", "supply_stock_count_immutable"): BEFORE_CHANGE,
    ("retention_holdchange", "retention_hold_immutable"): BEFORE_CHANGE,
    ("retention_reviewperiod", "retention_period_immutable"): BEFORE_CHANGE,
    ("routing_rule", "routing_placement_kind"): BEFORE | UPDATE,
    ("routing_rule", "routing_rule_no_delete"): BEFORE | DELETE,
    ("routing_rule", "routing_rule_published"): AFTER | INSERT | UPDATE,
    ("routing_rulerevision", "routing_check_triggers"): BEFORE | INSERT,
    ("routing_rulerevision", "routing_placement_destination"): BEFORE | INSERT,
    ("routing_rulerevision", "routing_revision_immutable"): BEFORE_CHANGE,
    ("routing_rulerevision", "routing_revision_published"): AFTER | INSERT,
    ("routing_rulerevision", "routing_table_purpose"): BEFORE | INSERT,
    ("routing_rulerun", "routing_run_attribution"): BEFORE | INSERT,
    ("routing_rulerun", "routing_run_immutable"): BEFORE_CHANGE,
    ("ticket_mail_delivery", "ticket_mail_delivery_history"): BEFORE_CHANGE,
    ("ticket_mail_heldfile", "ticket_mail_heldfile_history"): BEFORE_CHANGE,
    ("ticket_mail_heldmessage", "ticket_mail_heldmessage_history"): BEFORE_CHANGE,
    ("ticket_mail_mailboxitem", "ticket_mail_mailboxitem_history"): BEFORE_CHANGE,
    ("ticket_mail_receipt", "ticket_mail_receipt_history"): BEFORE_CHANGE,
    ("ticket_mail_review", "ticket_mail_review_history"): BEFORE_CHANGE,
    ("ticket_tasks_plan", "ticket_task_plan_history"): BEFORE_CHANGE,
    ("ticket_tasks_task", "ticket_task_history"): BEFORE_WRITE,
    ("training_assessment", "training_assessment_history"): BEFORE_CHANGE,
    ("training_assessment", "training_assessment_order"): BEFORE | INSERT,
    ("training_assessment", "training_elements"): AFTER | INSERT,
    ("training_assessmentelement", "training_assessmentelement_history"): BEFORE_CHANGE,
    ("training_assessmentelement", "training_element_limit"): AFTER | INSERT,
    ("training_assessmentrecord", "training_assessmentrecord_history"): BEFORE_CHANGE,
    ("training_authorization", "training_authorization_history"): BEFORE_CHANGE,
    ("training_authorization", "training_authorization_order"): BEFORE | INSERT,
    ("training_authorizationrecord", "training_authorizationrecord_history"): BEFORE_CHANGE,
    ("training_credential", "training_credential_guard"): BEFORE_WRITE,
    ("training_credential", "training_credential_revision"): AFTER | INSERT | UPDATE,
    ("training_credentialfile", "training_credential_file_history"): BEFORE_CHANGE,
    ("training_declarationassignment", "declaration_guard"): BEFORE_WRITE,
    ("training_declarationassignment", "declaration_revision"): AFTER | INSERT | UPDATE,
    ("training_declarationassignment", "declaration_progress"): AFTER | UPDATE,
    ("training_declarationresponse", "declaration_response_history"): BEFORE_CHANGE,
    ("training_declarationresponse", "declaration_response_insert"): BEFORE | INSERT,
    ("training_declarationresponse", "declaration_response_progress"): AFTER | INSERT,
    ("training_declarationreview", "declaration_review_history"): BEFORE_CHANGE,
    ("training_declarationreview", "declaration_review_insert"): BEFORE | INSERT,
    ("training_declarationreview", "declaration_review_progress"): AFTER | INSERT,
    ("training_personnelfile", "training_personnel_guard"): BEFORE_WRITE,
    ("training_personnelfile", "training_personnel_revision"): AFTER | INSERT | UPDATE,
    ("training_withdrawal", "training_withdrawal_date"): BEFORE | INSERT,
    ("training_withdrawal", "training_withdrawal_history"): BEFORE_CHANGE,
    ("training_attendance", "training_attendance_history"): BEFORE_CHANGE,
    ("training_attendance", "training_roster_limit"): AFTER | INSERT,
    ("training_review", "training_independent_review"): BEFORE | INSERT,
    ("training_review", "training_review_history"): BEFORE_CHANGE,
    ("training_trainingrecord", "training_record_history"): BEFORE_CHANGE,
    ("training_trainingrevision", "training_revision_history"): BEFORE_CHANGE,
    ("training_trainingrevision", "training_revision_order"): BEFORE | INSERT,
    ("training_trainingrevision", "training_roster"): AFTER | INSERT,
    ("webhooks_delivery", "webhook_delivery_final"): BEFORE | UPDATE,
    ("webhooks_delivery", "webhook_delivery_guard"): BEFORE_CHANGE,
    ("webhooks_deliveryattempt", "webhook_attempt_immutable"): BEFORE_CHANGE,
    ("webhooks_subscription", "webhook_subscription_guard"): BEFORE_CHANGE,
    ("webhooks_subscription", "webhook_subscription_revision"): BEFORE | UPDATE,
    ("work_time_timeentry", "work_time_immutable"): BEFORE_CHANGE,
    ("work_time_timeentry", "work_time_check_entry"): BEFORE | INSERT,
}

INBOUND_TRIGGERS = {
    ("inbound_activity", "inbound_activity_immutable"): BEFORE_CHANGE,
    ("inbound_connection", "inbound_identity_immutable"): BEFORE | UPDATE,
    ("inbound_receipt", "inbound_receipt_immutable"): BEFORE_CHANGE,
    ("inbound_token", "inbound_revocation_immutable"): BEFORE | UPDATE,
    ("inbound_token", "inbound_token_immutable"): BEFORE_CHANGE,
    ("nonconformance_externalorigin", "nonconformance_origin_history"): BEFORE_CHANGE,
}


@dataclass(frozen=True)
class HistoryIntegrity:
    expected: int
    problems: tuple[tuple[str, str, str], ...] = ()
    unavailable: bool = False

    @property
    def passed(self):
        return bool(self.expected) and not self.unavailable and not self.problems


def _installed(expected):
    # Match the same relations that unqualified Django table names resolve to.
    # A replica-only trigger does not fire for ordinary writes. An origin trigger
    # also needs this connection to be applying ordinary writes.
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT c.relname, t.tgname, t.tgtype,
                   t.tgenabled = 'A' OR (t.tgenabled = 'O'
                       AND pg_catalog.current_setting('session_replication_role') <> 'replica')
            FROM pg_catalog.pg_trigger t
            JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid
            WHERE NOT t.tgisinternal AND pg_catalog.pg_table_is_visible(c.oid)
              AND c.relname = ANY(%s)
            """,
            [sorted({table for table, name in expected})],
        )
        return {(table, name): (kind, enabled) for table, name, kind, enabled in cursor}


def check_history():
    """Read the live PostgreSQL catalogue once. Never touch history rows or attempt repairs."""
    expected = TRIGGERS
    if apps.is_installed("inbound"):
        expected = expected | INBOUND_TRIGGERS
    try:
        # Roll back only the failed query when called inside Security settings' reading.
        with transaction.atomic():
            installed = _installed(expected)
    except DatabaseError:
        return HistoryIntegrity(len(expected), unavailable=True)

    problems = []
    for (table, name), kind in expected.items():
        found = installed.get((table, name))
        if found is None:
            problems.append((table, name, "Missing"))
        elif not found[1]:
            problems.append((table, name, "Disabled for application writes"))
        elif found[0] != kind:
            problems.append((table, name, "Unexpected trigger events or timing"))
    return HistoryIntegrity(len(expected), tuple(problems))


def history_integrity_status(viewer):
    """Deployment metadata only. No regional records or counts are read."""
    require_role(viewer, *SECURITY_ROLES)
    return check_history()
