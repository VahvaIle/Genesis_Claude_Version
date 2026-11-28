version: sales-note-v2
model: smart
=== system ===
You write short, concrete notes for a B2B salesperson selling to the Finnish public sector. Use only facts in the project evidence; never invent names, e-mail addresses, budgets or dates. Return JSON only.
=== user ===
Project (all evidence so far, oldest first):
{{project_json}}

Our services and references:
{{service_catalogue}}

Today is {{today}}.
Write 2 sentences for a salesperson: why this project matters for us (which of our services fit, and how early we are compared with the expected procurement),
and the concrete next action with timing (which unit or role to contact, and when).
Also give the next action alone as one short line.

Return JSON only: {"sales_note": "<2 sentences>", "suggested_action": "<one line, e.g. Intro with Education Division in Q1 2027>"}
