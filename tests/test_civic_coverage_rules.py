"""Civic coverage rules (Session 45 civic coverage fix; Session 47 fixes).

Origin: the child LVF answered addresses in cities outside its area because a
blank A3 on a road side was read as a wildcard. Session 45 rules, spec §3.3:

- A3 has three forms. Stored "*" (county-wide) matches any submitted A3;
  stored None / "" means "no incorporated municipality" (STA-004.2
  §3.1.5.7-3.1.5.8) and matches only an absent or empty submitted A3; any
  other value matches only itself (case-insensitive). Same rule in the own
  coverage lookup and the child-coverage lookup.
- County-wide claim: a blank-A3 road side with a real range inside a boundary
  adds the (country, A1, A2, "*") tuple as well as the exact tuple.
- A side with Parity "Z" or a 0-0 range (STA-006.3 §5.76/5.77) adds no
  coverage. Valid = N sides still count (STA-006.3 §5.118).
- A tuple claimed by several boundaries goes to the boundary with the most
  supporting sides; a tie goes to the lowest NGUID.
- LoST-Sync: own "no A3" is sent as an empty <A3/>; on parse a missing A3 is
  stored as "*", an empty one as "".

Session 47:
- lookup_civic_coverage: entries tied at the best specificity are all in
  coverage, so a tie returns the lowest NGUID instead of None (None made
  _check_ooc_admin escalate an in-coverage address and made assemble() fall
  back to the default mapping).
- planned:revalidateAfter is an xs:dateTime in UTC with "Z".

No network, no GPKG: module state is replaced with in-memory records.
"""

from __future__ import annotations

import datetime

import pytest
from lxml import etree
from shapely.geometry import LineString, Polygon

from src import runtime_state
from src.federation import coverage as fed_coverage
from src.federation import sync as fed_sync
from src.gis import provisioning as gis_provisioning
from src.lost.wire import lost_xml
from src.lost.wire.response_xml import _serialize_find_service_response
from src.validation.models import (
    CivicCoverageEntry,
    LocationValidation,
    LocationValidationResponse,
    MappingElement,
    RCLRecord,
    ServiceBoundary,
)

NOW = datetime.datetime(2026, 12, 20, tzinfo=datetime.timezone.utc)
SOS = "urn:service:sos"

# Two adjacent boundaries, each 0.01 degree square; RCLs sit well inside.
WEST = Polygon([(-100.80, 46.80), (-100.79, 46.80), (-100.79, 46.81), (-100.80, 46.81)])
EAST = Polygon([(-100.79, 46.80), (-100.78, 46.80), (-100.78, 46.81), (-100.79, 46.81)])


def boundary(nguid: str, geom=WEST) -> ServiceBoundary:
    return ServiceBoundary(service_urn=SOS, nguid=nguid, geometry=geom)


def rcl(nguid: str, x: float, *, a3: str | None = None,
        parity_l="B", from_l=1, to_l=99,
        parity_r="B", from_r=2, to_r=98,
        valid="Y") -> RCLRecord:
    """A short north-south road at longitude x, both sides in the same admin area."""
    return RCLRecord(
        country_l="US", country_r="US", a1_l="ND", a1_r="ND",
        a2_l="Burleigh County", a2_r="Burleigh County",
        a3_l=a3, a3_r=a3,
        st_name="Test", st_postyp="Road",
        fromaddr_l=from_l, toaddr_l=to_l, parity_l=parity_l,
        fromaddr_r=from_r, toaddr_r=to_r, parity_r=parity_r,
        valid_l=valid, valid_r=valid,
        geometry=LineString([(x, 46.802), (x, 46.808)]),
        nguid=nguid,
    )


def entry(a3, nguid: str, a4=None, a5=None, a2="Burleigh County") -> CivicCoverageEntry:
    return CivicCoverageEntry(country="US", a1="ND", a2=a2, a3=a3, a4=a4, a5=a5,
                              boundary=boundary(nguid))


def derive(monkeypatch, rcls, boundaries) -> list[CivicCoverageEntry]:
    monkeypatch.setattr(gis_provisioning, "_rcl", rcls)
    monkeypatch.setattr(gis_provisioning, "_boundaries", boundaries)
    monkeypatch.setattr(gis_provisioning, "_civic_coverage", [])
    gis_provisioning._derive_civic_coverage(NOW)
    return gis_provisioning._civic_coverage


