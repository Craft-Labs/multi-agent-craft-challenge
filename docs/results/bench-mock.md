_LLM backend: `mock` (input tokens are real prompt sizes; output tokens and latency are simulated)_

| Scenario | Architecture | OK | LLM calls | Input tok | Output tok | Total tok | Cost (USD) | Max prompt | Coord. tax | Retries | Escal. | Wall (s) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| happy | hierarchy | yes | 11 | 6,481 | 3,475 | 9,956 | 0.0716 | 1,445 | 26% | 2 | 0 | 4.12 |
| happy | flat-shared | yes | 13 | 34,470 | 3,474 | 37,944 | 0.1555 | 4,043 | 46% | 2 | 0 | 4.22 |
| happy | flat-lean | yes | 9 | 5,665 | 3,460 | 9,125 | 0.0689 | 1,445 | 20% | 2 | 0 | 3.93 |
| vague | hierarchy | yes | 8 | 3,543 | 2,618 | 6,161 | 0.0499 | 633 | 49% | 0 | 1 | 2.82 |
| vague | flat-shared | yes | 7 | 11,290 | 2,613 | 13,903 | 0.0731 | 2,832 | 55% | 0 | 1 | 2.84 |
| vague | flat-lean | yes | 5 | 2,426 | 2,606 | 5,032 | 0.0464 | 633 | 38% | 0 | 1 | 2.67 |
| stuck | hierarchy | yes | 18 | 12,042 | 6,898 | 18,940 | 0.1396 | 1,485 | 27% | 2 | 1 | 8.02 |
| stuck | flat-shared | yes | 23 | 93,664 | 6,915 | 100,579 | 0.3847 | 7,127 | 51% | 2 | 1 | 8.84 |
| stuck | flat-lean | yes | 15 | 10,802 | 6,887 | 17,689 | 0.1357 | 1,485 | 22% | 2 | 1 | 7.98 |

**Totals across scenarios**

| Architecture | Success | LLM calls | Total tok | Cost (USD) | vs hierarchy (tokens) |
|---|---|---|---|---|---|
| hierarchy | 3/3 | 37 | 35,057 | 0.2611 | 1.00x |
| flat-shared | 3/3 | 43 | 152,426 | 0.6133 | 4.35x |
| flat-lean | 3/3 | 29 | 31,846 | 0.2510 | 0.91x |