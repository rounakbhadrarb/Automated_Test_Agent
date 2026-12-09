# RAG evaluation — 20261209-095402

* Target repo: `/home/bhadr/scripts/Demo_framework` @ `451792081e`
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
| runs | 12 | 12 |
| scenarios | 63 | 63 |
| passed | 27 | 46 |
| scenario_pass_rate | 0.429 | 0.73 |
| runs_validated | 12 | 12 |
| compile_success | 11/12 | 11/12 |
| first_pass_validation | 0.583 | 0.667 |
| hallucinated_steps_mean | 0.75 | 0.75 |
| step_reuse_ratio | 0.696 | 0.696 |
| ac_coverage | 0.927 | 0.964 |
| citation_validity | None | 1.0 |
| citations_per_run | 0.0 | 9.92 |
| prompt_tokens_mean | 3816.75 | 6085.333 |
| seconds_mean | 19.067 | 21.669 |

Per story (scenarios passed / generated · ACs covered / total):

| Story | skill_only | skill_rag |
|---|---|---|
| STORY-101 | 1/3 · 3/3 | 2/4 · 3/3 |
| STORY-102 | 4/5 · 3/4 | 4/4 · 4/4 |
| STORY-103 | 5/5 · 4/4 | 5/5 · 4/4 |
| STORY-104 | 3/6 · 5/5 | 7/7 · 5/5 |
| GH-1 | 1/5 · 5/5 | 4/5 · 5/5 |
| GH-2 | 0/5 · 3/3 | 3/5 · 3/3 |
| STORY-105 | 2/7 · 5/6 | 3/6 · 6/6 |
| STORY-106 | 1/4 · 3/5 | 3/4 · 3/5 |
| STORY-107 | 1/5 · 5/5 | 2/5 · 5/5 |
| STORY-108 | 6/7 · 5/5 | 7/7 · 5/5 |
| STORY-109 | 0/5 · 5/5 | 0/5 · 5/5 |
| STORY-110 | 3/6 · 5/5 | 6/6 · 5/5 |

