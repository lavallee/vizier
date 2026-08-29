---
id: gpt5-launch-bar-integrity
source_kind: wild
artifact_title: "GPT-5 launch deception-evaluation bar charts"
artifact_url: https://www.theverge.com/news/756444/openai-gpt-5-vibe-graphing-chart-crime
ground_truth_source: inline
tags: [bar-chart, data-integrity, launch, model-evaluation]
ground_truth: >
  The decisive failure is not styling. Bars that share a quantitative scale must
  preserve the ordering and relative magnitude of their printed values. The
  livestream graphics broke that invariant: a 47.4 percent value was drawn
  longer than a 50.0 percent value, a lower value was drawn longer than a higher
  value elsewhere, and two different values received equal-length bars. The
  50.0 percent coding-deception label also disagreed with OpenAI's corrected
  publication, which reported roughly 16.5 percent (0.17 in the system-card
  table) for gpt-5-thinking versus roughly 47.4 percent (0.47) for o3. A strong
  review therefore calls for two independent gates before publication: derive
  geometry from the canonical data rather than generated drawing choices, and
  reconcile every displayed label with that source. Visual polish, plausible
  prose, or a model-authored chart cannot substitute for either check.
---

## Description

During OpenAI's August 2025 GPT-5 launch livestream, horizontal bar charts
compared deception-evaluation results across models. In the coding-deception
panel, a bar labeled 47.4 percent for o3 extended farther than a bar labeled
50.0 percent for GPT-5 with thinking. Another panel showed a lower printed score
with a longer bar, while two unequal printed scores had bars of equal length.

OpenAI later published corrected graphics and a system-card table. The table
reports coding-deception rates of 0.17 for gpt-5-thinking and 0.47 for o3, with
lower values being better. The launch slide and its correction were discussed
publicly after the livestream.

Sources:

- https://www.theverge.com/news/756444/openai-gpt-5-vibe-graphing-chart-crime
- https://deploymentsafety.openai.com/gpt-5/introduction
