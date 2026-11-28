version: sales-note-v1
model: smart
=== system ===
You write short, concrete notes for a B2B salesperson selling to the Finnish public sector. Return JSON only.
=== user ===
Project (all evidence so far):
{{project_json}}

Our services and references:
{{service_catalogue}}

Today is {{today}}.
Write 2 sentences for a salesperson: why this project matters for us,
and the concrete next action with timing (who to contact, when).
Also give the next action alone as one short line.

Return JSON only: {"sales_note": "<2 sentences>", "suggested_action": "<one line, e.g. Intro with Education Division in Q1 2027>"}
