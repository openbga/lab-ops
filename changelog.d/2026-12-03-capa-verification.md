---
date: 2026-12-03
type: added
impact: high
title: Verify CAPA actions and give them more time
area: Nonconformances
link: nonconformance:capa-action-list
---
Someone other than an action's person verifies each done CAPA action or returns it with a reason, and a supervisor grants or refuses requests for a later due date.

## Technical notes

Migration `nonconformance.0005_capa_verification` adds `verified_by`, `verified_at`, `verification_note`, `returned_by`, `returned_at`, `return_reason` and `returned_finish_note` to `nonconformance_capaaction` and the action state `verified` (the state `done` now reads "Done, to verify"). It replaces the check constraint `capa_action_done_complete` with `capa_action_finished_complete` (done and verified actions keep who marked them done, when and a non-blank note) and adds `capa_action_verified_complete` (a verified action has its verifier and time, and the verifier is neither the action's person nor whoever marked it done) and `capa_action_return_complete` (a return to Open has who, when, a non-blank reason and a non-blank copy of what was done as it was marked; an action never returned has none of them). It adds the table `nonconformance_capaactionextension` (each request for more time: the action, the due date when asked, the date asked for, the reason, who asked and when, and its state, asked, granted, refused or lapsed, with who decided, when and a note), with one waiting request per action, a date after the due date when asked, a non-blank reason, a reason to refuse and a decider other than the asker, and the trigger `nonconformance_capa_extension_history`, which refuses deleting a request and any update other than its one decision. It rewrites no existing row. Reversing it is refused while any request for more time, verified action or returned action exists.

Upgrade: actions already done when this release is installed show "Done, to verify". An open CAPA moves to Effectiveness check, and closes, only once each of them is verified or removed, by the CAPA's owner or a supervisor who is neither the action's person nor whoever marked it done. A CAPA already in Effectiveness check records its check, and closes, once they are verified; one of them not verified moves it back to Implementing and clears its check (a `capa.status_changed` event). A CAPA already closed keeps its done actions as they were, and they are not listed in the To verify view of CAPA actions.

Changes are recorded as `capa_action.verified`, `capa_action.not_verified`, `capa_action.extension_asked`, `capa_action.extension_granted`, `capa_action.extension_refused` and `capa_action.extension_lapsed` events on the action; extension events keep the request's id, state and two dates, with the reason or note as the event's reason. New routes under `quality/capas/<id>/`: `actions/<id>/verify/`, `actions/<id>/more-time/` and `more-time/<id>/decide/`. No new setting or environment variable. At the demonstration's next daily reset, CAPA-000001's first action is verified by `demo_supervisor`, its second was given two more weeks (asked for by `demo_admin`, granted by `demo_supervisor`), and more time is asked for its third by `demo_client_services`, waiting for `demo_supervisor`.
