# Baseline A: current workflow inventory

This report inventories the three frozen P0.1 XML sets using the current preparation rules and shared P0.3 plan. It does not claim measured model usage or dollar savings.

| Fixture | ESP | Excluded | Already translated | BDD | TM | Duplicates | Model | Status review | Unsupported | Input tokens (range) | Requests (range) | Price |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| items-repeats | 24224 | 5091 | 1599 | 9 | 0 | 287 | 17072 | 166 | 0 | 6,692,228–29,184,902 | 560–1743 | цена неизвестна |
| quest-dialogue | 1972 | 523 | 652 | 0 | 0 | 38 | 730 | 29 | 0 | 141,861–590,044 | 26–78 | цена неизвестна |
| books-formatting | 1827 | 404 | 187 | 0 | 0 | 2 | 1219 | 15 | 0 | 84,078–306,502 | 42–129 | цена неизвестна |

## Deterministic work avoided before model calls

| Source | Records | Words | Characters | Source tokens (approx.) |
|---|---:|---:|---:|---:|
| 1C BDD | 9 | 15,367 | 89,217 | 19,829–29,742 |
| Translation memory | 0 | 0 | 0 | 0–0 |
| Exact/speaker duplicate | 327 | 6,463 | 34,647 | 7,833–11,652 |

Across these fixtures, BDD/TM/deduplication avoid model work for **336 records** and approximately **27,662–41,394 source tokens**.

## Measurement limits

- No local or cloud model was selected, so actual requests, paid tokens, time, and cost are unknown.
- Request and token ranges are P0.4 planning estimates. They are not observed provider usage.
- The TM fixture is empty because no project-level TM database was available in the workspace snapshot.
- A cost-saving percentage is intentionally omitted until baseline A and a comparable automated run have observed costs.

Machine-readable details are in [`baseline-a.json`](baseline-a.json).
