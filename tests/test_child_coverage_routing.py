"""Child coverage routing on GIS-holding nodes, server-name redirect targets,
and loop prevention (spec §3.7.3, §3.7.4; decisions D1–D3).

Origin: demo-portal test of 2026-12-20. A valid Bismarck address sent with
recursive="true" to lvf-parent — a root AMS that also holds its own GIS — came
back as a <redirect> from the Forest Guide whose target was
"http://lvf-parent.example.com/lost": the parent itself, written as a URL.
Three defects combined:

  D1  A node with GIS data never consulted its child coverage store, so the
      parent validated Bismarck against its own GIS, found it out of coverage
      and escalated to the Forest Guide instead of forwarding to lvf-child.
  D2  Coverage entries stored a URL ("http://{source}/lost") as the next hop
      and used it verbatim as <redirect target>, which RFC 5222 §13.3 defines
      as an application unique string (a DNS name).
  D3  A redirect pointing back at the recursing server (or at any server
      already in <path>) was passed to the client instead of being reported
      as <loop> (RFC 5222 §6, §13.1).

No network: outbound HTTP is replaced by recording stubs and U-NAPTR
resolution by a fixed mapping.
"""

from __future__ import annotations

import asyncio
import re

import pytest
from lxml import etree

from src import runtime_state
from src.app import lifecycle
from src.federation import coverage as fed_coverage
from src.federation import recursion as fed_recursion
from src.federation import sync as fed_sync
from src.gis import provisioning as gis_provisioning
from src.lost import find_service as fs
from src.lost import list_services_by_location as lsbl
from src.validation.models import CivicCoverageEntry

NS = "urn:ietf:params:xml:ns:lost1"
APP_UNIQUE_STRING = re.compile(r"([a-zA-Z0-9\-]+\.)+[a-zA-Z0-9]+")  # RFC 5222 §15

ME = "lvf-parent.example.com"
CHILD = "lvf-child.example.com"
FG = "lvf-fg.example.com"
CHILD_URL = "https://lvf-child.example.com:8201"

CHILD_ANSWER = (
    b'<?xml version="1.0" encoding="UTF-8"?>'
    b'<findServiceResponse xmlns="urn:ietf:params:xml:ns:lost1">'
    b'<mapping source="lvf-child.example.com" sourceId="{CHILD-MAPPING}" '
    b'lastUpdated="2026-01-01T00:00:00Z" expires="NO-CACHE">'
    b"<service>urn:service:sos</service></mapping>"
    b"<locationValidation><valid>ca:country ca:A1 ca:A2 ca:A3 ca:RD ca:STS ca:HNO</valid>"
    b"</locationValidation>"
    b'<path><via source="lvf-parent.example.com"/><via source="lvf-child.example.com"/></path>'
    b"</findServiceResponse>"
)


def find_service_xml(recursive: bool, path: tuple[str, ...] = ()) -> bytes:
    vias = "".join(f'<via source="{v}"/>' for v in path)
    path_el = f"<path>{vias}</path>" if path else ""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<findService xmlns="{NS}" validateLocation="true" recursive="{str(recursive).lower()}">'
        '<location id="L1" profile="civic">'
        '<civicAddress xmlns="urn:ietf:params:xml:ns:pidf:geopriv10:civicAddr">'
        "<country>US</country><A1>ND</A1><A2>Burleigh County</A2><A3>Bismarck</A3>"
        "<RD>Capitol</RD><STS>Way</STS><HNO>1661</HNO>"
        "</civicAddress></location>"
        "<service>urn:service:sos</service>"
        f"{path_el}</findService>"
    ).encode()


def lsbl_xml(recursive: bool) -> bytes:
    return (
        f'<listServicesByLocation xmlns="{NS}" recursive="{str(recursive).lower()}">'
        '<location id="loc1" profile="civic">'
        '<civicAddress xmlns="urn:ietf:params:xml:ns:pidf:geopriv10:civicAddr">'
        "<country>US</country><A1>ND</A1><A2>Burleigh County</A2><A3>Bismarck</A3>"
        "</civicAddress></location></listServicesByLocation>"
    ).encode()


