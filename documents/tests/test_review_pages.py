"""The review pages as each audience reaches them: the Set review period and Review version forms
(who may open them, what each answers, the password entered again, stale forms and unavailable
versions), the list's Next review column and Review due view, the document page's Periodic review
panel, notices and history. Synthetic data only."""

import re
from datetime import timedelta
from html import unescape

import pytest
from django.conf import settings
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from attachments.inspection import inspect_bytes
from core.models import LabModule, SignOff
from documents import selectors, services
from documents.models import Review, ReviewOutcome, Version, VersionFile
from tests.signing_helpers import history_fields, signing_data

from .conftest import PASSWORD, grant
from .test_reviews import (
    approve,
    at,
    fresh,
    in_effect,
    new_document,
    review,
    set_period,
    submit,
    upload,
)

NO_CHANGE = ReviewOutcome.NO_CHANGE
REVISION = ReviewOutcome.REVISION_NEEDED


def period_url(document):
    return reverse("documents:review-period", args=[document.pk])


def review_url(document, version):
    return reverse("documents:version-review", args=[document.pk, version.pk])


def detail_url(document):
    return reverse("documents:detail", args=[document.pk])


def text_of(response):
    """The page's main content: the page help beside it quotes every label of the page."""
    html = unescape(response.content.decode())
    start = html.find("<main")
    return html[start : html.find("</main>", start)] if start != -1 else html


@pytest.fixture
def document(module_on, lead, team):
    return new_document(lead, team)


@pytest.fixture
def current(lead, director, document, pdf):
    return in_effect(lead, director, document, pdf)


def signed_in(client, user):
    client.force_login(user)
    return client


def review_form(
    version_document, signer, outcome=NO_CHANGE, note="", password=PASSWORD, revision=None
):
    return {
        "outcome": outcome,
        "note": note,
        **signing_data(signer, password),
        **history_fields(signer, "document", version_document.pk),
        "shown_digest": services.digest_shown(
            services.review_shown(
                fresh(version_document), version_document.versions.order_by("-pk").first()
            ),
            signer,
        ),
        "expected_revision": fresh(version_document).revision if revision is None else revision,
    }


def messages_of(response):
    return [str(m) for m in response.context["messages"]]


# ------------------------------------------------------------------------------ who reaches what


AUDIENCES = ["anonymous", "portal", "no_role", "tech", "agent", "policy_approver", "lead"]
AUDIENCES += ["admin", "director"]

#            Set review period     Review version
PERIOD_EXPECTED = {
    "anonymous": 302,
    "portal": 403,
    "no_role": 403,
    "tech": 403,
    "agent": 403,
    "policy_approver": 403,
    "lead": 200,
    "admin": 200,
    "director": 403,
}
# A reader who does not read every version of the document has no version form: not found, as
# for the approval form. A supervisor without the capability reads every version and may not
# review it.
REVIEW_EXPECTED = {
    "anonymous": 302,
    "portal": 403,
    "no_role": 403,
    "tech": 404,
    "agent": 404,
    "policy_approver": 404,
    "lead": 403,
    "admin": 403,
    "director": 200,
}


def account(request, name):
    return None if name == "anonymous" else request.getfixturevalue(name)


@pytest.mark.django_db
@pytest.mark.parametrize("method", ["get", "head", "post"])
@pytest.mark.parametrize("audience", AUDIENCES)
def test_the_review_period_form_for_each_audience(
    request, client, document, current, audience, method
):
    who = account(request, audience)
    if who is not None:
        signed_in(client, who)
    answer = getattr(client, method)(period_url(document))
    assert answer.status_code == PERIOD_EXPECTED[audience], (audience, method)
    if audience == "anonymous":
        assert answer["Location"].startswith(reverse(settings.LOGIN_URL))
    assert fresh(document).review_months is None


@pytest.mark.django_db
@pytest.mark.parametrize("method", ["get", "head", "post"])
@pytest.mark.parametrize("audience", AUDIENCES)
def test_the_review_form_for_each_audience(request, client, document, current, audience, method):
    who = account(request, audience)
    if who is not None:
        signed_in(client, who)
    answer = getattr(client, method)(review_url(document, current))
    assert answer.status_code == REVIEW_EXPECTED[audience], (audience, method)
    if audience == "anonymous":
        assert answer["Location"].startswith(reverse(settings.LOGIN_URL))
    assert not Review.objects.exists()


@pytest.mark.django_db
def test_a_supervisor_with_the_capability_opens_the_review_form(client, document, current, lead):
    grant(lead, "approve_procedures")
    signed_in(client, lead)
    assert client.get(review_url(document, current)).status_code == 200


