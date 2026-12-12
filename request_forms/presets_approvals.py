"""Administrative tracking forms loaded with the standard ticket form presets."""

from .presets import K, PresetField, PresetStep, PresetTask, PresetTemplate

REQUEST_REVIEW = PresetStep(
    "request-review",
    "Request review",
    "Check that the reference identifies the request and that its status is current.",
)
RECORDS_REVIEW = PresetStep(
    "records-review",
    "Records review",
    "Check the references and versions recorded on the ticket.",
)
RECORD_OUTCOME = PresetTask(
    "record-outcome",
    "Record the outcome",
    "Record the status and link the referenced record when available.",
)


def _tracking_form(
    key, name, category, reference_label, *, portal=True, records_review=False
) -> PresetTemplate:
    return PresetTemplate(
        key,
        name,
        category,
        description="Track an existing request by its reference number.",
        instructions="Enter reference numbers and describe the status update you need. "
        "Keep names and record contents in their source system.",
        offered_in_portal=portal,
        fields=(
            PresetField("request-reference", reference_label, K.SHORT_TEXT, required=True),
            PresetField("update-needed", "What update do you need?", K.LONG_TEXT, required=True),
        ),
        approval_steps=(REQUEST_REVIEW, RECORDS_REVIEW) if records_review else (REQUEST_REVIEW,),
        task_recipes=(RECORD_OUTCOME,),
    )


ALL_TRACKING = (
    _tracking_form(
        "add-on-request-status",
        "Add-on request status",
        "add-on-cancellation",
        "Order or add-on request number",
    ),
    _tracking_form(
        "priority-request-status",
        "Priority request status",
        "turnaround-delay",
        "Order or priority request number",
    ),
    _tracking_form(
        "repeat-request-status",
        "Retest or re-analysis request status",
        "add-on-cancellation",
        "Order or repeat request number",
    ),
    _tracking_form(
        "report-amendment-status",
        "Report amendment or reissue status",
        "report-amendment",
        "Report or amendment request number",
        records_review=True,
    ),
    _tracking_form(
        "sample-disposition-status",
        "Sample retention, return or release status",
        "sample-problem",
        "Sample or disposition request number",
    ),
    _tracking_form(
        "system-change-status",
        "System change request status",
        "account-change",
        "Change request number",
        portal=False,
        records_review=True,
    ),
    _tracking_form(
        "technical-support-status",
        "Technical support request status",
        "report-delivery",
        "Support request number",
        portal=False,
    ),
)

CLINICAL_TRACKING = (
    _tracking_form(
        "referral-request-status",
        "Referral request status",
        "requisition-information",
        "Order or referral request number",
    ),
    _tracking_form(
        "test-listing-request-status",
        "Test listing request status",
        "service-information",
        "Test listing request number",
    ),
    _tracking_form(
        "sample-exception-status",
        "Sample exception request status",
        "sample-problem",
        "Sample or exception request number",
    ),
)

ANALYSIS_TRACKING = (
    _tracking_form(
        "analysis-request-status",
        "Analysis request status",
        "service-information",
        "Project or analysis request number",
    ),
    _tracking_form(
        "subcontract-request-status",
        "Subcontract request status",
        "service-information",
        "Project or subcontract request number",
    ),
)