def redirect_xml(target: str, source: str = FG) -> bytes:
    return (
        f'<redirect xmlns="{NS}" target="{target}" source="{source}" '
        'message="Location is outside this LVF\'s coverage area" xml:lang="en"/>'
    ).encode()


def civic_entry(source: str, source_id: str, addresses: list[dict], lost_server: str = "") -> dict:
    return {
        "source": source,
        "source_id": source_id,
        "last_updated": "2026-01-01T00:00:00Z",
        "expires": "NO-EXPIRATION",
        "service": "urn:service:sos",
        "profile": "civic",
        "civic_addresses": addresses,
        "lost_server": lost_server or source,
    }


def addr(a2: str, a3: str = "*") -> dict:
    return {"country": "US", "a1": "ND", "a2": a2, "a3": a3, "a4": "*", "a5": "*"}


# The parent's own root-AMS provisioning entry claims the whole county
# (lab instances/parent/lvf/ams_civic_coverage.json).
OWN_AMS = civic_entry(ME, "{own-ams}", [addr("Burleigh County"), addr("Cass County")],
                      lost_server="https://lvf-parent.example.com/lost")
CHILD_BISMARCK = civic_entry(CHILD, "{child-civic}", [addr("Burleigh County", "Bismarck")])
CHILD_COUNTY = civic_entry(CHILD, "{child-civic}", [addr("Burleigh County")])


class _NullLoggingClient:
    async def emit(self, event):
        return None


class _Resp:
    def __init__(self, content: bytes, status_code: int = 200):
        self.content = content
        self.status_code = status_code


class _Recorder:
    """Records outbound POSTs; answers each with the configured body."""

    def __init__(self):
        self.calls: list[tuple[str, bytes]] = []
        self.reply = CHILD_ANSWER

    def sync_client(self):
        rec = self

        class _Client:
            def __init__(self, *a, **k):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def post(self, url, content=b"", headers=None):
                rec.calls.append((url, content))
                return _Resp(rec.reply)

        return _Client

    def async_client(self):
        rec = self

        class _AClient:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def post(self, url, content=b"", headers=None):
                rec.calls.append((url, content))
                return _Resp(rec.reply)

        return _AClient


@pytest.fixture
def node(monkeypatch):
    """A GIS-holding root AMS (lvf-parent) with no own coverage of Burleigh,
    outbound HTTP stubbed, U-NAPTR resolved from a fixed table."""
    monkeypatch.setattr(runtime_state, "_server_uri", ME)
    monkeypatch.setattr(runtime_state, "_parent_uri", FG)
    monkeypatch.setattr(runtime_state, "_forest_guide_mode", False)
    monkeypatch.setattr(runtime_state, "logging_client", _NullLoggingClient())
    monkeypatch.setattr(lifecycle, "_routing_only", False)
    monkeypatch.setattr(lifecycle, "_schema", None)
    monkeypatch.setattr(gis_provisioning, "_civic_coverage", [])
    monkeypatch.setattr(fed_coverage, "_child_coverage", [OWN_AMS, CHILD_BISMARCK])

    naptr = {CHILD: CHILD_URL, FG: "https://lvf-fg.example.com:8001", ME: "https://lvf-parent.example.com:8101"}
    monkeypatch.setattr(fed_recursion, "_resolve_lost_url", lambda name: naptr.get(name, name))

    rec = _Recorder()
    monkeypatch.setattr(fed_recursion.httpx, "Client", rec.sync_client())
    monkeypatch.setattr(fed_recursion.httpx, "AsyncClient", rec.async_client())
    return rec


def parse(body: bytes) -> etree._Element:
    return etree.fromstring(body)


