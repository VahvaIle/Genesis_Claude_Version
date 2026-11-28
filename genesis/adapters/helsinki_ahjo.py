"""Helsinki decisions portal (paatokset.hel.fi, backed by the Ahjo case system).

Crawl shape (each level is a crawl_queue kind; genesis/collect.py drives it):

  archive    /fi/paattajat/<body-slug>/asiakirjat?year=YYYY&page=N    ~25 meetings per page
  meeting    /fi/paattajat/<body-slug>/asiakirjat/<meeting-id>         "Pöytäkirja" (minutes) or "Esityslista" (agenda)
  item       /fi/asia/hel-2026-006394/<uuid>  (formal items: /fi/asia/<uuid>)   one agenda item
  attachment https://ahjojulkaisu.hel.fi/<GUID>.pdf                   project plans, needs assessments, ...

* Item pages become one Document each, with clean text (navigation, share buttons and the
  appeal-instructions boilerplate removed; section headings kept as their own lines;
  presenter/contact persons kept as name + title only, phone numbers and e-mails dropped).
* Attachments are enqueued only for items that pass `rules.keep_item` and whose label looks
  substantive (`rules.attachment_wanted`). The whole-meeting PDF ("Lataa tulostusversio")
  is never fetched: it duplicates the item pages.
* The item's "Päätöshistoria" (every handling of the case across bodies) is stored as
  `case_history`; handlings by bodies outside the configured list (or outside the configured
  years) are enqueued as lower-priority items so the case timeline is complete.
* Refresh: current-year archive page 0 daily (new meetings); agenda meeting pages every
  2 days until they turn into minutes (items reappear as decisions); minutes are final.

Config (config/sources/helsinki.json): bodies [{slug, name}], from_year (default 2023) or
years_back, to_year (default current year + 1), follow_history (default true),
attachments (default true), skip_dropped_items (default false: fetch and store every item
so rule decisions can be audited; true skips fetching items whose title the rules drop).
"""
import datetime as dt
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup, NavigableString

from genesis import fetch, rules
from genesis.adapters import register
from genesis.adapters.base import Adapter, Document, HandleResult, QueueItem

BASE = "https://paatokset.hel.fi"
PAGE_SIZE = 25

ARCHIVE_PATH = re.compile(r"^/fi/paattajat/([a-z0-9-]+)/asiakirjat/?$")
MEETING_PATH = re.compile(r"^/fi/paattajat/([a-z0-9-]+)/asiakirjat/([A-Za-z0-9]+)/?$")
ITEM_PATH = re.compile(r"^/fi/asia/(?:(hel-(\d{4})-(\d{6}))/)?([0-9a-f-]{36})/?$", re.I)
CASE_ID = re.compile(r"\bHEL\s+(\d{4})-(\d{6})\b", re.I)
FI_DATE = re.compile(r"(\d{1,2})\.(\d{1,2})\.((?:19|20)\d{2})")
HISTORY_LABEL = re.compile(r"^(?P<body>.+?)\s+(?P<meeting>\d{1,3})/(?P<date>\d{1,2}\.\d{1,2}\.(?:19|20)\d{2})\s*$")
INDEX = re.compile(r"^\s*(?P<no>\d{1,3})\.(?:\s*/\s*(?P<para>\d{1,4})\s*§)?")

BLOCK_TAGS = {"p", "div", "section", "article", "li", "ul", "ol", "table", "tr", "h1", "h2", "h3", "h4",
              "h5", "h6", "br", "header", "footer", "dt", "dd", "dl", "blockquote", "pre"}
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE = re.compile(r"(?:puhelin|puh\.|telefon|tel\.)\s*:?\s*\+?[\d ()-]{6,}\d|^\+?\d[\d ()-]{6,}\d$", re.I)
DROP_SECTIONS = {"muutoksenhaku", "sökande av ändring", "appeal"}
LINE_CHROME = {"Sulje", "Avaa kaikki", ",", "Lataa tulostusversio (pdf)"}