@pytest.mark.django_db
@pytest.mark.parametrize("method", ["get", "head", "post"])
@pytest.mark.parametrize("who", ["lead", "director"])
def test_module_off_every_review_address_is_not_found(
    request, client, document, current, who, method
):
    LabModule.objects.filter(key="documents").update(is_enabled=False)
    signed_in(client, request.getfixturevalue(who))
    for url in (period_url(document), review_url(document, current)):
        assert getattr(client, method)(url).status_code == 404, (url, method)
    assert not Review.objects.exists() and fresh(document).review_months is None


@pytest.mark.django_db
def test_a_version_of_another_document_is_not_found(
    client, document, current, lead, director, team, pdf
):
    other = new_document(lead, team, number="SOP-CHEM-099")
    foreign = in_effect(lead, director, other, pdf)
    signed_in(client, director)
    assert client.get(review_url(document, foreign)).status_code == 404
    assert (
        client.post(review_url(document, foreign), review_form(document, director)).status_code
        == 404
    )
    assert not Review.objects.exists()


# ------------------------------------------------------------------------------ review period


@pytest.mark.django_db
@pytest.mark.parametrize("who", ["lead", "admin"])
def test_a_supervisor_sets_changes_and_clears_the_period_on_the_page(
    request, client, document, current, who
):
    signed_in(client, request.getfixturevalue(who))
    form = client.get(period_url(document))
    assert form.status_code == 200
    page = text_of(form)
    assert "Review period now" in page and "None" in page and "Next review now" in page
    assert "Version in effect" in page and f"{current.label}, from" in page
    revision = fresh(document).revision
    done = client.post(
        period_url(document),
        {"review_months": "12", "reason": "The laboratory's rule.", "expected_revision": revision},
        follow=True,
    )
    assert done.redirect_chain[-1][0] == detail_url(document)
    assert "Review period saved." in messages_of(done)
    assert fresh(document).review_months == 12 and fresh(document).revision == revision + 1
    assert "Every 12 months" in text_of(done)
    # The form now shows the period and the next review it gives.
    form = client.get(period_url(document))
    assert 'value="12"' in text_of(form)
    assert services.add_months(current.effective_from, 12).isoformat() in text_of(form)
    # Cleared with an empty value.
    client.post(
        period_url(document),
        {"review_months": "", "reason": "Not on a period.", "expected_revision": revision + 1},
    )
    assert fresh(document).review_months is None


@pytest.mark.django_db
def test_the_same_period_saves_nothing_and_says_so(client, document, current, lead):
    set_period(lead, document, 12)
    signed_in(client, lead)
    revision = fresh(document).revision
    done = client.post(
        period_url(document),
        {"review_months": "12", "reason": "Again.", "expected_revision": revision},
        follow=True,
    )
    assert "No changes to save." in messages_of(done)
    assert fresh(document).revision == revision


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("months", "reason", "field"),
    [
        ("0", "Because.", "review_months"),
        ("61", "Because.", "review_months"),
        ("-4", "Because.", "review_months"),
        ("abc", "Because.", "review_months"),
        ("12.5", "Because.", "review_months"),
        ("12", "", "reason"),
        ("12", "   ", "reason"),
    ],
)
def test_the_period_form_refuses_what_the_service_refuses(
    client, document, current, lead, months, reason, field
):
    signed_in(client, lead)
    revision = fresh(document).revision
    answer = client.post(
        period_url(document),
        {"review_months": months, "reason": reason, "expected_revision": revision},
    )
    assert answer.status_code == 200
    assert list(answer.context["form"].errors) == [field]
    assert fresh(document).review_months is None and fresh(document).revision == revision


@pytest.mark.django_db
def test_a_stale_period_form_is_drawn_again_with_the_input_kept(
    client, document, current, lead, team
):
    drawn = fresh(document).revision
    services.edit_document(
        actor=lead,
        document=fresh(document),
        title="Glucose assay, revised title",
        owner_team=team,
        expected_revision=drawn,
        reason="Correct the details of the synthetic document.",
    )
    signed_in(client, lead)
    answer = client.post(
        period_url(document),
        {"review_months": "18", "reason": "My typed reason.", "expected_revision": drawn},
    )
    page = text_of(answer)
    assert answer.status_code == 200 and "changed after you opened" in page
    assert "Glucose assay, revised title" in page and "My typed reason." in page
    assert 'value="18"' in page
    assert f'value="{fresh(document).revision}"' in page
    assert fresh(document).review_months is None


@pytest.mark.django_db
def test_a_supervisor_role_lost_while_the_period_form_was_open(client, document, current, lead):
    drawn = fresh(document).revision
    signed_in(client, lead)
    lead.groups.clear()
    same = client.post(
        period_url(document), {"review_months": "6", "reason": "x", "expected_revision": drawn}
    )
    assert same.status_code == 403
    assert fresh(document).review_months is None