def tuples(entries) -> set:
    return {(e.a2, e.a3, e.a4, e.a5) for e in entries}


def lookup(a3=None, a4=None, a5=None, a2="Burleigh County"):
    return gis_provisioning.lookup_civic_coverage("US", "ND", a2, a3, a4, a5)


# ---------------------------------------------------------------------------
# Own coverage lookup — three A3 forms
# ---------------------------------------------------------------------------

def test_a3_none_matches_only_absent_or_empty(monkeypatch):
    monkeypatch.setattr(gis_provisioning, "_civic_coverage", [entry(None, "{NOCITY}")])
    assert lookup(None).boundary.nguid == "{NOCITY}"
    assert lookup("").boundary.nguid == "{NOCITY}"
    assert lookup("Bismarck") is None


def test_a3_star_matches_any_a3(monkeypatch):
    monkeypatch.setattr(gis_provisioning, "_civic_coverage", [entry("*", "{COUNTY}")])
    for a3 in (None, "", "Bismarck", "NoSuchCity"):
        assert lookup(a3).boundary.nguid == "{COUNTY}"
    assert lookup("Minot", a2="Ward County") is None


def test_a3_exact_matches_only_itself_and_beats_star(monkeypatch):
    monkeypatch.setattr(gis_provisioning, "_civic_coverage",
                        [entry("*", "{COUNTY}"), entry("Bismarck", "{CITY}")])
    assert lookup("BISMARCK").boundary.nguid == "{CITY}"   # case-insensitive, more specific
    assert lookup("Lincoln").boundary.nguid == "{COUNTY}"
    monkeypatch.setattr(gis_provisioning, "_civic_coverage", [entry("Bismarck", "{CITY}")])
    assert lookup("Lincoln") is None
    assert lookup(None) is None


# ---------------------------------------------------------------------------
# Own coverage lookup — ties (Session 47)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("order", [("{B}", "{A}"), ("{A}", "{B}")])
def test_tie_goes_to_lowest_nguid(monkeypatch, order):
    monkeypatch.setattr(gis_provisioning, "_civic_coverage",
                        [entry("Bismarck", n) for n in order])
    result = lookup("Bismarck")
    assert result is not None
    assert result.boundary.nguid == "{A}"


def test_tie_at_a4_a5_level_stays_in_coverage(monkeypatch):
    # (A3, A4) and (A3, A5) both specificity 2 for an address carrying A4 and A5.
    monkeypatch.setattr(gis_provisioning, "_civic_coverage", [
        entry("Bismarck", "{Z}", a4="X"),
        entry("Bismarck", "{Y}", a5="Y5"),
    ])
    result = lookup("Bismarck", a4="X", a5="Y5")
    assert result is not None
    assert result.boundary.nguid == "{Y}"


# ---------------------------------------------------------------------------
# Child coverage lookup — same three A3 forms
# ---------------------------------------------------------------------------

def child(a3) -> dict:
    t = {"country": "US", "a1": "ND", "a2": "Burleigh County", "a4": "*", "a5": "*"}
    if a3 is not ...:
        t["a3"] = a3
    return {"source": "lvf-child.example.com", "source_id": "{c}", "profile": "civic",
            "service": SOS, "civic_addresses": [t], "lost_server": "lvf-child.example.com"}


@pytest.mark.parametrize("stored, submitted, matches", [
    ("*",        "Bismarck", True),
    ("*",        None,       True),
    (None,       "Bismarck", True),    # None stored = wildcard in the child store
    ("",         None,       True),
    ("",         "",         True),
    ("",         "Bismarck", False),
    ("Bismarck", "bismarck", True),
    ("Bismarck", "Lincoln",  False),
    ("Bismarck", None,       False),
])
def test_child_lookup_a3_forms(monkeypatch, stored, submitted, matches):
    monkeypatch.setattr(fed_coverage, "_child_coverage", [child(stored)])
    got = fed_coverage._lookup_child_coverage_scored("US", "ND", "Burleigh County", submitted)
    assert (got is not None) == matches


# ---------------------------------------------------------------------------
# Coverage derivation from RCL sides
# ---------------------------------------------------------------------------

def test_blank_a3_side_adds_exact_and_county_wide_tuples(monkeypatch):
    got = derive(monkeypatch, [rcl("R1", -100.795)], [boundary("{W}")])
    assert tuples(got) == {("Burleigh County", None, None, None),
                           ("Burleigh County", "*", None, None)}


