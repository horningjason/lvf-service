"""Session 45: RFC 5222 <mapping> conformance, ServiceNum normalization, and
SSAP/RCL conflict detection (spec §6.1).

- normalize_service_number: the four statuses (RFC 5222 <serviceNumber>
  pattern [0-9*#]+; STA-006.3 §5.100).
- _mapping_element: expires/lastUpdated are emitted as xs:dateTime (GIS loads
  them as str(Timestamp), e.g. "2198-12-31 00:00:00+00:00"); serviceNumber is
  normalized or omitted.
- gate2.run: ssap_conflict is set only on an RCL match where SSAP stopped at an
  element RCL validated and exactly one SSAP point matches everything else.
"""

from __future__ import annotations

import datetime

import pytest
from lxml import etree

from src.lost.wire import lost_xml
from src.lost.wire.response_xml import _mapping_element, _xs_datetime
from src.utils import normalize_service_number
from src.validation import gate2
from src.validation.models import CivicAddress, MappingElement, RCLRecord, SSAPRecord

_NS = lost_xml._NS_LOST


# ---------------------------------------------------------------------------
# normalize_service_number
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw, expected", [
    ("911",             ("911", "ok")),
    ("*911#",           ("*911#", "ok")),
    ("9-1-1",           ("911", "normalized")),
    ("701-642-7777",    ("7016427777", "normalized")),
    ("(701) 642.7777",  ("7016427777", "normalized")),
    ("N/A",             (None, "unusable")),
    ("911 ext 2",       (None, "unusable")),
    ("",                (None, "absent")),
    (None,              (None, "absent")),
])
def test_normalize_service_number(raw, expected):
    assert normalize_service_number(raw) == expected


# ---------------------------------------------------------------------------
# <mapping> serialization
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw, expected", [
    ("2198-12-31 00:00:00+00:00", "2198-12-31T00:00:00Z"),
    ("2025-04-17 00:00:00",       "2025-04-17T00:00:00Z"),
    ("2025-04-17T00:00:00Z",      "2025-04-17T00:00:00Z"),
    ("2025-04-17T00:00:00-06:00", "2025-04-17T06:00:00Z"),
    ("2025-04-17T00:00:00.123456+00:00", "2025-04-17T00:00:00Z"),
    ("not a date",                None),
    ("",                          None),
    (None,                        None),
])
def test_xs_datetime(raw, expected):
    assert _xs_datetime(raw) == expected


def _mapping(**overrides) -> etree._Element:
    fields = dict(
        service_urn="urn:service:sos",
        expires="2198-12-31 00:00:00+00:00",
        last_updated="2025-04-17 00:00:00+00:00",
        source="richland.nd.us",
        source_id="{BOUNDARY-1}",
        service_num="701-642-7777",
    )
    fields.update(overrides)
    parent = etree.Element(f"{{{_NS}}}findServiceResponse")
    _mapping_element(parent, MappingElement(**fields))
    return parent.find(f"{{{_NS}}}mapping")


def test_mapping_dates_are_xs_datetime():
    m = _mapping()
    assert m.get("expires") == "2198-12-31T00:00:00Z"
    assert m.get("lastUpdated") == "2025-04-17T00:00:00Z"


def test_mapping_keeps_expiry_tokens():
    assert _mapping(expires="NO-EXPIRATION").get("expires") == "NO-EXPIRATION"
    assert _mapping(expires="NO-CACHE").get("expires") == "NO-CACHE"
    assert _mapping(expires=None).get("expires") == "NO-EXPIRATION"
    assert _mapping(expires="garbage").get("expires") == "NO-EXPIRATION"


def test_mapping_force_no_cache():
    parent = etree.Element(f"{{{_NS}}}findServiceResponse")
    _mapping_element(parent, MappingElement(service_urn="urn:service:sos",
                                            expires="2198-12-31 00:00:00+00:00"),
                     force_no_cache=True)
    assert parent.find(f"{{{_NS}}}mapping").get("expires") == "NO-CACHE"


def test_mapping_service_number_normalized():
    sn = _mapping().find(f"{{{_NS}}}serviceNumber")
    assert sn is not None and sn.text == "7016427777"


def test_mapping_service_number_omitted_when_unusable():
    assert _mapping(service_num="N/A").find(f"{{{_NS}}}serviceNumber") is None
    assert _mapping(service_num=None).find(f"{{{_NS}}}serviceNumber") is None


# ---------------------------------------------------------------------------
# SSAP/RCL conflict detection (1422 Spruce Drive, Wahpeton shape)
# ---------------------------------------------------------------------------

_NOW = datetime.datetime(2026, 12, 17, tzinfo=datetime.timezone.utc)
_BASE = dict(country="US", a1="ND", a2="Richland", a3="Wahpeton", rd="Spruce", sts="Drive")
_ADDR = CivicAddress(**_BASE, a4="UNINCORPORATED", hno="1422")

_POINT = SSAPRecord(country="US", a1="ND", a2="Richland", a3="Wahpeton", a4=None,
                    st_name="Spruce", st_postyp="Drive", add_number=1422, nguid="PT-1")
_OTHER = _POINT.model_copy(update={"add_number": 1500, "nguid": "PT-9"})
_RCL = RCLRecord(
    country_l="US", country_r="US", a1_l="ND", a1_r="ND",
    a2_l="Richland", a2_r="Richland", a3_l="Wahpeton", a3_r="Wahpeton",
    a4_l="UNINCORPORATED", a4_r="UNINCORPORATED",
    st_name="Spruce", st_postyp="Drive",
    fromaddr_l=1400, toaddr_l=1498, parity_l="E",
    fromaddr_r=1401, toaddr_r=1499, parity_r="O",
    nguid="RCL-1",
)


def test_conflict_found_with_exactly_one_point():
    r = gate2.run(_ADDR, [_POINT, _OTHER], [_RCL], _NOW)
    assert (r.layer, r.outcome) == ("RCL", "match")
    c = r.ssap_conflict
    assert c is not None
    assert c.element == "ca:A4"
    assert (c.ssap_record.nguid, c.ssap_value) == ("PT-1", None)
    assert (c.rcl_record.nguid, c.rcl_value) == ("RCL-1", "UNINCORPORATED")


def test_no_conflict_with_two_matching_points():
    twin = _POINT.model_copy(update={"nguid": "PT-2"})
    r = gate2.run(_ADDR, [_POINT, twin, _OTHER], [_RCL], _NOW)
    assert (r.layer, r.outcome) == ("RCL", "match")
    assert r.ssap_conflict is None


def test_no_conflict_with_no_point_at_that_number():
    r = gate2.run(_ADDR, [_OTHER], [_RCL], _NOW)
    assert (r.layer, r.outcome) == ("RCL", "match")
    assert r.ssap_conflict is None


def test_no_conflict_on_ssap_match():
    agrees = _POINT.model_copy(update={"a4": "UNINCORPORATED"})
    r = gate2.run(_ADDR, [agrees], [_RCL], _NOW)
    assert r.layer == "SSAP"
    assert r.ssap_conflict is None


def test_no_conflict_when_rcl_is_also_invalid():
    addr = CivicAddress(**{**_BASE, "rd": "Elm"}, a4="UNINCORPORATED", hno="1422")
    r = gate2.run(addr, [_POINT], [_RCL], _NOW)
    assert r.outcome == "invalid"
    assert r.ssap_conflict is None
