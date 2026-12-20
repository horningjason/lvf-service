"""
Regression-test helper for federation cases (spec §3.7.3, §3.7.4).

Shared by tests/regression/seed.py and tests/regression/runner.py. A test whose
ID has a fixture file ``tests/regression/fixtures/<ID>.json`` runs with:

  - ``child_coverage``: the child coverage store replaced by these entries for
    the duration of the test (the node's own GIS stays loaded, so this
    exercises a GIS-holding node with child coverage);
  - ``peers``: a fixed name -> base-URL table standing in for U-NAPTR, and a
    stub peer per name that answers POSTs to ``<url>/lost``. The stub copies
    the request's <path>/<via> list and appends its own name, as a real
    authoritative LVF does (RFC 5222 §6), so the golden's path proves the
    request carried this node's <via> and reached that peer. A POST to any
    other URL returns <serverError>, so a wrong destination fails the test.

``$SERVER_URI$`` anywhere in the fixture is replaced by this node's
LVF_SERVER_URI (goldens are environment-local; see tests/regression/README.md).

Fixture schema:
  {
    "description": "...",
    "child_coverage": [ <coverage store entry>, ... ],
    "peers": { "<server name>": { "url": "https://host:port",
                                   "reply": "<LoST XML the peer returns>" } }
  }
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path

from lxml import etree

FIXTURE_DIR = Path(__file__).parent / "fixtures"
_NS_LOST = "urn:ietf:params:xml:ns:lost1"


def fixture_for(name: str | None) -> dict | None:
    if not name:
        return None
    path = FIXTURE_DIR / f"{name}.json"
    if not path.exists():
        return None
    from src import runtime_state
    text = path.read_text(encoding="utf-8").replace("$SERVER_URI$", runtime_state._server_uri)
    return json.loads(text)


def _peer_reply(peer_name: str, template: str, request_body: bytes) -> bytes:
    reply = etree.fromstring(template.encode())
    if reply.tag in (f"{{{_NS_LOST}}}redirect", f"{{{_NS_LOST}}}errors"):
        return etree.tostring(reply, xml_declaration=True, encoding="UTF-8")
    try:
        req = etree.fromstring(request_body)
        vias = [v.get("source", "") for v in req.iter(f"{{{_NS_LOST}}}via")]
    except Exception:
        vias = []
    old = reply.find(f"{{{_NS_LOST}}}path")
    if old is not None:
        reply.remove(old)
    path_el = etree.Element(f"{{{_NS_LOST}}}path")
    for v in vias + [peer_name]:
        etree.SubElement(path_el, f"{{{_NS_LOST}}}via").set("source", v)
    # RFC 5222 response order: <path> precedes <locationUsed>.
    lu = reply.find(f"{{{_NS_LOST}}}locationUsed")
    if lu is not None:
        lu.addprevious(path_el)
    else:
        reply.append(path_el)
    return etree.tostring(reply, xml_declaration=True, encoding="UTF-8")


class _Resp:
    def __init__(self, content: bytes, status_code: int = 200):
        self.content = content
        self.status_code = status_code


def _answer(peers: dict, url: str, body: bytes) -> _Resp:
    for name, peer in peers.items():
        if url == peer["url"].rstrip("/") + "/lost":
            return _Resp(_peer_reply(name, peer["reply"], body))
    err = (
        f'<errors xmlns="{_NS_LOST}" source="regression-stub">'
        f'<serverError message="unexpected destination {url}"/></errors>'
    )
    return _Resp(err.encode())


@contextlib.contextmanager
def applied(name: str | None):
    """Apply the test's federation fixture, if it has one; restore afterwards."""
    fx = fixture_for(name)
    if fx is None:
        yield
        return

    from src.federation import coverage as fed_coverage
    from src.federation import recursion as fed_recursion

    peers = fx.get("peers", {})
    table = {n: p["url"].rstrip("/") for n, p in peers.items()}

    class _Client:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, url, content=b"", headers=None):
            return _answer(peers, url, content)

    class _AsyncClient(_Client):
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, content=b"", headers=None):
            return _answer(peers, url, content)

    saved = (
        fed_coverage._child_coverage,
        fed_recursion._resolve_lost_url,
        fed_recursion.httpx.Client,
        fed_recursion.httpx.AsyncClient,
    )
    real_resolve = fed_recursion._resolve_lost_url
    fed_coverage._child_coverage = list(fx.get("child_coverage", []))
    fed_recursion._resolve_lost_url = lambda n: table.get(n) or real_resolve(n)
    fed_recursion.httpx.Client = _Client
    fed_recursion.httpx.AsyncClient = _AsyncClient
    try:
        yield
    finally:
        (
            fed_coverage._child_coverage,
            fed_recursion._resolve_lost_url,
            fed_recursion.httpx.Client,
            fed_recursion.httpx.AsyncClient,
        ) = saved
