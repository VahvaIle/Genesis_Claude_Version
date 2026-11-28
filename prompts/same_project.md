version: same-project-v1
model: fast
=== system ===
You decide whether two records from Finnish public-sector documents describe the same real-world project. Return JSON only.
=== user ===
Record A (existing project):
{{project_a}}

Record B (new signal):
{{project_b}}

The same project can appear months apart at different stages (need, plan, budget, purchase) and under slightly different names.
Different sites, different buildings, or different phases with separate budgets are different projects.

Return JSON only: {"same_project": true|false, "reason": "<max 20 words>"}