@pytest.mark.django_db
@pytest.mark.parametrize("retired_in", [0, 5])
def test_a_retired_or_retiring_document_has_no_period_form(
    client, document, current, lead, retired_in
):
    services.retire_document(
        actor=lead,
        document=fresh(document),
        retired_on=timezone.localdate() + timedelta(days=retired_in),
        reason="No longer performed.",
        expected_revision=fresh(document).revision,
    )
    signed_in(client, lead)
    answer = client.get(period_url(document), follow=True)
    assert answer.redirect_chain[-1][0] == detail_url(document)
    assert services.PERIOD_RETIRED in messages_of(answer)
    refused = client.post(
        period_url(document),
        {
            "review_months": "6",
            "reason": "x",
            "expected_revision": fresh(document).revision,
        },
    )
    assert refused.status_code == 200 and services.PERIOD_RETIRED in text_of(refused)
    assert fresh(document).review_months is None


# ------------------------------------------------------------------------------ review form


@pytest.mark.django_db
def test_the_review_form_shows_what_is_signed(client, document, current, lead, director):
    set_period(lead, document, 12)
    signed_in(client, director)
    answer = client.get(review_url(document, current))
    page = text_of(answer)
    assert answer.status_code == 200
    for heading in ("What you review", "Your review", "Sign-off"):
        assert heading in page
    assert current.sha256 in page and current.original_name in page
    assert f"{current.size} bytes" in page and current.content_type in page
    assert "SOP-CHEM-012" in page and "Glucose assay" in page and "Every 12 months" in page
    assert "None of this version yet" in page
    today = timezone.localdate()
    assert f'datetime="{services.add_months(today, 12).isoformat()}"' in page
    assert "With no change needed, the next review falls due on" in page
    assert 'name="outcome"' in page and 'name="note"' in page and 'name="confirm_password"' in page
    assert f'value="{fresh(document).revision}"' in page
    # Without a review period no next review is offered.
    other = new_document(lead, document.owner_team, number="SOP-CHEM-098")
    version = in_effect(lead, director, other, current_file(current))
    page = text_of(client.get(review_url(other, version)))
    assert "has no review period" in page


def current_file(version):
    return inspect_bytes(
        version.original_name, bytes(VersionFile.objects.get(version=version).data)
    )


@pytest.mark.django_db
def test_the_review_form_shows_the_last_review_of_the_version(client, document, current, director):
    review(director, document, current, REVISION, "Out of date.")
    signed_in(client, director)
    page = text_of(client.get(review_url(document, current)))
    assert "revision needed, by" in page


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("outcome", "note", "message"),
    [
        (NO_CHANGE, "", "Review signed: no change needed."),
        (NO_CHANGE, "Read and found as written.", "Review signed: no change needed."),
        (
            REVISION,
            "Section 4 is out of date.",
            "Review signed: revision needed. A supervisor uploads the revised version as a draft.",
        ),
    ],
)
def test_an_approver_signs_a_review_with_the_password_entered_again(
    client, document, current, director, outcome, note, message
):
    signed_in(client, director)
    revision = fresh(document).revision
    done = client.post(
        review_url(document, current), review_form(document, director, outcome, note), follow=True
    )
    assert done.redirect_chain[-1][0] == detail_url(document)
    assert message in messages_of(done)
    written = Review.objects.get()
    assert (written.outcome, written.note, written.version_id) == (outcome, note, current.pk)
    assert written.sign_off.meaning == "reviewed" and written.sign_off.signed_by_id == director.pk
    assert fresh(document).revision == revision + 1


@pytest.mark.django_db
def test_a_wrong_password_writes_no_review(client, document, current, director):
    signed_in(client, director)
    revision = fresh(document).revision
    answer = client.post(
        review_url(document, current),
        review_form(document, director, REVISION, "Needs a rewrite.", password="not-it"),
    )
    page = text_of(answer)
    assert answer.status_code == 200
    assert "Incorrect password." in answer.context["form"].errors["confirm_password"]
    assert "Needs a rewrite." in page
    assert not Review.objects.exists() and not SignOff.objects.filter(meaning="reviewed").exists()
    assert fresh(document).revision == revision


@pytest.mark.django_db
def test_a_missing_password_or_outcome_or_note_is_refused_before_signing(
    client, document, current, director
):
    signed_in(client, director)
    url = review_url(document, current)
    answer = client.post(url, review_form(document, director, NO_CHANGE, password=""))
    assert "Enter your password to sign this review." in text_of(answer)
    answer = client.post(url, review_form(document, director, outcome=""))
    assert "Choose what the review found." in text_of(answer)
    answer = client.post(url, review_form(document, director, REVISION, note="  "))
    assert answer.status_code == 200 and "Say what needs to change." in text_of(answer)
    # The password was not checked on a form that was refused for something else: a wrong one
    # shows no "Incorrect password".
    answer = client.post(url, review_form(document, director, REVISION, note="", password="not-it"))
    assert "Say what needs to change." in text_of(answer)
    assert "confirm_password" not in answer.context["form"].errors
    answer = client.post(url, review_form(document, director, NO_CHANGE, note="x" * 2001))
    assert answer.status_code == 200 and not Review.objects.exists()


