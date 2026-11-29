"""The sales-signal contract (spec: "Output format") and its validation rules.

Rules enforced here:
- evidence.quote_original must be an exact substring of the source text
  (whitespace-normalised only); otherwise the evidence item is dropped, and a
  signal with no surviving evidence is rejected.
- Unknown values are null, never guessed: wrong-typed values become null.
- Dates may be a year, a year range or a month; earliest_date is parsed for sorting.
"""
import re

STAGES = ["need_identified", "planning", "budgeted", "procurement_coming", "tender_open"]
STAGE_RANK = {s: i for i, s in enumerate(STAGES)}
CATEGORIES = [
    "education_building", "health_social_building", "other_building",
    "infrastructure", "transport", "housing", "energy_environment",
    "IT", "health_social_services", "services", "other",
]
BUDGET_CONFIDENCE = ["stated", "estimated", "not_stated"]
DOCUMENT_TYPES = ["meeting_minutes", "agenda", "decision", "budget", "investment_programme",
                  "press_release", "attachment", "other"]
TIMELINE_KEYS = ["planning_start", "procurement", "completion"]
# Where the project is in its life. Only pre_tender projects are sales opportunities;
# the others are kept (history, market intelligence) but separated in outputs.
LIFECYCLES = ["pre_tender", "tendered", "in_implementation", "completed", "cancelled", "postponed"]
ACTIVE_LIFECYCLES = {"pre_tender", "postponed"}
PROJECT_TYPES = ["new_build", "renovation", "infrastructure", "other"]
NOT_A_PROJECT = ["policy", "regulation", "curriculum", "company_finance", "initiative_only", "zoning_base_map",
                 "land_sale"]
TIMELINE_BASIS = ["stated", "estimated"]   # stated = explicit in the source; estimated = source gives an estimate/target
STAKEHOLDER_ROLES = ["decision_body", "responsible_unit", "presenter", "contact", "user_unit",
                     "contractor", "partner", "other"]

# Fields the extract step must return for every signal (signal_id, relevance_score
# and earliest_date are added by the pipeline, not by the model).
MODEL_FIELDS = ["project_name", "organization", "department", "category", "signal_stage",
                "summary_en", "expected_timeline", "estimated_budget_eur", "budget_confidence",
                "services_needed", "evidence", "contact_hint", "confidence"]


def normalise_ws(text):
    return " ".join(str(text).split())


def quote_in_source(quote, source_text):
    """Exact-substring check, tolerant only of whitespace/line-break differences."""
    if not isinstance(quote, str) or len(quote.strip()) < 8:
        return False
    return normalise_ws(quote) in normalise_ws(source_text)


_YEAR = r"(19|20)\d{2}"


def parse_earliest_date(value):
    """FIRST day of a stated period, for sorting: '2027' -> '2027-01-01'; '2027-2028' ->
    '2027-01-01'; '2028-08' -> '2028-08-01'; 'Q3 2027' -> '2027-07-01'; else None.
    (Contact windows use genesis.dates.parse, where a year means 1 July.)"""
    if not isinstance(value, str):
        return None
    v = value.strip()
    m = re.match(rf"^({_YEAR})-(\d{{2}})-(\d{{2}})", v)
    if m:
        return f"{m.group(1)}-{m.group(3)}-{m.group(4)}"
    m = re.match(rf"^({_YEAR})-(0[1-9]|1[0-2])$", v)
    if m:
        return f"{m.group(1)}-{m.group(3)}-01"
    m = re.match(rf"^[Qq]([1-4])\s*/?\s*({_YEAR})$", v)
    if m:
        return f"{m.group(2)}-{(int(m.group(1)) - 1) * 3 + 1:02d}-01"
    m = re.match(rf"^({_YEAR})", v)
    if m:
        return f"{m.group(1)}-01-01"
    return None


def earliest_date(timeline):
    """Earliest parseable date across the timeline fields (None if none)."""
    if not isinstance(timeline, dict):
        return None
    dates = [d for d in (parse_earliest_date(timeline.get(k)) for k in TIMELINE_KEYS) if d]
    return min(dates) if dates else None


def _str_or_none(v):
    return v.strip() if isinstance(v, str) and v.strip() else None