def fi_date(s):
    """'23.11.2026' (anywhere in s) -> '2026-11-23'."""
    m = FI_DATE.search(s or "")
    if not m:
        return None
    d, mo, y = (int(x) for x in m.groups())
    try:
        return dt.date(y, mo, d).isoformat()
    except ValueError:
        return None


def case_id_from_url(url):
    m = ITEM_PATH.match(urlsplit(url).path)
    return f"HEL {m.group(2)}-{m.group(3)}" if m and m.group(1) else None


def normalise_case_id(s):
    m = CASE_ID.search(s or "")
    return f"HEL {m.group(1)}-{m.group(2)}" if m else None


def _soup(raw, ctype=""):
    m = re.search(r"charset\s*=\s*['\"]?([\w-]+)", ctype or "", re.I)
    return BeautifulSoup(raw, "html.parser", from_encoding=m.group(1) if m else "utf-8")


def _one_line(el):
    return " ".join(el.get_text(" ", strip=True).split()) if el is not None else ""


def block_text(el):
    """Text of an element with one line per block element and inline text kept together."""
    if el is None:
        return ""
    junk = [t for t in el.find_all(True)
            if t.name in ("button", "script", "style", "noscript", "svg", "nav")
            or {"visually-hidden", "is-hidden"} & set(t.get("class") or [])]
    for tag in junk:
        if not tag.decomposed:
            tag.decompose()
    for tag in el.find_all(True):
        if tag.name in BLOCK_TAGS:
            tag.insert_before(NavigableString("\n"))
            tag.insert_after(NavigableString("\n"))
            if tag.name == "li":
                tag.insert(0, NavigableString("- "))
        elif tag.name in ("td", "th"):
            tag.insert_after(NavigableString(" | "))
    lines = []
    for line in el.get_text("").split("\n"):
        line = " ".join(line.split()).strip(" |") if "|" in line else " ".join(line.split())
        if line and line != "-":
            lines.append(line)
    return "\n".join(lines)


def scrub_contacts(text):
    """Remove e-mail addresses and phone lines (personal contact details are not stored)."""
    out = []
    for line in text.split("\n"):
        line = PHONE.sub("", EMAIL.sub("", line)).strip(" ,;")
        if line and line not in LINE_CHROME and not re.fullmatch(r"(puhelin|sähköposti|puh\.?)\s*:?", line, re.I):
            out.append(line)
    return "\n".join(out)


