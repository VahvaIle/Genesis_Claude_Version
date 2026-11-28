"""Deterministic pre-filter on agenda item titles (runs before any AI).

`keep_item(title, text) -> (keep, reason)` decides whether an agenda item can possibly
describe a future project. `classify(...)` returns the same decision as the dict stored in
`raw_documents.rule_result`: {"keep": bool, "reason": str, "project_hint": bool}. `project_hint` is
true when a project/investment term matched; genesis/filter.py lets such items bypass its
keyword gate.

Recall matters more than precision: an item is dropped only when its title clearly
belongs to a category that never carries a project (meeting formalities, elections,
appeals, damages, ...). When unsure, keep. Order of checks:

  1. PROJECT terms in the title (hankesuunnitelma, investointi, hankinta, ...) -> keep
     (project=true). These override every drop rule: "Lausunto ... hankesuunnitelmasta"
     or "Hankintapäätöksen oikaisuvaatimus" are kept.
  2. Explicit drop of formal routing items ("... jätettyihin aloitteisiin vastaaminen").
  3. Council initiatives / wish motions (aloite, toivomusponsi) -> keep: they are early needs.
  4. DROP categories by title (see DROP below). A "statement to another authority"
     drop is rescued when the item text mentions an own project document.
  5. SOFT project-ish words (suunnitelma, kaava, koulu, vuokra, järjestelmä, ...) -> keep.
  6. Otherwise keep ("default").

Patterns match the case-folded title, with a council referral prefix such as
"V 16.12.2026, " removed. Finnish stems are matched as substrings because of
compounds ("koulurakennushanke"); a few Swedish equivalents are included.
"""
import re

# 1. Strong project / investment / procurement vocabulary.
PROJECT = [
    ("plan_document", r"hankesuunnitelm|tarveselvity|tarvepäätö|hankeohjelm|esiselvity|projektplan|behovsutredning"),
    ("project", r"hanke\b|hankkee|hankkei|projekti"),
    ("investment", r"investoin|investering"),
    ("construction", r"perusparann|peruskorja|uudisraken|laajennu|rakentamis|rakennushank|rakennuttami|"
                     r"väistöti|lisäti|korjaushank|saneerau|ombyggnad|nybygg|tillbyggnad"),
    ("procurement", r"hankin(ta|nan|nat|tojen|toj)|kilpailut|urakk|toteutussopimu|puitejärjestely|"
                    r"tarjouskilpailu|palveluseteli|liikkeenluovutu|ulkoistami|upphandl"),
    ("budget", r"talousarvi|taloussuunnitelm|määrära|kustannusarvi|enimmäishin|rahoitu|budget|"
               r"valtionavustu|eu-rahoitu|hankeavustu"),
    ("it_system", r"tietojärjestelm|järjestelmähank|ohjelmisto|digitalisaatio|ict-|tekoäly|datakeskus"),
]

# 2. Formal routing of initiatives (the initiatives themselves are handled one by one).
ROUTING = r"jätettyihin aloitteisiin|aloitteiden käsittelytilan|aloitteisiin vastaaminen"

# 3. Initiatives and council wish motions.
INITIATIVE = r"aloite|aloitteen|toivomusponsi|motion"

# 4. Categories that never describe a project on their own (title only).
DROP = [
    ("meeting_formality", r"laillisuu|päätösvaltaisuu|pöytäkirjan tarkast|pöytäkirjantarkast|kokouksen avaa|"
                          r"esityslistan hyväksy|kokousaikataulu|kokousajankoh|kokousten ajankoh|ilmoitusasiat|"
                          r"kokouksen järjestäytymi|sidonnaisuusilmoitu|laglighet|beslutför|protokolljuster|"
                          # Seen on real Helsinki council agendas (2026-11): procedural items with no content.
                          r"^kyselytunti$|kokouksessa jätetyt aloitteet|kuntalaisaloitteet ja nuorten aloitteet|"
                          r"tuloveroprosent|kiinteistöveroprosent"),
    ("election_appointment", r"\bvalinta\b|\bvalinnat\b|valitseminen|nimeämi|nimittämi|\beron\b|\bero\b|"
                             r"eroamin|luottamustoimesta|jäsenen ja varajäsenen|varajäsenen|puheenjohtajan|"
                             r"yhtiökokousedusta|edustajien|\bval av\b|befrielse från"),
    ("appeal", r"oikaisuvaatimu|\bvalitu(s|ks|kse)|muutoksenha|hallinto-oikeu|kantelu|hallintokantelu|"
               r"rättelseyrkande|besvär"),
    ("decision_monitoring", r"päätösten seuraami|täytäntöönpano|otto-oikeu|asian ottamatta|"
                            r"viranhaltijapäätösten|delegointi|verkställighet"),
    ("damages", r"vahingonkorvau|korvausvaatimu|kunnan vastuu|skadestånd"),
    ("association_grant", r"(?<!valtion)(?<!hanke)(?<!investointi)avustu(s|ks|st|kse)|toiminta-avustu|"
                          r"kohdeavustu|understöd"),
    ("personnel", r"virkavapa|irtisano|lomautu|palkkau|palkan |virkasuhte|työsuhteen|kelpoisuusvaatimu|"
                  r"virantäyt|viran täyttämi|henkilöstöasi|tehtävään ottami"),
    ("honour_travel", r"kunniamerki|huomionosoitu|palkitsemi|ulkomaanmatk|virkamatk|edustusmatk|ystävyyskaupun"),
    ("statement_to_others", r"^lausunto|lausunnon antami|lausunto \S+(lle|lta)\b|^utlåtande"),
]

