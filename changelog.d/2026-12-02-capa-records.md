---
date: 2026-12-02
type: added
impact: high
title: Open CAPAs and approve their plans with a signature
area: Nonconformances
link: nonconformance:capa-list
highlight: true
---
Plan corrective and preventive actions that start once a supervisor signs the plan; a nonconformance now records whether it needs a CAPA before closing.

## Technical notes

Migration `nonconformance.0004_capa` adds six tables: `nonconformance_capa` (the CAPA, numbered `CAPA-` and six digits from its id), `nonconformance_capaaction` (its plan's actions, kept when removed), `nonconformance_capalink` (its links to nonconformances, removed once with who, when and why), `nonconformance_planapproval` (each approved plan revision, naming its sign-off in `core_signoff` by id), `nonconformance_nonconformancecapadecision` (each nonconformance's CAPA decision, one row per record, so `nonconformance_nonconformance` is unchanged) and `nonconformance_capasettings` (the laboratory's risk levels and root-cause methods, one row created at the first save; none ships). Check constraints keep each state's columns complete, with non-blank closing, effectiveness and done notes, removal reasons and no-CAPA reasons, and refuse a CAPA closed by its owner. Its triggers `nonconformance_capa_link_history` and `nonconformance_plan_approval_history` refuse deleting a link and any update other than its one removal, and any update or deletion of an approved revision. It rewrites no existing row. Reversing it is refused while a CAPA, a CAPA decision or the lists row exists.

Closing a nonconformance now also needs its CAPA decision, fitting its links now (a CAPA linked and CAPA needed, or no CAPA linked and no CAPA needed with a reason); reopening one brings its decision in line with its links. Nonconformances already open when this release is installed have none, so each records one before it can close; closed ones are unaffected.

Approving a plan writes a sign-off with `record_type` `nonconformance.capa` and the meaning Approved. Changes are recorded as `capa.*` and `capa_action.*` change events on the CAPA and its actions, and as `nonconformance.capa_linked`, `capa_unlinked`, `capa_decision_recorded` and `capa_decision_cleared` on the nonconformance. CAPA and action events keep the fields before and after; link and decision events keep ids and codes, with the reason of a removal or of a no-CAPA decision. New routes under `quality/capas/`, and `capa/new/` and `capa/decision/` under `quality/nonconformances/<id>/`. No new setting or environment variable. At its next reset the demonstration seed adds example CAPA lists and two CAPAs (seeding a database that has CAPA lists of its own keeps them, and the examples then record no risk level or method missing from them): CAPA-000001, started from NC-000002 with a plan approved and signed by `demo_supervisor`, and CAPA-000002 for a trend, linked to NC-000001, whose plan is not yet sent; NC-000003 records why it needed no CAPA.