@register
class HelsinkiAhjo(Adapter):
    name = "helsinki_ahjo"
    org = "City of Helsinki"
    hosts = {"paatokset.hel.fi", "ahjojulkaisu.hel.fi"}

    def __init__(self, config):
        super().__init__(config)
        self.org = config.get("org") or self.org
        self.today = config.get("_today") or dt.date.today()          # tests pin the date
        self.bodies = [b if isinstance(b, dict) else {"slug": b} for b in config.get("bodies", [])]
        self.body_names = {self._key(b.get("name") or b["slug"]) for b in self.bodies}
        to_year = config.get("to_year") or self.today.year + 1
        if config.get("years_back") is not None:
            from_year = self.today.year - int(config["years_back"])
        else:
            from_year = int(config.get("from_year") or 2023)
        self.years = list(range(int(to_year), from_year - 1, -1))      # newest first
        self.follow_history = config.get("follow_history", True)
        self.attachments = config.get("attachments", True)
        self.skip_dropped_items = config.get("skip_dropped_items", False)

    @staticmethod
    def _key(name):
        n = re.sub(r"^helsingin\s+", "", (name or "").strip().casefold())
        return re.sub(r"[^a-zåäö0-9]+", "", n)

    def source_url(self):
        return self.config.get("source_url") or f"{BASE}/fi/paattajat"

    # --- seeds -----------------------------------------------------------------

    def archive_url(self, slug, year, page=0):
        return f"{BASE}/fi/paattajat/{slug}/asiakirjat?year={year}&page={page}"

    def archive_refresh(self, year, page):
        """Days until an archive page is fetched again (None = never)."""
        if page != 0:
            return None
        if year >= self.today.year:
            return 1
        if year == self.today.year - 1 and self.today.month <= 2:   # late minutes of December meetings
            return 1
        return None

    # Queue priority: newest year first, then depth-first (attachment > item > meeting > archive),
    # so every bounded run turns into stored documents right away and the backfill works
    # backwards in time. Lower = sooner.
    KIND_RANK = {"attachment": 1, "item": 2, "history": 4, "meeting": 6, "archive": 8}

    def prio(self, kind, when=None):
        year = None
        if isinstance(when, int):
            year = when
        elif isinstance(when, str) and re.match(r"(19|20)\d{2}", when):
            year = int(when[:4])
        age = max(0, self.today.year - year) if year else 1
        return age * 100 + self.KIND_RANK[kind]

    def seeds(self):
        out = []
        for year in self.years:
            for b in self.bodies:
                out.append(QueueItem(self.archive_url(b["slug"], year), "archive",
                                     {"body": b.get("name") or b["slug"], "slug": b["slug"], "year": year, "page": 0},
                                     priority=self.prio("archive", year), refresh_after_days=self.archive_refresh(year, 0)))
        return out

    # --- dispatch ----------------------------------------------------------------

    def handle(self, item, fetched):
        kind = item.get("kind")
        meta = item.get("meta") or {}
        if kind == "attachment" or fetched.raw[:5] == b"%PDF-" or "pdf" in (fetched.content_type or "").lower():
            return self.handle_attachment(item, meta, fetched)
        if kind == "archive":
            return self.handle_archive(item, meta, fetched)
        if kind == "meeting":
            return self.handle_meeting(item, meta, fetched)
        if kind == "item":
            return self.handle_item(item, meta, fetched)
        return HandleResult(note=f"unknown kind {kind}")

    # --- archive -----------------------------------------------------------------

    def handle_archive(self, item, meta, fetched):
        soup = _soup(fetched.raw, fetched.content_type)
        q = parse_qs(urlsplit(item["url"]).query)
        year = int(meta.get("year") or q.get("year", [self.today.year])[0])
        page = int(meta.get("page") if meta.get("page") is not None else q.get("page", [0])[0])
        slug = meta.get("slug") or ARCHIVE_PATH.match(urlsplit(item["url"]).path).group(1)
        body = meta.get("body") or next((b.get("name") for b in self.bodies if b["slug"] == slug), None) or slug
        res = HandleResult()
        cards = soup.select(".card__link") or soup.select("main a[href]")
        meetings = []
        for a in cards:
            href = urljoin(BASE, a.get("href", ""))
            m = MEETING_PATH.match(urlsplit(href).path)
            if not m or urlsplit(href).hostname != "paatokset.hel.fi":
                continue
            label = _one_line(a)
            card = a.find_parent(class_="card") or a.parent
            t = card.find("time") if card else None
            date = (t.get("datetime") or "")[:10] if t is not None and t.get("datetime") else fi_date(_one_line(card))
            is_agenda = bool(re.match(r"esityslista|föredragningslista|agenda", label, re.I))
            num = re.search(r"(\d{1,3})\s*-\s*((?:19|20)\d{2})", label)
            meetings.append(href)
            res.enqueue.append(QueueItem(
                href, "meeting",
                {"body": body, "slug": slug, "meeting": f"{num.group(1)}/{num.group(2)}" if num else label,
                 "meeting_label": label, "meeting_date": date, "minutes": not is_agenda},
                priority=self.prio("meeting", date or year), refresh_after_days=2 if is_agenda else None))
        count = soup.select_one(".content-list-with-count__count")
        total = int(re.search(r"\d+", count.get_text()).group(0)) if count and re.search(r"\d+", count.get_text()) else None
        more = (page + 1) * PAGE_SIZE < total if total is not None else len(meetings) >= PAGE_SIZE
        if more and meetings:
            res.enqueue.append(QueueItem(self.archive_url(slug, year, page + 1), "archive",
                                         {"body": body, "slug": slug, "year": year, "page": page + 1},
                                         priority=self.prio("archive", year), refresh_after_days=self.archive_refresh(year, page + 1)))
        res.refresh_after_days = self.archive_refresh(year, page) or 0
        res.note = f"{len(meetings)} meetings" + (f" of {total}" if total is not None else "")
        return res

    # --- meeting -----------------------------------------------------------------

    def handle_meeting(self, item, meta, fetched):
        soup = _soup(fetched.raw, fetched.content_type)
        main = soup.find("main") or soup
        text = _one_line(main)
        m = re.search(r"Kokousaika:?\s*([\d.]+)", text)
        date = (fi_date(m.group(1)) if m else None) or meta.get("meeting_date")
        title = _one_line(soup.find("title")).split("|")[0].strip()
        res = HandleResult()
        has_para = False
        for a in main.select(".policymaker-list-item--agenda-item a[href], a[href^='/fi/asia/']"):
            href = urljoin(BASE, a.get("href", ""))
            m = ITEM_PATH.match(urlsplit(href).path)
            if not m or any(q.url == href for q in res.enqueue):
                continue
            idx_el = a.select_one(".agenda-item__index-number")
            subj_el = a.select_one(".agenda-item__subject")
            idx = _one_line(idx_el) if idx_el else ""
            subject = _one_line(subj_el) if subj_el else re.sub(r"^\s*\d{1,3}\.(\s*/\s*\d{1,4}\s*§)?\s*", "", _one_line(a))
            im = INDEX.match(idx or _one_line(a))
            has_para = has_para or bool(im and im.group("para"))
            res.enqueue.append(QueueItem(href, "item", {
                "body": meta.get("body"), "meeting": meta.get("meeting") or title, "meeting_date": date,
                "item_no": im.group("no") if im else None, "section": im.group("para") if im else None,
                "item_title": subject, "case_id": case_id_from_url(href)}, priority=self.prio("item", date)))
        # "Pöytäkirja" (minutes, final) | "Esityslista" (agenda) | "Päätöstiedote" (decision bulletin).
        prefix = _one_line(main.select_one(".minutes__header-prefix"))
        if prefix:
            final = bool(re.match(r"pöytäkirja|protokoll|minutes", prefix, re.I))
            minutes = final or has_para
        else:
            minutes = has_para or meta.get("minutes", True) is not False
            final = minutes
        for q in res.enqueue:
            q.meta["minutes"] = minutes
        if self.skip_dropped_items:
            res.enqueue = [q for q in res.enqueue if rules.keep_item(q.meta.get("item_title"))[0]]
        # Agendas turn into minutes at the same URL: re-fetch until then (for at most ~3 months).
        recent = date is None or (self.today - dt.date.fromisoformat(date)).days < 90
        res.refresh_after_days = 2 if (not final and recent) else 0
        res.note = f"{prefix or ('minutes' if minutes else 'agenda')} {title}: {len(res.enqueue)} items"
        return res

    # --- item --------------------------------------------------------------------

    def parse_item(self, url, raw, ctype=""):
        """Structured content of an item page (used by handle_item and tests)."""
        soup = _soup(raw, ctype)
        article = soup.select_one("article.issue") or soup.find("main") or soup
        h1 = _one_line(article.select_one("h1"))
        item_title = _one_line(article.select_one(".issue-content__title")) or h1 or \
            _one_line(soup.find("title")).split("|")[0].rsplit(" – ", 1)[0].strip()
        indices = _one_line(article.select_one(".issue-content__indices"))
        body_label = _one_line(article.select_one(".issue-content__labels"))
        case_id = normalise_case_id(_one_line(article.select_one(".issue__diarynumber"))) or case_id_from_url(url)
        topic = _one_line(article.select_one(".issue__category"))
        history, current = [], None
        for li in article.select(".issue__meetings-select li"):
            a = li.find("a", href=True)
            label = " ".join((li.get("title") or _one_line(li)).split())
            hm = HISTORY_LABEL.match(label)
            hbody = re.sub(r"^Helsingin\s+", "", hm.group("body")) if hm else label
            entry = {"body": hbody[:1].upper() + hbody[1:],
                     "meeting": hm.group("meeting") if hm else None,
                     "date": fi_date(hm.group("date")) if hm else fi_date(label),
                     "url": urljoin(BASE, a["href"] if a else li.get("data-url", ""))}
            history.append(entry)
            if "selected" in (li.get("class") or []) or entry["url"] == url:
                current = entry
        sections = []
        content = article.select_one(".issue-content__container")
        if content is not None:
            for sec in content.select(".SisaltoSektio, .accordion__wrapper"):
                if sec.find_parent(class_="accordion__wrapper") is not None or sec.find_parent(class_="SisaltoSektio") is not None:
                    continue
                head = sec.select_one(".SisaltoOtsikko, .accordion-item__header")
                heading = _one_line(head)
                if heading.casefold() in DROP_SECTIONS:
                    continue
                if head is not None:
                    head.decompose()
                sections.append((heading, scrub_contacts(block_text(sec))))
        people = []
        for box in article.select(".issue__more-info"):
            role = _one_line(box.find(["h3", "h4"]))
            for card in box.select(".contact-card"):
                name = _one_line(card.select_one(".contact-card__person-name")).replace("Nimi ", "", 1)
                title = _one_line(card.select_one(".contact-card__person-title")).replace("Titteli ", "", 1)
                people.append((role, ", ".join(x for x in (name, title) if x)))
        attachments = []
        for att in article.select(".issue__attachment"):
            a = att.find("a", href=True)
            info = _one_line(att.select_one(".issue__attachment__info"))
            label = _one_line(att)
            if info:
                label = label.replace(info, "").strip()
            attachments.append({"label": label, "url": urljoin(BASE, a["href"]) if a else None,
                                "published": a is not None})
        return {"item_title": item_title, "case_title": h1, "indices": indices, "body": body_label,
                "case_id": case_id, "topic": topic, "history": history, "current": current,
                "sections": sections, "people": people, "attachments": attachments}

    @staticmethod
    def item_text(p, meeting_date=None):
        lines = [p["item_title"]]
        cur = p["current"] or {}
        date = meeting_date or cur.get("date")
        head = ", ".join(x for x in (
            " ".join(y for y in (p["body"] or cur.get("body"), cur.get("meeting") and f"kokous {cur['meeting']}") if y),
            date and dt.date.fromisoformat(date).strftime("%d.%m.%Y"), p["indices"]) if x)
        if head:
            lines.append(head)
        if p["case_id"]:
            lines.append(f"Diaarinumero {p['case_id']}")
        if p["case_title"] and p["case_title"] != p["item_title"]:
            lines.append(f"Asia: {p['case_title']}")
        if p["topic"]:
            lines.append(f"Aihe: {p['topic']}")
        for heading, body in p["sections"]:
            lines.append("")
            if heading:
                lines.append(heading)
            if body:
                lines.append(body)
        if p["people"]:
            lines.append("")
            role = None
            for r, who in p["people"]:
                if r != role:
                    lines.append(r)
                    role = r
                lines.append(who)
        if p["attachments"]:
            lines.append("")
            lines.append("Liitteet")
            for a in p["attachments"]:
                lines.append(a["label"] + ("" if a["published"] else " (ei julkaista internetissä)"))
        return "\n".join(lines).strip()

    def handle_item(self, item, meta, fetched):
        p = self.parse_item(fetched.url, fetched.raw, fetched.content_type)
        if not p["item_title"] and not p["sections"]:
            raise ValueError("item page without title or content (layout changed?)")
        current = p["current"] or {}
        meeting_date = meta.get("meeting_date") or current.get("date")
        if "minutes" in meta:
            minutes = bool(meta["minutes"])
        else:   # reached via decision history: decide from the page itself
            minutes = "§" in p["indices"] or any(h.casefold() == "päätös" for h, _ in p["sections"])
        body = meta.get("body") or p["body"] or current.get("body")
        text = self.item_text(p, meeting_date)
        doc = Document(
            url=fetched.url, doc_type="decision" if minutes else "agenda", org=self.org,
            raw=fetched.raw, content_type=fetched.content_type, title=p["item_title"] or meta.get("item_title"),
            body=body, published_at=meeting_date, meeting_date=meeting_date,
            case_id=p["case_id"] or meta.get("case_id"), item_title=p["item_title"] or meta.get("item_title"),
            case_history=p["history"], text=text)
        res = HandleResult(documents=[doc])
        keep, reason = rules.keep_item(doc.item_title, text)
        res.note = f"{'keep' if keep else 'drop'}: {reason}"
        if not keep:
            return res
        if self.attachments:
            for a in p["attachments"]:
                if not a["url"] or urlsplit(a["url"]).hostname not in self.hosts:
                    continue
                wanted, why = rules.attachment_wanted(a["label"])
                if wanted:
                    res.enqueue.append(QueueItem(a["url"], "attachment", {
                        "label": a["label"], "case_id": doc.case_id, "parent": fetched.url, "body": body,
                        "meeting_date": meeting_date, "item_title": doc.item_title, "reason": why}, priority=self.prio("attachment", meeting_date)))
        if self.follow_history:
            for h in p["history"]:
                if not h["url"] or h["url"] == fetched.url or not ITEM_PATH.match(urlsplit(h["url"]).path):
                    continue
                year = int(h["date"][:4]) if h.get("date") else None
                covered = self._key(h["body"]) in self.body_names and year in self.years
                if not covered:
                    res.enqueue.append(QueueItem(h["url"], "item", {
                        "body": h["body"], "meeting": h["meeting"], "meeting_date": h["date"],
                        "case_id": doc.case_id, "from_history": True}, priority=self.prio("history", h.get("date"))))
        return res

    # --- attachment --------------------------------------------------------------

    def handle_attachment(self, item, meta, fetched):
        label = re.sub(r"^\s*\d+\.\s*", "", meta.get("label") or "").strip()
        if fetched.raw[:5] == b"%PDF-" or "pdf" in (fetched.content_type or "").lower():
            pages = fetch.pdf_pages(fetched.raw)
            text = "\n".join(f"[page {i + 1}]\n{c}" for i, c in enumerate(pages))
            # No text layer (scan): leave text empty so read.py keeps the raw bytes path (OCR / needs_ocr).
            if len(re.sub(r"\s|\[page \d+\]", "", text)) < 40:
                text = None
        else:
            text, _ = fetch.parse(fetched.url, fetched.content_type, fetched.raw)
        hay = label.casefold()
        if re.search(r"investointiohjelm|investointisuunnitelm|investeringsprogram", hay):
            doc_type = "investment_programme"
        elif re.search(r"talousarvi|taloussuunnitelm|budget", hay):
            doc_type = "budget"
        else:
            doc_type = "attachment"
        doc = Document(
            url=fetched.url, doc_type=doc_type, org=self.org, raw=fetched.raw, content_type=fetched.content_type,
            title=label or None, body=meta.get("body"), published_at=meta.get("meeting_date"),
            meeting_date=meta.get("meeting_date"), case_id=meta.get("case_id"), item_title=None,
            text=text, attachment_of_url=meta.get("parent") or item.get("parent_url"))
        return HandleResult(documents=[doc], note=f"{doc_type}: {label[:60]}")