@pytest.mark.django_db
def test_an_account_without_a_password_cannot_sign_a_review(client, document, current, director):
    director.set_unusable_password()
    director.save()
    signed_in(client, director)
    answer = client.post(review_url(document, current), review_form(document, director))
    assert answer.status_code == 200
    assert "this review cannot be signed" in text_of(answer)
    assert not Review.objects.exists()


@pytest.mark.django_db
def test_a_form_drawn_before_the_document_changed_is_drawn_again(
    client, document, current, lead, director, team
):
    signed_in(client, director)
    drawn = fresh(document).revision
    services.edit_document(
        actor=lead,
        document=fresh(document),
        title="Glucose assay, revised title",
        owner_team=team,
        expected_revision=drawn,
        reason="Correct the details of the synthetic document.",
    )
    answer = client.post(
        review_url(document, current),
        review_form(document, director, REVISION, "My typed note.", revision=drawn),
    )
    page = text_of(answer)
    assert answer.status_code == 200 and "changed after you opened" in page
    assert "Glucose assay, revised title" in page and "My typed note." in page
    assert f'value="{fresh(document).revision}"' in page
    assert not Review.objects.exists() and not SignOff.objects.filter(meaning="reviewed").exists()
    # Posted again with the revision it now carries, it is signed.
    again = client.post(
        review_url(document, current), review_form(document, director, REVISION, "Typed.")
    )
    assert again.status_code == 302 and Review.objects.count() == 1


@pytest.mark.django_db
def test_a_capability_removed_while_the_form_was_open_shows_it_stale_not_signed(
    client, document, current, director, lead
):
    """The form was drawn when the account could approve; it no longer can. A supervisor still
    reads every version, so the form is shown again as stale with the input kept."""
    grant(lead, "approve_procedures")
    signed_in(client, lead)
    drawn = fresh(document).revision
    services.edit_document(
        actor=lead,
        document=fresh(document),
        title="Glucose assay, renamed",
        owner_team=document.owner_team,
        expected_revision=drawn,
        reason="Correct the details of the synthetic document.",
    )
    lead.user_permissions.clear()
    answer = client.post(
        review_url(document, current),
        review_form(document, lead, NO_CHANGE, "Typed.", revision=drawn),
    )
    assert answer.status_code == 200 and "changed after you opened" in text_of(answer)
    assert "Typed." in text_of(answer) and not Review.objects.exists()
    # Nothing newer than the form: not theirs any more.
    refused = client.post(review_url(document, current), review_form(document, lead, NO_CHANGE))
    assert refused.status_code == 403 and not Review.objects.exists()


@pytest.fixture
def waiting(lead, director, document, pdf):
    """A version in review, a version approved without a day, one scheduled for later."""

    def make(stage):
        version = upload(lead, document, pdf, "1")
        if stage != "draft":
            submit(lead, document, version)
        if stage in {"approved", "scheduled"}:
            approve(director, document, version)
        if stage == "scheduled":
            services.schedule_version(
                actor=lead,
                document=fresh(document),
                version_id=version.pk,
                effective_from=timezone.localdate() + timedelta(days=4),
                expected_revision=fresh(document).revision,
                reason="Release the approved document for use.",
            )
        return fresh(version)

    return make


@pytest.mark.django_db
@pytest.mark.parametrize("stage", ["draft", "in_review", "approved", "scheduled"])
def test_a_version_not_in_effect_has_no_review_form_and_the_password_is_not_checked(
    client, document, director, waiting, stage
):
    version = waiting(stage)
    signed_in(client, director)
    opened = client.get(review_url(document, version), follow=True)
    assert opened.redirect_chain[-1][0] == detail_url(document)
    assert services.REVIEW_NOT_IN_EFFECT in messages_of(opened)
    answer = client.post(
        review_url(document, version), review_form(document, director, NO_CHANGE, password="not-it")
    )
    page = text_of(answer)
    assert answer.status_code == 200 and services.REVIEW_NOT_IN_EFFECT in page
    assert "confirm_password" not in answer.context["form"].errors
    assert 'name="confirm_password"' not in page
    assert not Review.objects.exists()


@pytest.mark.django_db
def test_a_retired_version_has_no_review_form(client, document, lead, director, pdf):
    first = in_effect(
        lead, director, document, pdf, "1", day=timezone.localdate() - timedelta(days=30)
    )
    in_effect(lead, director, document, pdf, "2")
    signed_in(client, director)
    opened = client.get(review_url(document, first), follow=True)
    assert services.REVIEW_NOT_IN_EFFECT in messages_of(opened)
    answer = client.post(review_url(document, first), review_form(document, director))
    assert services.REVIEW_NOT_IN_EFFECT in text_of(answer) and not Review.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("retired_in", [0, 5])