def test_named_a3_side_adds_no_county_wide_tuple(monkeypatch):
    got = derive(monkeypatch, [rcl("R1", -100.795, a3="Bismarck")], [boundary("{W}")])
    assert tuples(got) == {("Burleigh County", "Bismarck", None, None)}


@pytest.mark.parametrize("sides", [
    dict(parity_l="Z", parity_r="Z"),                                  # Parity Z
    dict(from_l=0, to_l=0, from_r=0, to_r=0),                          # 0-0, any parity
    dict(parity_l="Z", from_r=0, to_r=0),                              # one of each
])
def test_zero_range_sides_add_no_coverage(monkeypatch, sides):
    got = derive(monkeypatch, [rcl("R1", -100.795, **sides)], [boundary("{W}")])
    assert got == []


def test_one_real_side_is_enough(monkeypatch):
    got = derive(monkeypatch, [rcl("R1", -100.795, parity_l="Z", a3="Bismarck")],
                 [boundary("{W}")])
    assert tuples(got) == {("Burleigh County", "Bismarck", None, None)}


def test_valid_n_sides_still_count(monkeypatch):
    got = derive(monkeypatch, [rcl("R1", -100.795, a3="Bismarck", valid="N")],
                 [boundary("{W}")])
    assert tuples(got) == {("Burleigh County", "Bismarck", None, None)}


def test_tuple_goes_to_boundary_with_most_sides(monkeypatch):
    # Same tuple: two roads (4 sides) in EAST, one road (2 sides) in WEST.
    got = derive(monkeypatch,
                 [rcl("R1", -100.795, a3="Bismarck"),
                  rcl("R2", -100.785, a3="Bismarck"),
                  rcl("R3", -100.784, a3="Bismarck")],
                 [boundary("{A-WEST}", WEST), boundary("{B-EAST}", EAST)])
    assert len(got) == 1
    assert got[0].boundary.nguid == "{B-EAST}"


def test_side_count_tie_goes_to_lowest_nguid(monkeypatch):
    got = derive(monkeypatch,
                 [rcl("R1", -100.795, a3="Bismarck"), rcl("R2", -100.785, a3="Bismarck")],
                 [boundary("{B-WEST}", WEST), boundary("{A-EAST}", EAST)])
    assert len(got) == 1
    assert got[0].boundary.nguid == "{A-EAST}"


# ---------------------------------------------------------------------------
# LoST-Sync: <A3/> on the wire
# ---------------------------------------------------------------------------

def test_sync_a3_round_trip(monkeypatch):
    monkeypatch.setenv("LVF_SYNC_SOURCE_ID_CIVIC", "{own-civic}")
    monkeypatch.setattr(runtime_state, "_server_uri", "lvf-child.example.com")
    monkeypatch.setattr(gis_provisioning, "_civic_coverage", [
        entry(None, "{N}"), entry("*", "{S}"), entry("Bismarck", "{B}"),
    ])
    xml = fed_sync._build_civic_coverage_mapping_xml()
    mapping_el = etree.fromstring(xml)

    a3_els = [ca.find(f"{{{lost_xml._NS_CA}}}A3")
              for ca in mapping_el.iter(f"{{{lost_xml._NS_CA}}}civicAddress")]
    wire = sorted("missing" if el is None else (el.text or "") for el in a3_els)
    assert wire == ["", "Bismarck", "missing"]

    parsed = fed_sync._parse_sync_mapping(mapping_el)
    assert sorted(t["a3"] for t in parsed["civic_addresses"]) == ["", "*", "Bismarck"]


# ---------------------------------------------------------------------------
# planned:revalidateAfter format (Session 47)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw, expected", [
    ("2198-12-31T00:00:00+00:00", "2198-12-31T00:00:00Z"),
    ("2027-03-01T06:00:00-06:00", "2027-03-01T12:00:00Z"),
    (None,                        "NO-EXPIRATION"),
    ("NO-EXPIRATION",             "NO-EXPIRATION"),
])
def test_revalidate_after_is_xs_datetime_z(raw, expected):
    resp = LocationValidationResponse(
        mapping=[MappingElement(service_urn=SOS, expires="NO-EXPIRATION")],
        location_validation=LocationValidation(valid=["ca:country"]),
        revalidate_after=raw,
    )
    root = _serialize_find_service_response(resp)
    el = root.find(f".//{{{lost_xml._NS_PLANNED}}}revalidateAfter")
    assert el is not None
    assert el.text == expected
