"""Source adapter interface. One adapter per source *system* (not per city).

Adding an organisation = add a config entry (config/sources/*.json) for an existing
adapter, or write one new adapter class for a new kind of portal. The core
(queue, fetching, storage, AI steps) never changes.

Flow (genesis/collect.py drives it):
  1. adapter.seeds(config)               -> QueueItems (e.g. one archive page per body per year)
  2. collector pops pending queue rows by priority, fetches them politely
  3. adapter.handle(item, fetched)        -> HandleResult(documents=[...], enqueue=[...])
  4. collector stores Documents in raw_documents (dedupe on content hash) and
     inserts new QueueItems (INSERT OR IGNORE on url), marks the row done.
"""
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class QueueItem:
    url: str
    kind: str                        # archive | meeting | item | attachment | finance | other
    meta: dict = field(default_factory=dict)
    priority: int = 50               # lower = sooner. Convention: archive 10, meeting 20, item 30, finance 35, attachment 60
    refresh_after_days: Optional[float] = None   # re-fetch after N days (pages that keep changing)


@dataclass
class Fetched:
    url: str                         # final URL after redirects
    content_type: str
    raw: bytes


@dataclass
class Document:
    url: str
    doc_type: str                    # see genesis.signals.DOCUMENT_TYPES
    org: str
    raw: bytes
    content_type: str
    title: Optional[str] = None
    body: Optional[str] = None       # decision-making body / official
    department: Optional[str] = None # administrative unit (toimiala), if known
    published_at: Optional[str] = None
    meeting_date: Optional[str] = None
    case_id: Optional[str] = None    # normalised "HEL 2026-006394"
    item_title: Optional[str] = None
    case_history: list = field(default_factory=list)   # [{"body","meeting","date","url"}]
    text: Optional[str] = None       # adapter may pre-extract clean text (e.g. the decision body of an HTML page)
    attachment_of_url: Optional[str] = None


@dataclass
class HandleResult:
    documents: list = field(default_factory=list)
    enqueue: list = field(default_factory=list)
    note: Optional[str] = None


class Adapter:
    name = "base"
    org = ""
    hosts: set = set()               # https host allowlist for this adapter

    def __init__(self, config: dict):
        self.config = config

    def seeds(self) -> list:
        raise NotImplementedError

    def handle(self, item: dict, fetched: Fetched) -> HandleResult:
        """item = the crawl_queue row as a dict (url, kind, meta (dict), parent_url, ...)."""
        raise NotImplementedError