def test_a_retired_or_retiring_document_has_no_review_form(
    client, document, current, lead, director, retired_in
):
    services.retire_document(
        actor=lead,
        document=fresh(document),
        retired_on=timezone.localdate() + timedelta(days=retired_in),
        reason="No longer performed.",
        expected_revision=fresh(document).revision,
    )
    signed_in(client, director)
    opened = client.get(review_url(document, current), follow=True)
    assert services.REVIEW_RETIRED in messages_of(opened)
    answer = client.post(
        review_url(document, current), review_form(document, director, NO_CHANGE, password="not-it")
    )
    assert services.REVIEW_RETIRED in text_of(answer)
    assert "confirm_password" not in answer.context["form"].errors
    assert not Review.objects.exists()


# ------------------------------------------------------------------------------ the list


NUMBER = re.compile(r">((?:SOP|FRM|POL|EXT)-[A-Z0-9-]+)</a>")


def numbers(response):
    return NUMBER.findall(response.content.decode())


def row_of(response, number):
    html = response.content.decode()
    start = html.index(f">{number}</a>")
    return html[html.rindex("<tr", 0, start) : html.index("</tr>", start)]


@pytest.fixture
def mixed(module_on, lead, director, team, pdf):
    """Documents in each review state, effective from a day that puts the next review where the
    name says (a period of 12 months)."""
    today = timezone.localdate()

    def make(number, days_to_next, months=12, doc_type="procedure"):
        document = new_document(lead, team, number=number, doc_type=doc_type)
        in_effect(
            lead,
            director,
            document,
            pdf,
            day=services.add_months(today + timedelta(days=days_to_next), -months),
        )
        if months:
            set_period(lead, document, months)
        return fresh(document)

    docs = {
        "overdue": make("SOP-A-OVERDUE", -10),
        "yesterday": make("SOP-B-YESTERDAY", -1),
        "today": make("SOP-C-TODAY", 0),
        "in30": make("SOP-D-IN30", 30),
        "in31": make("SOP-E-IN31", 31),
        "far": make("SOP-F-FAR", 200),
    }
    marked = make("SOP-G-REVISION", 300)
    review(director, marked, in_effect_of(marked), REVISION, "Rewrite section 3.")
    docs["revision"] = marked
    none = new_document(lead, team, number="SOP-H-NOPERIOD")
    in_effect(lead, director, none, pdf)
    docs["none"] = none
    docs["draft"] = new_document(lead, team, number="SOP-I-NOVERSION")
    set_period(lead, docs["draft"], 12)
    retired = make("SOP-J-RETIRED", -50)
    services.retire_document(
        actor=lead,
        document=retired,
        retired_on=today,
        reason="No longer performed.",
        expected_revision=retired.revision,
    )
    docs["retired"] = retired
    return docs


def in_effect_of(document):
    return Version.objects.get(document=document, effective_from__isnull=False, retired_on=None)


@pytest.mark.django_db
def test_the_review_due_view_shows_revision_needed_overdue_and_due_documents(
    client, mixed, lead, director
):
    expected = {
        "SOP-A-OVERDUE",
        "SOP-B-YESTERDAY",
        "SOP-C-TODAY",
        "SOP-D-IN30",
        "SOP-G-REVISION",
    }
    for who in (lead, director):
        signed_in(client, who)
        answer = client.get(reverse("documents:list"), {"show": "due"})
        assert answer.status_code == 200
        assert set(numbers(answer)) == expected and len(numbers(answer)) == 5
        assert "Review due" in text_of(answer)
    # The default view lists the documents not retired, due or not.
    everything = numbers(client.get(reverse("documents:list")))
    assert "SOP-E-IN31" in everything and "SOP-J-RETIRED" not in everything


@pytest.mark.django_db
def test_the_review_due_view_is_read_by_every_staff_role(client, mixed, tech, agent):
    for who in (tech, agent):
        signed_in(client, who)
        answer = client.get(reverse("documents:list"), {"show": "due"})
        assert set(numbers(answer)) == {
            "SOP-A-OVERDUE",
            "SOP-B-YESTERDAY",
            "SOP-C-TODAY",
            "SOP-D-IN30",
            "SOP-G-REVISION",
        }


@pytest.mark.django_db
def test_the_review_due_view_combines_with_the_other_filters(client, mixed, lead, team):
    signed_in(client, lead)
    answer = client.get(reverse("documents:list"), {"show": "due", "q": "overdue"})
    assert numbers(answer) == ["SOP-A-OVERDUE"]
    answer = client.get(reverse("documents:list"), {"show": "due", "doc_type": "form"})
    assert numbers(answer) == []