def own(a2: str, a3) -> CivicCoverageEntry:
    return CivicCoverageEntry(country="US", a1="ND", a2=a2, a3=a3)


# ===========================================================================
# D1 — child coverage routing on a GIS-holding node (test 5 reproduction)
# ===========================================================================

def test_gis_node_recurses_to_child(node):
    """Test 5: Bismarck, recursive="true", sent to the GIS-holding parent is
    answered by lvf-child — not escalated to the Forest Guide."""
    out = fs.handle_find_service(find_service_xml(recursive=True))

    assert [url for url, _ in node.calls] == [CHILD_URL + "/lost"]
    sent_vias = [v.get("source") for v in parse(node.calls[0][1]).iter(f"{{{NS}}}via")]
    assert sent_vias == [ME]
    root = parse(out)
    assert root.tag == f"{{{NS}}}findServiceResponse"
    assert root.find(f"{{{NS}}}mapping").get("source") == CHILD
    assert [v.get("source") for v in root.iter(f"{{{NS}}}via")] == [ME, CHILD]


def test_gis_node_recurses_to_child_async(node):
    out = asyncio.run(fs.handle_find_service_async(find_service_xml(recursive=True)))
    assert [url for url, _ in node.calls] == [CHILD_URL + "/lost"]
    assert parse(out).find(f"{{{NS}}}mapping").get("source") == CHILD


def test_gis_node_redirects_to_child_server_name(node):
    out = fs.handle_find_service(find_service_xml(recursive=False))

    assert node.calls == []
    root = parse(out)
    assert root.tag == f"{{{NS}}}redirect"
    assert root.get("target") == CHILD
    assert APP_UNIQUE_STRING.fullmatch(root.get("target"))
    assert root.get("source") == ME


def test_own_provisioning_entry_is_never_a_route(node, monkeypatch):
    """Only the node's own AMS entry matches: evaluate locally (never route to
    itself), even though that entry is first in the store and as specific."""
    monkeypatch.setattr(fed_coverage, "_child_coverage", [OWN_AMS])
    assert fs._child_route_fields("US", "ND", "Burleigh County", "Bismarck") is None

    monkeypatch.setattr(fed_coverage, "_child_coverage", [OWN_AMS, CHILD_COUNTY])
    assert fs._child_route_fields("US", "ND", "Burleigh County", "Bismarck") == CHILD


def test_own_coverage_strictly_more_specific_stays_local(node, monkeypatch):
    monkeypatch.setattr(fed_coverage, "_child_coverage", [CHILD_COUNTY])  # specificity 0
    monkeypatch.setattr(gis_provisioning, "_civic_coverage", [own("Burleigh County", "Bismarck")])  # 1
    assert fs._child_route_fields("US", "ND", "Burleigh County", "Bismarck") is None


def test_tie_goes_to_child(node, monkeypatch):
    monkeypatch.setattr(fed_coverage, "_child_coverage", [CHILD_BISMARCK])  # specificity 1
    monkeypatch.setattr(gis_provisioning, "_civic_coverage", [own("Burleigh County", "Bismarck")])  # 1
    assert fs._child_route_fields("US", "ND", "Burleigh County", "Bismarck") == CHILD

    monkeypatch.setattr(fed_coverage, "_child_coverage", [CHILD_COUNTY])  # 0
    monkeypatch.setattr(gis_provisioning, "_civic_coverage", [own("Burleigh County", "*")])  # 0
    assert fs._child_route_fields("US", "ND", "Burleigh County", "Bismarck") == CHILD


def test_child_more_specific_than_own_goes_to_child(node, monkeypatch):
    monkeypatch.setattr(fed_coverage, "_child_coverage", [CHILD_BISMARCK])
    monkeypatch.setattr(gis_provisioning, "_civic_coverage", [own("Burleigh County", "*")])
    assert fs._child_route_fields("US", "ND", "Burleigh County", "Bismarck") == CHILD


