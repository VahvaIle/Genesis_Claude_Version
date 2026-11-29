"""Not a project: pure policy, regulation, curriculum, company finance, zoning base maps and items
that are only an initiative are excluded from the sales output (owner's MVP prompt, Step 2).

  signal_reason(signal, item_title=None) -> reason | None     None = a real project signal
  run(conn) -> stats        sets projects.relevance_class = "project" or "not_a_project:<reason>"
  cap(catalogue) -> fn      engagement.run hook: hides excluded projects, and a project with no
                            core service is capped at Monitor (never Act now)

Sources of a reason, first match wins:
1. the extraction model's field `not_a_project` (prompts/extract.md v4);
2. deterministic Finnish / Swedish / English cues in the name, summary and quotes (below);
3. initiative only: the document is a council initiative (aloite) and the signal states no
   plan, budget or date beyond the proposal itself (stage need_identified, empty timeline,
   no budget). An initiative ANSWER that states planned work keeps its dates and stays.
A project is excluded when MORE THAN HALF of its signals have a reason. Land sales (the city
selling or reserving a plot for a developer) are excluded too: they are not public procurements.
"""
import json
import re

REASONS = ("policy", "regulation", "curriculum", "company_finance", "initiative_only", "zoning_base_map",
           "land_sale")
RULES = [
    ("regulation", re.compile(r"rakennusjärjestyk|rakennusjärjestys|building code|järjestyssään|byggnadsordning", re.I)),
    ("curriculum", re.compile(r"opetussuunnitelm|curriculum|läroplan|\bS2[- ]", re.I)),
    ("company_finance", re.compile(r"lainakan|tilinpäätö|konserni|tytäryhteis|loan stock|financial statement|"
                                   r"taseen|bokslut|koncern", re.I)),
    ("zoning_base_map", re.compile(r"pohjakart|base map|baskarta", re.I)),
    # the city SELLING or leasing out a plot to a developer is not a public procurement
    ("land_sale", re.compile(r"tontin myyn|tonttien myyn|tontin varaus|tonttien varaus|myydään .{0,40}tont|"
                             r"esisopimu|kiinteistökaup|maanvuokrasopim|tontinluovutu|plot sale|sale of (the )?plot|"
                             r"land sale|pre-sale|preliminary sales? agreement|real estate sale|tomtförsälj|"
                             r"hintakilpailu|hinta- ja laatukilpailu|tonttikilpailu|sale of .{0,40}plots?|"
                             r"pre-?contract .{0,30}sale|plots? .{0,30}(for sale|sold|lease competition)|"
                             r"(leasing|lease) .{0,60}plot", re.I)),
]
# every inflection: aloite, aloitteen, aloitteeseen, aloitteesta, ryhmäaloite, kuntalaisaloite ...
# a plot deal that comes with a NEW public building (school, daycare, library ...) still leads to
# construction work: keep it (e.g. Hermanni plot 21689/1: leasing terms for a new school + daycare)
PUBLIC_BUILD = re.compile(r"new (primary |comprehensive )?(school|daycare|day-care|library|kindergarten)|"
                          r"uusi (koulu|päiväkoti|kirjasto)|uuden (koulun|päiväkodin)|"
                          r"(koulu|school).{0,40}(päiväkoti|daycare)", re.I)
INITIATIVE = re.compile(r"aloit(e|te)|motion|initiative", re.I)
MAJORITY = 0.5      # a project is excluded when MORE than half of its signals are not-a-project


def _j(v, default):
    if isinstance(v, (list, dict)):
        return v
    try:
        return json.loads(v) if v else default
    except (TypeError, ValueError):
        return default


def _text(sig):
    quotes = " ".join(e.get("quote_original") or "" for e in sig.get("evidence") or [])
    return " ".join([sig.get("project_name") or "", sig.get("summary_en") or "", quotes])


def signal_reason(sig, item_title=None):
    r = sig.get("not_a_project")
    if r in REASONS:
        return r
    text = _text(sig) + " " + (item_title or "")
    for reason, pat in RULES:
        if pat.search(text):
            if reason == "land_sale" and PUBLIC_BUILD.search(text) and not re.search(
                    r"re-?leas|lease renewal|vuokrasopimuksen jatk|jatkaminen", text, re.I):
                continue
            return reason
    timeline = sig.get("expected_timeline") or {}
    is_initiative = INITIATIVE.search(item_title or "") or INITIATIVE.search(text)
    if (is_initiative and sig.get("signal_stage") == "need_identified" and not any(timeline.values())
            and not sig.get("estimated_budget_eur")):
        return "initiative_only"
    return None


def run(conn):
    stats = {"projects": 0, "excluded": 0, "reasons": {}}
    sigs = {}
    for r in conn.execute(
            "SELECT ps.project_id, s.signal, d.item_title, p.item_title AS parent_title"
            " FROM project_signals ps JOIN signals s ON s.id = ps.signal_id"
            " LEFT JOIN document_chunks c ON c.id = s.chunk_id LEFT JOIN raw_documents d ON d.id = c.document_id"
            " LEFT JOIN raw_documents p ON p.id = d.attachment_of"):
        sigs.setdefault(r["project_id"], []).append(
            signal_reason(_j(r["signal"], {}), r["item_title"] or r["parent_title"]))
    for pid, reasons in sigs.items():
        stats["projects"] += 1
        flagged = [r for r in reasons if r]
        # Excluded when most signals are not-a-project: one regulation document can yield dozens of
        # "projects" (fences, yard heights, ...) that merge into one; a stray unflagged row must not
        # keep the regulation on the sales list.
        if reasons and len(flagged) > MAJORITY * len(reasons):
            reason = max(set(flagged), key=flagged.count)
            cls = f"not_a_project:{reason}"
            stats["excluded"] += 1
            stats["reasons"][reason] = stats["reasons"].get(reason, 0) + 1
        else:
            cls = "project"
        conn.execute("UPDATE projects SET relevance_class=? WHERE id=?", (cls, pid))
    conn.commit()
    return stats


def cap(catalogue):
    """engagement.run(cap=...) hook (see module docstring)."""
    from .engagement import project_class

    def _cap(project, info, opps):
        rc = project["relevance_class"] or "project"
        if rc.startswith("not_a_project"):
            return {"class": "hidden", "urgent": False, "hidden_reason": rc, "best": None,
                    "cap_reason": rc}
        if not catalogue.get("project_types") or info["class"] == "hidden":
            return info
        # The class comes from CORE services; non-core services alone are capped at Monitor.
        core = [o for o in opps if (o.get("weight") or 0) >= 1.0]
        core_info = project_class(core, project["lifecycle"])
        if core_info["class"] != "hidden":
            return core_info
        if info["class"] == "act_now":
            return dict(info, **{"class": "monitor", "urgent": False,
                                 "cap_reason": "no open core service: capped at Monitor"})
        return info
    return _cap
