# RAG evaluation — 20261218-final

* Target repo: `/home/bhadr/scripts/Demo_framework` @ `8784b91d44`
* LLM: copilot / gpt-4o · embeddings: copilot/text-embedding-3-small
* Index: 73 chunks from 23 documents
* Stories: STORY-101, STORY-102, STORY-103, STORY-104, GH-1, GH-2, STORY-105, STORY-106, STORY-107, STORY-108, STORY-109, STORY-110

## Retrieval (hand-labelled gold sections)

| Mode | P@3 | P@6 | R@3 | R@6 | MRR |
|---|---|---|---|---|---|
| bm25 | 0.556 | 0.361 | 0.558 | 0.710 | 1.000 |
| dense | 0.695 | 0.444 | 0.689 | 0.847 | 1.000 |
| hybrid | 0.611 | 0.430 | 0.603 | 0.852 | 1.000 |
| hybrid_no_filter | 0.695 | 0.430 | 0.700 | 0.863 | 1.000 |

Hybrid, per story:

| Story | P@6 | R@6 | MRR | Missed gold sections |
|---|---|---|---|---|
| STORY-101 | 0.50 | 1.00 | 1.00 | — |
| STORY-102 | 0.50 | 1.00 | 1.00 | — |
| STORY-103 | 0.33 | 0.67 | 1.00 | auth-api.md#security-rules-worth-testing |
| STORY-104 | 0.67 | 0.80 | 1.00 | users/user-relations-and-filters.md#filtering |
| GH-1 | 0.33 | 0.67 | 1.00 | users/user-relations-and-filters.md#nested-collections |
| GH-2 | 0.33 | 1.00 | 1.00 | — |
| STORY-105 | 0.50 | 1.00 | 1.00 | — |
| STORY-106 | 0.33 | 0.67 | 1.00 | products/product-detail-and-reviews.md#partial-updates |
| STORY-107 | 0.50 | 1.00 | 1.00 | — |
| STORY-108 | 0.33 | 0.67 | 1.00 | users/user-relations-and-filters.md#filtering |
| STORY-109 | 0.50 | 0.75 | 1.00 | auth/protected-resources.md#login-failures |
| STORY-110 | 0.33 | 1.00 | 1.00 | — |

## Generation: skill-only vs skill + RAG

| Metric | skill_only | skill_rag |
|---|---|---|
| runs | 36 | 36 |
| scenarios | 196 | 193 |
| passed | 86 | 136 |
| scenario_pass_rate | 0.439 | 0.705 |
| runs_validated | 36 | 36 |
| compile_success | 35/36 | 33/36 |
| first_pass_validation | 0.639 | 0.667 |
| hallucinated_steps_mean | 0.833 | 0.833 |
| step_reuse_ratio | 0.692 | 0.674 |
| ac_coverage | 0.921 | 0.964 |
| citation_validity | None | 1.0 |
| citations_per_run | 0.0 | 10.61 |
| prompt_tokens_mean | 3765.222 | 6129.583 |
| seconds_mean | 25.628 | 25.859 |

Per story (scenarios passed / generated · ACs covered / total):

| Story | skill_only | skill_rag |
|---|---|---|
| STORY-101 | 0/11 · 9/9 | 7/10 · 9/9 |
| STORY-102 | 12/15 · 9/12 | 14/14 · 12/12 |
| STORY-103 | 15/15 · 12/12 | 15/15 · 12/12 |
| STORY-104 | 9/19 · 15/15 | 18/18 · 15/15 |
| GH-1 | 2/15 · 15/15 | 0/15 · 15/15 |
| GH-2 | 0/15 · 9/9 | 9/15 · 9/9 |
| STORY-105 | 6/20 · 15/18 | 7/18 · 16/18 |
| STORY-106 | 3/12 · 9/15 | 9/12 · 11/15 |
| STORY-107 | 3/17 · 14/15 | 12/21 · 15/15 |
| STORY-108 | 17/21 · 15/15 | 21/21 · 15/15 |
| STORY-109 | 12/16 · 15/15 | 6/16 · 15/15 |
| STORY-110 | 7/20 · 15/15 | 18/18 · 15/15 |