def test_no_child_match_falls_through(node):
    assert fs._child_route_fields("US", "ND", "Ward County", "Minot") is None


def test_list_services_by_location_routes_to_child_on_gis_node(node):
    out = asyncio.run(lsbl.handle(lsbl_xml(recursive=False)))
    root = parse(out)
    assert root.tag == f"{{{NS}}}redirect"
    assert root.get("target") == CHILD

    node.reply = b'<listServicesByLocationResponse xmlns="urn:ietf:params:xml:ns:lost1"/>'
    out = asyncio.run(lsbl.handle(lsbl_xml(recursive=True)))
    assert [url for url, _ in node.calls] == [CHILD_URL + "/lost"]
    assert [v.get("source") for v in parse(node.calls[0][1]).iter(f"{{{NS}}}via")] == [ME]
    assert parse(out).tag == f"{{{NS}}}listServicesByLocationResponse"


def test_list_services_by_location_parent_redirect_is_server_name(node, monkeypatch):
    monkeypatch.setattr(fed_coverage, "_child_coverage", [])
    out = asyncio.run(lsbl.handle(lsbl_xml(recursive=False)))
    root = parse(out)
    assert root.tag == f"{{{NS}}}redirect"
    assert root.get("target") == FG


# ===========================================================================
# D2 — next hop is a server name, never a URL
# ===========================================================================

def _mapping(source: str, uri: str = "") -> etree._Element:
    return etree.fromstring(
        f'<mapping xmlns="{NS}" source="{source}" sourceId="{{x}}" lastUpdated="2026-01-01T00:00:00Z" '
        'expires="NO-EXPIRATION"><service>urn:service:sos</service>'
        '<serviceBoundary profile="civic"><civicAddress '
        'xmlns="urn:ietf:params:xml:ns:pidf:geopriv10:civicAddr">'
        "<country>US</country><A1>ND</A1><A2>Burleigh County</A2></civicAddress></serviceBoundary>"
        f"<uri>{uri}</uri></mapping>"
    )


def test_pushed_mapping_next_hop_is_source():
    assert fed_sync._parse_sync_mapping(_mapping(CHILD))["lost_server"] == CHILD


def test_mapping_uri_is_ignored_for_routing():
    parsed = fed_sync._parse_sync_mapping(_mapping(CHILD, uri="https://evil.example.com/lost"))
    assert parsed["lost_server"] == CHILD


def test_pulled_mapping_next_hop_is_configured_child_name():
    """Entries a child forwards from its own children still route via it."""
    parsed = fed_sync._parse_sync_mapping(_mapping("grandchild.example.com"), child_uri_hint=CHILD)
    assert parsed["lost_server"] == CHILD


def test_pull_configured_by_url_falls_back_to_source():
    parsed = fed_sync._parse_sync_mapping(_mapping(CHILD), child_uri_hint="https://10.0.0.5:8201/sync")
    assert parsed["lost_server"] == CHILD


def test_legacy_url_lost_server_is_normalized():
    legacy = civic_entry(ME, "{own}", [addr("Burleigh County")], lost_server="http://lvf-parent.example.com/lost")
    assert fed_coverage.entry_server_name(legacy) == ME
    (fixed,) = fed_coverage._normalize_entries([legacy])
    assert fixed["lost_server"] == ME
    assert legacy["lost_server"] == "http://lvf-parent.example.com/lost"  # input not mutated


def test_forest_guide_redirect_target_is_server_name(node, monkeypatch):
    """The FG half of test 5: its stored entry for the tree root held
    "http://lvf-parent.example.com/lost" (derived from source at push time)."""
    monkeypatch.setattr(runtime_state, "_server_uri", FG)
    monkeypatch.setattr(runtime_state, "_forest_guide_mode", True)
    tree_root = civic_entry(ME, "{own-ams}", [addr("Burleigh County")],
                            lost_server="http://lvf-parent.example.com/lost")
    monkeypatch.setattr(fed_coverage, "_child_coverage", [tree_root])

    root = parse(fs.handle_find_service(find_service_xml(recursive=True)))
    assert root.tag == f"{{{NS}}}redirect"
    assert root.get("target") == ME
    assert node.calls == []


