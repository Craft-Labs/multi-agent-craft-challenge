_LLM backend: `mock` (input tokens are real prompt sizes; output tokens and latency are simulated)_

| Scenario | Architecture | OK | LLM calls | Input tok | Output tok | Total tok | Cost (USD) | Max prompt | Coord. tax | Retries | Escal. | Wall (s) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| happy | hierarchy | yes | 11 | 5,853 | 3,378 | 9,231 | 0.0682 | 1,279 | 27% | 2 | 0 | 3.75 |
| happy | flat-shared | yes | 13 | 32,644 | 3,376 | 36,020 | 0.1486 | 3,778 | 47% | 2 | 0 | 3.92 |
| happy | flat-lean | yes | 9 | 5,037 | 3,362 | 8,399 | 0.0655 | 1,279 | 20% | 2 | 0 | 3.81 |
| vague | hierarchy | yes | 8 | 3,251 | 2,521 | 5,772 | 0.0476 | 536 | 51% | 0 | 1 | 2.86 |
| vague | flat-shared | yes | 7 | 10,498 | 2,515 | 13,013 | 0.0692 | 2,732 | 56% | 0 | 1 | 2.84 |
| vague | flat-lean | yes | 5 | 2,134 | 2,508 | 4,642 | 0.0440 | 536 | 39% | 0 | 1 | 2.6 |
| stuck | hierarchy | yes | 18 | 11,222 | 6,704 | 17,926 | 0.1342 | 1,367 | 28% | 2 | 1 | 7.7 |
| stuck | flat-shared | yes | 23 | 90,142 | 6,720 | 96,862 | 0.3712 | 6,927 | 51% | 2 | 1 | 8.21 |
| stuck | flat-lean | yes | 15 | 9,982 | 6,692 | 16,674 | 0.1303 | 1,367 | 22% | 2 | 1 | 7.45 |

**Totals across scenarios**

| Architecture | Success | LLM calls | Total tok | Cost (USD) | vs hierarchy (tokens) |
|---|---|---|---|---|---|
| hierarchy | 3/3 | 37 | 32,929 | 0.2500 | 1.00x |
| flat-shared | 3/3 | 43 | 145,895 | 0.5890 | 4.43x |
| flat-lean | 3/3 | 29 | 29,715 | 0.2399 | 0.90x |