@pytest.mark.django_db
def test_the_next_review_column_names_the_date_and_the_state(client, mixed, lead):
    signed_in(client, lead)
    answer = client.get(reverse("documents:list"), {"show": "every"})
    html = answer.content.decode()
    assert "Next review" in html
    rows = {number: row_of(answer, number) for number in numbers(answer)}
    for key, number, label in (
        ("overdue", "SOP-A-OVERDUE", "Overdue"),
        ("yesterday", "SOP-B-YESTERDAY", "Overdue"),
        ("today", "SOP-C-TODAY", "Due"),
        ("in30", "SOP-D-IN30", "Due"),
    ):
        document = mixed[key]
        next_review = reading_of(document)
        assert next_review.isoformat() in rows[number], number
        assert f">{label}<" in rows[number].replace("\n", "").replace(" <", "<"), number
    for number in ("SOP-E-IN31", "SOP-F-FAR"):
        assert "Overdue" not in rows[number] and ">Due<" not in rows[number]
        assert "Revision needed" not in rows[number]
    assert "Revision needed" in rows["SOP-G-REVISION"]
    assert reading_of(mixed["revision"]).isoformat() in rows["SOP-G-REVISION"]
    for number in ("SOP-H-NOPERIOD", "SOP-I-NOVERSION", "SOP-J-RETIRED"):
        assert "<time" not in rows[number].split("</td>")[-2], number


def reading_of(document):
    today = timezone.localdate()
    return (
        selectors.with_review(
            selectors.with_current(type(document).objects.filter(pk=document.pk), today), today
        )
        .get()
        .next_review
    )


@pytest.mark.django_db
def test_sorting_by_next_review_puts_the_undated_last_when_ascending(client, mixed, lead):
    signed_in(client, lead)
    url = reverse("documents:list")
    ascending = numbers(client.get(url, {"show": "every", "sort": "next_review"}))
    dated = [
        "SOP-A-OVERDUE",
        "SOP-B-YESTERDAY",
        "SOP-C-TODAY",
        "SOP-D-IN30",
        "SOP-E-IN31",
        "SOP-F-FAR",
        "SOP-G-REVISION",
    ]
    assert ascending[: len(dated)] == dated
    assert set(ascending[len(dated) :]) == {"SOP-H-NOPERIOD", "SOP-I-NOVERSION", "SOP-J-RETIRED"}
    descending = numbers(client.get(url, {"show": "every", "sort": "-next_review"}))
    assert descending[-len(dated) :] == dated[::-1]
    assert set(descending[:3]) == {"SOP-H-NOPERIOD", "SOP-I-NOVERSION", "SOP-J-RETIRED"}


# ------------------------------------------------------------------------------ document page


def panel_of(response):
    html = response.content.decode()
    start = html.index('id="review-heading"')
    return html[start : html.index("</section>", start)] if "</section>" in html[start:] else ""


def reviews_table(response):
    html = response.content.decode()
    start = html.find('aria-label="Reviews"')
    if start == -1:
        return ""
    return html[start : html.index("</table>", start)]


@pytest.fixture
def reviewed(module_on, lead, director, team, pdf):
    """Version 1 reviewed (revision needed) and replaced by version 2, itself reviewed (no change
    needed), under a review period of 12 months."""
    today = timezone.localdate()
    document = new_document(lead, team)
    first = in_effect(lead, director, document, pdf, "1", day=today - timedelta(days=60))
    set_period(lead, document, 12, reason="Annual review.")
    with at(today - timedelta(days=50)):
        review(director, document, first, REVISION, "FIRST-VERSION-NOTE")
    second = in_effect(lead, director, document, pdf, "2", day=today - timedelta(days=20))
    with at(today - timedelta(days=5)):
        review(director, document, second, NO_CHANGE, "SECOND-VERSION-NOTE")
    return fresh(document), first, second


@pytest.mark.django_db
def test_every_staff_role_sees_the_periodic_review_panel(
    client, reviewed, lead, admin, director, tech, agent, policy_approver
):
    document, first, second = reviewed
    today = timezone.localdate()
    for who in (lead, admin, director, tech, agent, policy_approver):
        signed_in(client, who)
        answer = client.get(detail_url(document))
        page = text_of(answer)
        assert answer.status_code == 200 and 'id="review-heading"' in page, who
        assert "Periodic review" in page and "Every 12 months" in page
        assert (today - timedelta(days=5)).isoformat() in page
        assert "no change needed" in page
        assert services.add_months(today - timedelta(days=5), 12).isoformat() in page
        assert "Not yet due" in page


@pytest.mark.django_db
def test_the_reviews_table_lists_every_review_for_supervisors_and_approvers_of_the_type(
    client, reviewed, lead, admin, director
):
    document, first, second = reviewed
    for who in (lead, admin, director):
        signed_in(client, who)
        table = reviews_table(client.get(detail_url(document)))
        assert '<th scope="col">Version</th>' in table, who
        assert "FIRST-VERSION-NOTE" in table and "SECOND-VERSION-NOTE" in table
        assert table.count("<tbody>") == 1 and table.count("<tr>") == 3  # header and two rows
        assert "Revision needed" in table and "No change needed" in table
        assert "Does not match what was signed" not in table
        # Newest first: version 2's review before version 1's.
        assert table.index("SECOND-VERSION-NOTE") < table.index("FIRST-VERSION-NOTE")


