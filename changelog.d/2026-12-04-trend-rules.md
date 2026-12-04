---
date: 2026-12-04
type: added
impact: high
title: Watch for trends in nonconformances and decide on a CAPA
area: Nonconformances
link: nonconformance:trend-list
highlight: true
---
Supervisors write trend rules that count nonconformances by area or source over a period; each trend reached waits on the new Trends tab for their CAPA decision.

## Technical notes

Migration `nonconformance.0009_trends` adds three tables: `nonconformance_trendrule` (a rule: name, sources, grouping, period of 1 to 365 days, threshold of 2 to 999, author, retirement with a reason; the time the services last changed it; the services refuse a name another rule in use has, compared in Unicode compatibility form with spaces collapsed and case folded), `nonconformance_trend` (each trend reached, numbered `TRD-` and six digits from its id, with the rule as it stood (its revision included), the group, the first day counted, the count and its CAPA decision; one waiting per rule and group, `trend_one_waiting`) and `nonconformance_trendcount` (each nonconformance a trend counted, unique per rule and record, `trend_counted_once_per_rule`). Its triggers `nonconformance_trend_rule_history`, `nonconformance_trend_history` and `nonconformance_trend_count_history` refuse deleting a rule, changing what it counts (sources, grouping) or its author, changing a retired rule, deleting a trend or changing what it counted, changing a decision once recorded, any update or deletion of a counted record, and a counted record that names another rule than its trend's or goes beyond the trend's count; the deferred constraint trigger `nonconformance_trend_complete` requires a trend to commit with exactly its count of counted records. It rewrites no existing row. Reversing it is refused while a trend rule exists, checked with the three tables locked.

The new scheduled job `count_trends` (Count trends) counts every rule not retired at each run, before `send_notices`, and does nothing while the nonconformance module is off; a rule is also counted when it is written or changed. A trend reached records email notices under the new notice topic `nonconformance.trend` (event `trend_reached`), to the active supervisors who receive notices, naming only the trend's number with a sign-in link. Changes are recorded as `trend_rule.created`, `trend_rule.changed` and `trend_rule.retired` events with the reason, `trend.reached` and `trend.decided` on the trend, and `capa.trend_linked` on a CAPA opened for or linked to a trend. New routes under `quality/trends/`. No new setting or environment variable. At the demonstration's next daily reset the seed writes three rules by `demo_supervisor`: TRD-000001 (Complaints about delivering results) is decided with no CAPA, TRD-000002 (Four or more nonconformances in two weeks) waits for its decision, and Repeated problems in one area is not reached.
