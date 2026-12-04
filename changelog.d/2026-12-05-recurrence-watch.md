---
date: 2026-12-05
type: added
impact: high
title: Watch for a recurrence after a CAPA closes
area: Nonconformances
link: nonconformance:recurrence-list
---
For a period a supervisor sets, new nonconformances matching a closed CAPA's area and source are marked for its owner to decide.

## Technical notes

Migration `nonconformance.0010_recurrence_watch` adds the nullable column `recurrence_watch_days` to `nonconformance_capasettings` (empty, or 1 to 730, `capa_settings_watch_days`) and two tables: `nonconformance_recurrencewatch` (the watch a signed CAPA closing starts, one per closing: the period, the start, the last laboratory day watched and the (area, source) pairs of the nonconformances linked to the CAPA, and its end when the CAPA is reopened) and `nonconformance_possiblerecurrence` (each nonconformance a watch marked, unique per watch and record, `recurrence_marked_once`, with the decision recorded once with a note, `recurrence_decision_complete`). Its triggers `nonconformance_recurrence_watch_history` and `nonconformance_possible_recurrence_history` refuse deleting either, changing what a watch watches or what was marked, a watch for another CAPA than its closing's, and changing a watch's end or a decision once recorded. It rewrites no existing row, and the new setting is empty, so nothing changes until a supervisor sets a period under CAPA lists. Reversing it is refused while a watch exists or a period is set, checked with the three tables locked.

Closing and reopening a CAPA and saving the CAPA lists now take a transaction-level advisory lock exclusively, and raising a nonconformance takes it shared. A CAPA closing signed from this release holds a `recurrence_watch` part (the period, 0 when none is set) and each linked nonconformance's area and source, from which the pairs it watches for follow; closings signed before stay valid without them. A mark records email notices under the new notice topic `nonconformance.recurrence` (event `possible_recurrence`) to the CAPA's owner, naming only the CAPA's and the nonconformance's numbers with a sign-in link. Changes are recorded as `capa.recurrence_watch_started`, `capa.recurrence_watch_ended`, `capa.possible_recurrence` and `nonconformance.possible_recurrence`, and `capa.recurrence_decided` and `nonconformance.recurrence_decided` with the note as the reason. New routes under `quality/recurrences/`. No new scheduled job, setting or environment variable. At the demonstration's next daily reset the seed sets a period of 180 days and adds a CAPA closed about 170 days ago whose watch marked a newer record, waiting for its owner's decision.