def validate_signal(raw, source_text, *, source_url, document_type, document_date, page,
                    service_ids):
    """Return (clean_signal, None) or (None, reason). Never raises on bad model output.

    source_url/document_type/document_date/page come from our own document record and
    overwrite whatever the model wrote, so provenance can't be hallucinated.
    """
    if not isinstance(raw, dict):
        return None, "not an object"
    name = _str_or_none(raw.get("project_name"))
    if not name:
        return None, "missing project_name"
    stage = raw.get("signal_stage")
    if stage not in STAGES:
        return None, f"invalid signal_stage {stage!r}"

    evidence = []
    for ev in raw.get("evidence") or []:
        if not isinstance(ev, dict) or not quote_in_source(ev.get("quote_original"), source_text):
            continue
        evidence.append({
            "quote_original": ev["quote_original"].strip(),
            "quote_en": _str_or_none(ev.get("quote_en")),
            "source_url": source_url,
            "document_type": document_type if document_type in DOCUMENT_TYPES else "other",
            "document_date": document_date,
            "page": page,
        })
    if not evidence:
        return None, "no evidence quote found verbatim in source"

    timeline_raw = raw.get("expected_timeline") if isinstance(raw.get("expected_timeline"), dict) else {}
    timeline = {k: _str_or_none(timeline_raw.get(k)) for k in TIMELINE_KEYS}
    basis_raw = raw.get("timeline_basis") if isinstance(raw.get("timeline_basis"), dict) else {}
    # A basis only makes sense for a value that exists; default to "estimated" (the safe claim).
    timeline_basis = {k: (basis_raw.get(k) if basis_raw.get(k) in TIMELINE_BASIS else "estimated")
                      if timeline[k] else None for k in TIMELINE_KEYS}

    lifecycle = raw.get("lifecycle")
    if lifecycle not in LIFECYCLES:
        lifecycle = "tendered" if stage == "tender_open" else "pre_tender"

    stakeholders = []
    for s in raw.get("stakeholders") or []:
        if isinstance(s, dict) and _str_or_none(s.get("name")):
            role = s.get("role") if s.get("role") in STAKEHOLDER_ROLES else "other"
            item = {"role": role, "name": s["name"].strip()[:200]}
            if item not in stakeholders:
                stakeholders.append(item)

    budget = raw.get("estimated_budget_eur")
    if isinstance(budget, bool) or not isinstance(budget, (int, float)) or not 0 < budget < 1e12:
        budget = None
    budget_conf = raw.get("budget_confidence")
    if budget is None:
        budget_conf = "not_stated"
    elif budget_conf not in BUDGET_CONFIDENCE or budget_conf == "not_stated":
        budget_conf = "stated"

    conf = raw.get("confidence")
    conf = float(conf) if isinstance(conf, (int, float)) and not isinstance(conf, bool) else 0.0
    conf = min(max(conf, 0.0), 1.0)

    category = raw.get("category")
    services, service_evidence = [], []
    for s in raw.get("services_needed") if isinstance(raw.get("services_needed"), list) else []:
        if isinstance(s, str):
            services.append(s)
        elif isinstance(s, dict) and isinstance(s.get("id"), str):
            # a service is assigned only with a supporting quote that is verbatim in the source
            q = s.get("quote")
            if quote_in_source(q, source_text):
                services.append(s["id"])
                service_evidence.append({"id": s["id"], "quote": q.strip()})
    ptype = raw.get("project_type") if raw.get("project_type") in PROJECT_TYPES else None
    nap = raw.get("not_a_project") if raw.get("not_a_project") in NOT_A_PROJECT else None

    clean = {
        "signal_id": None,  # assigned on insert
        "project_name": name,
        "organization": _str_or_none(raw.get("organization")),
        "department": _str_or_none(raw.get("department")),
        "category": category if category in CATEGORIES else "other",
        "signal_stage": stage,
        "lifecycle": lifecycle,
        "summary_en": _str_or_none(raw.get("summary_en")),
        "expected_timeline": timeline,
        "timeline_basis": timeline_basis,
        "stakeholders": stakeholders[:12],
        "case_id": None,  # set from document metadata by extract, never by the model
        "earliest_date": earliest_date(timeline),
        "estimated_budget_eur": budget,
        "budget_confidence": budget_conf,
        "services_needed": [s for s in dict.fromkeys(services) if s in service_ids],
        "service_evidence": [e for e in service_evidence if e["id"] in service_ids],
        "project_type": ptype,
        "not_a_project": nap,
        "evidence": evidence,
        "contact_hint": _str_or_none(raw.get("contact_hint")),
        "confidence": round(conf, 3),
        "relevance_score": None,  # computed in step 6
        "suggested_action": None,  # written in step 6
    }
    return clean, None