# Text evidence that rescues a "statement" drop (statement about the city's own project).
STATEMENT_RESCUE = r"hankesuunnitelm|tarveselvity|investointiohjelm|kustannusarvi|enimmäishin"

# 5. Softer project-ish words (do not override drops).
SOFT = (r"suunnitelm|kaava|ohjelma|kehittämi|strategi|sopimu|vuokra|kiinteistö|tontti|tontin|koulu|"
        r"päiväko|kirjasto|uimahall|liikuntapaik|urheilu|sairaal|terveysase|asema|katu|silta|raitio|"
        r"metro|tunneli|pyörä|puisto|satam|energia|aurinko|lämpö|ilmasto|sähkö|järjestelm|digi|"
        r"palvelu|tilat|tilojen|rakennu|toimiti|selvity|kehys")

_REFERRAL = re.compile(r"^\s*(?:v|kv)\s+\d{1,2}\.\d{1,2}\.(?:19|20)\d{2}\s*,\s*", re.I)


def _norm(title):
    t = " ".join((title or "").split())
    return _REFERRAL.sub("", t).casefold()


def _first(patterns, hay):
    for name, pattern in patterns:
        m = re.search(pattern, hay)
        if m:
            return name, m.group(0).strip()
    return None


def classify(title, text=""):
    """Rule decision as a dict {"keep", "reason", "project_hint"} (stored as rule_result JSON)."""
    t = _norm(title)
    if not t:
        return {"keep": True, "reason": "keep:no_title", "project_hint": False}
    hit = _first(PROJECT, t)
    if hit:
        return {"keep": True, "reason": f"keep:project_term:{hit[0]} ({hit[1]})", "project_hint": True}
    m = re.search(ROUTING, t)
    if m:
        return {"keep": False, "reason": f"drop:initiative_routing ({m.group(0)})", "project_hint": False}
    m = re.search(INITIATIVE, t)
    if m:
        return {"keep": True, "reason": f"keep:initiative ({m.group(0)})", "project_hint": False}
    hit = _first(DROP, t)
    if hit:
        name, word = hit
        if name == "statement_to_others":
            m = re.search(STATEMENT_RESCUE, (text or "")[:4000].casefold())
            if m:
                return {"keep": True, "reason": f"keep:statement_about_project ({m.group(0)})", "project_hint": True}
        return {"keep": False, "reason": f"drop:{name} ({word})", "project_hint": False}
    m = re.search(SOFT, t)
    if m:
        return {"keep": True, "reason": f"keep:soft_term ({m.group(0)})", "project_hint": False}
    return {"keep": True, "reason": "keep:default", "project_hint": False}


def keep_item(title, text=""):
    """(keep, reason) for an agenda item. See module docstring for the rule order."""
    r = classify(title, text)
    return r["keep"], r["reason"]


# --- attachments --------------------------------------------------------------

ATTACHMENT_SKIP = (r"tulostusversio|salassa|ei julkaista|henkilö|ansioluettelo|\bcv\b|valitu|oikaisuvaatim|"
                   r"muistutu|mielipite|mielipide|vastine|kuulutu|asukaspalaut|allekirjoi|valtakirj|"
                   r"pöytäkirjanote|ote pöytäkirjasta")
ATTACHMENT_MAP = r"kartta|karttaliite|sijaintikart|asemapiirr|piirustu|havainnekuv|valokuv|kuvaliite|ilmakuva"
ATTACHMENT_PLAN = r"hankesuunnitelm|tarveselvity|suunnitelm"
ATTACHMENT_KEEP = (r"hankesuunnitelm|tarveselvity|investoin|talousarvi|taloussuunnitelm|suunnitelm|selvity|"
                   r"kustannu|hanke|ohjelm|laskelm|toteutu|raken|perusparann|peruskorja|laajennu|tilaohjelm|"
                   r"budjet|rahoitu|sopimu|strategi|hankin|kilpailut|urakk|raportti|arvio|tarjou|esitys|"
                   r"lausunto|projekt|kehittämi|tiekartta|vaihtoehtotarkast")


def attachment_wanted(label):
    """(wanted, reason) for an attachment label such as "1. Hankesuunnitelma Kankarepuisto 13.10.2026"."""
    l = re.sub(r"^\s*\d+\.\s*", "", " ".join((label or "").split())).casefold()
    if not l:
        return False, "skip:no_label"
    m = re.search(ATTACHMENT_SKIP, l)
    if m:
        return False, f"skip:{m.group(0)}"
    m = re.search(ATTACHMENT_MAP, l)
    if m and not re.search(ATTACHMENT_PLAN, l):
        return False, f"skip:map_or_image ({m.group(0)})"
    m = re.search(ATTACHMENT_KEEP, l)
    if m:
        return True, f"keep:{m.group(0)}"
    return False, "skip:not_substantive"
