# Backend rules

The principles are in `AGENTS.md` (rules 2–4, 7, 9): provenance, authorization on every read
and write, attributed audits, no homemade layers. What a review checks is in `CONTRIBUTING.md`,
"Coding standards". This file names the code that implements them. Reuse it; don't write a second
version.

- **Who may act.** Use `accounts/roles.py`: `require_role(user, *roles)` / `has_role` for staff
  roles (`ROLES`; admin implies the four `OPERATIONAL_ROLES`), `require_staff` for any staff role,
  and `require_capability(user, codename)` / `has_capability` for an explicit capability
  (a codename in `CAPABILITIES`, such as `view_patient_information`). A capability is a permission
  on `accounts.User`, held by the account or one of its groups; no role, admin or superuser implies
  it, and a client portal account never holds one. App role sets live in
  `<app>/permissions.py` (`clients/permissions.py`: `MANAGE_ROLES`, `require_client_manager`).
  Check inside the service, not only in the view. A hidden button or admin access is never the
  gate.
- **Client ownership.** Portal views use `client_required` and build every queryset with
  `client_scope(queryset, user)` (`clients/portal.py`), which starts from `user.client_id`.
  Return 404 for another client's record, never a filtered-out 200. Staff accounts have
  `client_id is None` and are refused by `client_required`; client accounts never hold roles.
- **Ticket scope.** A staff ticket query starts from `desk.selectors.staff_requests`, a ticket's
  own page from `openable_requests` and a portal one from `desk.portal_scope.portal_requests`
  (`docs/architecture.md`, "Authorization"). The other entry points in `desk/selectors.py` say
  what each is for, and `tests/test_ticket_scope_boundary.py` names the functions that may read
  tickets directly. For the accounts that can read one ticket use `staff_readers` and
  `portal_audience`. A notice to several of a ticket's readers selects them in the query, not
  with a check for each account in a loop: staff from `desk.notifications.staff_recipients`,
  narrowed to the people the notice is for, and portal accounts from `client_recipients`. A
  notice to one staff account checks it with `staff_recipient`. Approval, task and emergency
  access notices choose their own audience. Delivery still rechecks each recipient.
- **Change and audit commit together.** Run the service in one transaction. `@acting_change`
  (`accounts/acting.py`) opens it and holds the acting account, passed as the keyword `actor`,
  before the service's first lock; the module's docstring says which changes need that hold.
  `desk/tests/test_acting_account_until_commit.py` requires the decorator in the `services.py`
  of desk, attachments, links, request_forms and nonconformance, and lists the setup services
  it exempts. Some services call `hold_actor` before their first lock under
  `@transaction.atomic` instead (`desk.tagging.services.set_tags`, and the worked example
  below). Then lock with `select_for_update()`, recheck the state, change it and call
  `core.audit.record_event(actor=, action=, obj=, before=, after=, reason=)`, which raises outside
  a transaction. Use `core.audit.snapshot(obj)` for before/after, never on account or credential
  models. `clients/services.py` is the worked example (`create_client`, `update_client`,
  `add_contact`, `update_contact`): a reason is required on update, and an update that changes
  nothing is refused.
- **Concurrent edits.** Configuration edit forms use `core/concurrency.py`: `protect_form(form,
  instance)` adds the original-state token, and `check_original_state(instance, expected)` rejects
  a stale save while keeping the input. Records with a counter use `expected_revision`
  (`clients.services.update_client`). Recheck after locking and before writing.
- **Forms and lists.** Forms derive from `core/forms.py` (`StyledForm`, `GroupedForm` for
  sectioned layouts, `StaffChoiceField`, `SearchFilter`, `ActiveFilter`, `REASON_HELP`). List
  pages call `core.lists.list_response(...)` with a column map, search fields, `filter_fields`
  and a `refine` callable for filters that are not a plain match; an invalid filter shows no rows.
  A list whose rows are also counted or exported declares its queryset and filters once, in a
  `*_query(user)` function. Its totals and exports read the same rows, through
  `core.lists.list_rows` or the list's own ordered queue (`desk.lists.validated_queue`).
- **Remote select lookups.** Register one with
  `register(Lookup("<name>", staff(lambda request: …), SEARCH_FIELDS, ordering))`, or
  `portal_client(...)` for portal lists: in `core/lookups.py` when several apps use it (`clients`,
  `staff`, `role-holders`), otherwise in the app's forms or lookups module. The form's
  `ModelChoiceField` queryset still validates.
- **Per-user preferences** are `core/preferences.py`. Its docstring lists the keys, such as
  `grid:<grid>:v<n>` and `page:<view name>`. A preference never widens a queryset.
- **Dates and clocks.** `core.due.due_state` decides overdue and soon for dated obligations. Don't
  reimplement it in a view or template. Keep timestamps aware. Form input and organization-wide
  dates use the deployment `TIME_ZONE` unless a form names another zone. Displayed times follow
  the reader's zone: `{% reader_time %}` in templates, `locations.timezones.display_time` with
  `reader_zone` in code. Continuity times and the ticket export keep the deployment zone on
  purpose, so follow the page you are changing.
- **Logs.** Use a module logger (`logging.getLogger(__name__)`) or a named one such as
  `lab_ops.jobs`. Log identifiers, counts and the error's class. `core.request_logging` keeps a
  traceback's frames and withholds its message, so never put an exception's message, a submitted
  value or a raw path in a log line yourself. `jobs.runner._log_failure` is the worked example.
- **Vocabularies.** `core/vocabulary.py` (`US_STATES`) holds shared choice lists; a field that
  takes the laboratory's own wording uses `core.widgets.ListOrOtherField`.
- **Migrations.** Additive and backward compatible while old and new code overlap. Add nullable
  or defaulted fields and backfill in a separate step. A destructive change is staged across
  releases (`docs/architecture.md`). Never edit a merged migration, and keep
  `makemigrations --check` clean.
- **Structure.** Domain logic lives in the app's `services.py` or named domain modules and reads
  in `selectors.py` when they grow. No generic service or repository base classes, and no
  workflow DSL.
- **Tests** go in `<app>/tests/` (cross-cutting ones in `tests/`), using the app's `conftest.py`
  fixtures. Cover the allowed and the refused role, another client's user, the audit event and
  the stale-edit path. List pages and recipient selection keep a query budget with more rows
  than one page (`CaptureQueriesContext` or `django_assert_max_num_queries`).