@pytest.mark.parametrize("value,expected", [
    ("lvf-child.example.com", "lvf-child.example.com"),
    ("http://lvf-parent.example.com/lost", "lvf-parent.example.com"),
    ("https://192.168.1.70:8101", "192.168.1.70"),
    ("lvf-fg.example.com/lost", "lvf-fg.example.com"),
    ("", ""),
])
def test_app_unique_string(value, expected):
    assert fed_recursion.app_unique_string(value) == expected


def test_parent_redirect_target_from_url_parent_uri(node, monkeypatch):
    monkeypatch.setattr(runtime_state, "_parent_uri", "https://192.168.1.70:8101")
    assert fs._parent_redirect().target == "192.168.1.70"


def test_ams_file_without_lost_server_is_valid(tmp_path):
    p = tmp_path / "ams_civic_coverage.json"
    entry = civic_entry(ME, "{own}", [{"country": "US", "a1": "ND", "a2": "Burleigh County"}])
    del entry["lost_server"]
    import json
    p.write_text(json.dumps([entry]), encoding="utf-8")
    assert fed_coverage._validate_ams_civic_file(str(p)) is not None


# ===========================================================================
# D3 — loop prevention
# ===========================================================================

def test_redirect_back_to_self_is_loop(node, monkeypatch):
    """The exact test-5 response: during recursion the FG redirects to the
    recursing server itself. Returned as <loop>, never passed through."""
    monkeypatch.setattr(fed_coverage, "_child_coverage", [OWN_AMS])  # parent escalates
    node.reply = redirect_xml("http://lvf-parent.example.com/lost")
    root = parse(fed_recursion._do_recurse_sync(find_service_xml(recursive=True)))
    assert root.tag == f"{{{NS}}}errors"
    assert root[0].tag == f"{{{NS}}}loop"
    assert root.get("source") == ME


def test_redirect_to_server_on_path_is_loop(node):
    node.reply = redirect_xml("client-facing.example.com")
    body = find_service_xml(recursive=True, path=("client-facing.example.com",))
    root = parse(fed_recursion._do_recurse_to_server_sync(body, CHILD))
    assert root[0].tag == f"{{{NS}}}loop"


def test_unrelated_redirect_is_passed_through(node):
    node.reply = redirect_xml("mn-root.example.org")
    root = parse(fed_recursion._do_recurse_sync(find_service_xml(recursive=True)))
    assert root.tag == f"{{{NS}}}redirect"
    assert root.get("target") == "mn-root.example.org"


def test_unrelated_redirect_is_passed_through_async(node):
    node.reply = redirect_xml("mn-root.example.org")
    root = parse(asyncio.run(fed_recursion._do_recurse_async(find_service_xml(recursive=True))))
    assert root.tag == f"{{{NS}}}redirect"


def test_redirect_loop_detected_async(node):
    node.reply = redirect_xml(ME)
    root = parse(asyncio.run(fed_recursion._do_recurse_async(find_service_xml(recursive=True))))
    assert root[0].tag == f"{{{NS}}}loop"


def test_next_server_already_on_path_is_loop_without_calling_it(node):
    """RFC 5222 §13.1: the server was about to visit a server already in <path>."""
    body = find_service_xml(recursive=True, path=(CHILD,))
    out = fs.handle_find_service(body)
    assert node.calls == []
    assert parse(out)[0].tag == f"{{{NS}}}loop"


def test_self_on_path_is_still_loop(node):
    body = find_service_xml(recursive=True, path=(ME,))
    out = fs.handle_find_service(body)
    assert node.calls == []
    assert parse(out)[0].tag == f"{{{NS}}}loop"
