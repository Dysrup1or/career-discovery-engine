# G4 checkpoint — investigation of E002 pay-floor disagreement

The numbered cases are an ordered bijection to the ignored local `exports/e003-g4/compensation-traces.json` file. IDs, URLs, excerpts and numeric policy are kept out of Git. Each trace joins the pinned E002 result to the G1 posting and exact provider snapshot SHA-256/page/row and content hash, then to the G2 policy version and G3 check/compensation components. The neutral control was reproduced without modification.

| Case | Primary cause | Independent source reading / remaining limits |
| --- | --- | --- |
| 1 | heading extraction failure | Adjacent US base heading and USD amount; provider says annual. Geo band applicability remains open. |
| 2 | heading extraction failure | Adjacent base-pay heading and explicit USD amount; cadence appears only in provider metadata. |
| 3 | narrative extraction failure | Annual anticipated base stated; currency not explicitly stated in the clause. Exact provider amount is corroboration, not independent. |
| 4 | narrative extraction failure | Annual anticipated base and percentage bonus in the same paragraph. Treat as distinct components. |
| 5 | narrative extraction failure | Annual anticipated base stated; bare dollar sign and exact structured provider range. |
| 6 | heading extraction failure | Adjacent base salary heading and USD amount; offering location and annual basis require care. |
| 7 | narrative extraction failure | Base annual range followed by equity, benefits and offer factors; archive uses bare dollar sign. |
| 8 | heading extraction failure | Explicit US base heading immediately followed by USD band; cadence appears only in provider fields. |
| 9 | interpretation failure | Explicit USD annual base band parsed; generic narrative and a separately labeled OTE cap were allowed to veto it. Geographic applicability remains separate. |
| 10 | heading extraction failure | Another distinct posting carries the same US base heading and USD band; not a duplicate vacancy. |
| 11 | legitimate uncertainty | Expected base band identifies geographic location as a factor; prose does not specify currency/cadence. Annual USD provider hints do not resolve applicability. |
| 12 | heading extraction failure | Explicit annual base heading immediately followed by a USD amount; ordinary location variation is not independent applicability verification. |
| 13 | narrative extraction failure | Per-year base amount, second endpoint without currency prefix, then unrelated equity/benefits. |
| 14 | narrative extraction failure | Per-year base followed by equity/benefits; separate qualification use of the word bonus is not pay. |
| 15 | narrative extraction failure | Per-year base followed by equity/benefits. Archive has no structured pay data; bare dollar sign stays ambiguous. |
| 16 | unsupported legacy classification | Colorado-specific minimum cannot be applied as a universal floor, and a one-sided minimum is not a full range. |
| 17 | narrative extraction failure | Annual base and a separately stated OTE range share a sentence; neither is an explicit currency and no structured corroboration is present. |
| 18 | narrative extraction failure | Base, equity and benefits in one sentence, OTE in another; cadence/currency present only in provider fields. |
| 19 | narrative extraction failure | Same pattern as 18 for a separate vacancy; source clauses keep base and OTE distinct. |

Primary counts: 6 heading-extraction failures, 10 narrative-extraction failures, 1 interpretation failure, 1 legitimate uncertainty, 1 unsupported legacy classification. No neutral policy was missing; the audit reused the historical numeric threshold as a preference, not an eligibility rule. All 19 had archived source evidence and retained their source compensation text through G1. In some, currency, cadence, or applicable geographic band was not explicit. Provider metadata is not independently verified base compensation. No historical pass is restored by this classification.

Next checkpoint: independently validate exported evidence and offline release invariants; repair attributable extraction/interpretation defects without inferring a candidate compensation floor.