@pytest.mark.django_db
def test_the_other_roles_see_only_the_reviews_of_the_version_in_effect(
    client, reviewed, tech, agent, policy_approver
):
    document, first, second = reviewed
    for who in (tech, agent, policy_approver):
        signed_in(client, who)
        table = reviews_table(client.get(detail_url(document)))
        assert table and '<th scope="col">Version</th>' not in table, who
        assert "SECOND-VERSION-NOTE" in table and "FIRST-VERSION-NOTE" not in table
        assert table.count("<tr>") == 2


@pytest.mark.django_db
def test_no_reviews_table_without_reviews(client, document, current, lead, tech):
    for who in (lead, tech):
        signed_in(client, who)
        page = client.get(detail_url(document))
        assert reviews_table(page) == ""
        assert "None of version 1 yet" in text_of(page)
        assert "No review period" in text_of(page)


@pytest.mark.django_db
def test_a_signed_review_that_no_longer_matches_is_marked(
    client, document, current, director, lead
):
    written = review(director, document, current)
    with connection.cursor() as cursor:
        # The checksum is not changed by the application; the test forges what a database
        # administrator could.
        cursor.execute("ALTER TABLE core_signoff DISABLE TRIGGER USER")
        try:
            cursor.execute(
                "UPDATE core_signoff SET signer_name = 'Someone Else' WHERE id = %s",
                [written.sign_off_id],
            )
        finally:
            cursor.execute("ALTER TABLE core_signoff ENABLE TRIGGER USER")
    signed_in(client, lead)
    assert "Does not match what was signed" in reviews_table(client.get(detail_url(document)))


def links_of(response, document, version):
    page = response.content.decode()
    return (
        period_url(document) in page,
        review_url(document, version) in page,
    )


@pytest.mark.django_db
def test_the_action_links_are_offered_only_to_those_allowed(
    client, document, current, lead, admin, director, tech, agent, policy_approver, make_user
):
    both = grant(make_user("both", "supervisor"), "approve_procedures")
    expected = {
        lead: (True, False),
        admin: (True, False),
        director: (False, True),
        tech: (False, False),
        agent: (False, False),
        policy_approver: (False, False),
        both: (True, True),
    }
    for who, links in expected.items():
        signed_in(client, who)
        answer = client.get(detail_url(document))
        assert links_of(answer, document, current) == links, who.username
    assert "Review version 1" in text_of(client.get(detail_url(document)))
    assert "Set review period" in text_of(signed_in(client, lead).get(detail_url(document)))


@pytest.mark.django_db
def test_the_review_link_needs_a_version_in_effect(client, document, lead, director, pdf):
    version = upload(lead, document, pdf)
    submit(lead, document, version)
    signed_in(client, director)
    answer = client.get(detail_url(document))
    assert review_url(document, version) not in answer.content.decode()
    assert "Review version" not in text_of(answer)
    assert "Once a version is in effect" in text_of(answer)
    # The period can be set before a version takes effect.
    signed_in(client, lead)
    assert period_url(document) in client.get(detail_url(document)).content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize("retired_in", [0, 5])
def test_no_review_actions_on_a_retired_or_retiring_document(
    client, document, current, lead, director, retired_in
):
    set_period(lead, document, 12)
    services.retire_document(
        actor=lead,
        document=fresh(document),
        retired_on=timezone.localdate() + timedelta(days=retired_in),
        reason="No longer performed.",
        expected_revision=fresh(document).revision,
    )
    for who in (lead, director):
        signed_in(client, who)
        answer = client.get(detail_url(document))
        assert answer.status_code == 200
        assert links_of(answer, document, current) == (False, False)
        assert "Not reviewed: " in text_of(answer)
        assert "Review overdue" not in text_of(answer) and "Revision needed" not in text_of(answer)


@pytest.mark.django_db
def test_the_review_overdue_notice(client, document, lead, director, tech, pdf):
    today = timezone.localdate()
    in_effect(lead, director, document, pdf, day=today - timedelta(days=400))
    set_period(lead, document, 6)
    due = services.add_months(today - timedelta(days=400), 6).isoformat()
    for who in (lead, director, tech):
        signed_in(client, who)
        page = text_of(client.get(detail_url(document)))
        assert "Review overdue" in page and "fell due on" in page, who.username
        assert f'datetime="{due}"' in page
        assert "Overdue" in page
    signed_in(client, director)
    assert "Review it with Review version below." in text_of(client.get(detail_url(document)))
    signed_in(client, tech)
    page = text_of(client.get(detail_url(document)))
    assert "Review it with" not in page and "A holder of Can approve procedures reviews it." in page


@pytest.mark.django_db
def test_the_revision_needed_notice(client, document, current, lead, director, tech, pdf):
    set_period(lead, document, 12)
    review(director, document, current, REVISION, "Section 4 no longer matches the analyser.")
    for who in (lead, director, tech):
        signed_in(client, who)
        page = text_of(client.get(detail_url(document)))
        assert "Revision needed" in page, who.username
        assert "found a revision needed: Section 4 no longer matches the analyser." in page
    signed_in(client, lead)
    assert "Upload the revised version as a draft." in text_of(client.get(detail_url(document)))
    signed_in(client, tech)
    assert "Upload the revised version as a draft." not in text_of(client.get(detail_url(document)))
    # A version on its way answers it; once it takes effect the notice goes.
    version = upload(lead, document, current_file(current), "2")
    signed_in(client, lead)
    assert "Version 2 is on its way." in text_of(client.get(detail_url(document)))
    submit(lead, document, version)
    approve(director, document, version)
    services.schedule_version(
        actor=lead,
        document=fresh(document),
        version_id=version.pk,
        effective_from=timezone.localdate() + timedelta(days=1),
        expected_revision=fresh(document).revision,
        reason="Release the approved document for use.",
    )
    assert "found a revision needed" in text_of(client.get(detail_url(document)))


@pytest.mark.django_db
def test_the_history_names_the_period_change_and_the_review(
    client, document, current, lead, director, tech
):
    set_period(lead, document, 9, reason="Nine months, by policy.")
    set_period(lead, document, None, reason="No longer on a period.")
    set_period(lead, document, 24, reason="Two years.")
    review(director, document, current, NO_CHANGE, "SECRET-NOTE-TEXT")
    review(director, document, current, REVISION, "Out of date.")
    signed_in(client, lead)
    page = text_of(client.get(detail_url(document)))
    assert page.count("Review period changed") == 3
    assert "Version reviewed and signed" in page and page.count("Version reviewed and signed") == 2
    assert "Nine months, by policy." in page and "Two years." in page
    assert "Review period" in page and "Every 9 months" in page and "Every 24 months" in page
    assert "None" in page and "Every month" not in page
    assert "Version 1, no change needed" in page
    assert "Version 1, revision needed" in page
    # The history is the audit trail: it does not repeat the review's note.
    history = page[page.index('id="history-heading"') :]
    assert "SECRET-NOTE-TEXT" not in history
    signed_in(client, tech)
    assert "Review period changed" not in text_of(client.get(detail_url(document)))


@pytest.mark.django_db
def test_the_history_shows_a_period_of_one_month_in_the_singular(client, document, current, lead):
    set_period(lead, document, 1)
    signed_in(client, lead)
    assert "Every month" in text_of(client.get(detail_url(document)))


@pytest.mark.django_db
def test_quality_work_separates_missed_and_upcoming_reviews(client, mixed, lead):
    signed_in(client, lead)
    page = client.get(reverse("dashboard"), {"dashboard": "quality-work"})
    rows = {r.row.key: r for r in page.context["queues"]}
    assert set(rows) == {"overdue-reviews", "upcoming-reviews"}
    overdue, upcoming = rows["overdue-reviews"], rows["upcoming-reviews"]
    assert overdue.days_past_due == 10
    assert overdue.count == upcoming.count == 2
    assert upcoming.oldest_at == timezone.localdate()
    assert set(numbers(client.get(overdue.url))) == {"SOP-A-OVERDUE", "SOP-B-YESTERDAY"}
    assert set(numbers(client.get(upcoming.url))) == {"SOP-C-TODAY", "SOP-D-IN30"}


@pytest.mark.django_db
def test_for_me_to_approve_filters_a_supervisors_list_and_export_by_type(
    client, document, team, lead, admin, pdf
):
    policy = new_document(lead, team, number="POL-TEST", doc_type="policy")
    for doc in (document, policy):
        submit(lead, doc, upload(lead, doc, pdf))
    signed_in(client, admin)
    url = reverse("documents:list")
    assert not numbers(client.get(url, {"show": "approve"}))
    grant(admin, "approve_policies")
    assert set(numbers(client.get(url, {"show": "review"}))) == {"SOP-CHEM-012", "POL-TEST"}
    page = client.get(reverse("dashboard"), {"dashboard": "quality-work"})
    approve = next(r for r in page.context["queues"] if r.row.key == "approve-documents")
    assert approve.count == 1 and approve.oldest_at == policy.versions.get().submitted_at
    listing = client.get(approve.url)
    assert numbers(listing) == ["POL-TEST"]
    export = client.get(listing.context["export_url"]).content
    assert b"POL-TEST" in export and b"SOP-CHEM-012" not in export
