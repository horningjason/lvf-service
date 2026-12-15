"""
Planned change poll interface (spec §3.12; draft-ietf-ecrit-lost-planned-changes-18).

Derives planned-change ChangeSets from the provisioned SSAP and RCL layers and
serves the three poll-interface operations as pure functions returning
``(status_code, xml_bytes)``. ``src/server.py`` owns the HTTP wiring.

Derivation (§3.12.2–3.12.3)
    Every SSAP/RCL record with a non-null, parseable ``Expire`` is a source
    record; its Expire becomes the ChangeSet's ``changeSetEffective`` (the
    moment the location stops being valid). Records with only ``Effective``
    produce nothing. SSAP records yield one partial location (country through
    ca:HNS); RCL records yield a Left and a Right partial location (country
    through cae:POM), collapsed to one when identical. ChangeSets with the same
    effective time and the same elements are merged; the merged ChangeSet takes
    the latest ``DateUpdate`` of its sources.

Ordering and identifiers (§3.12.4)
    Order key = (DateUpdate as UTC ISO-8601 "Z" string, content hash), where the
    content hash is the first 16 hex characters of a SHA-256 over
    changeSetEffective and the elements. A null or unparseable DateUpdate sorts
    as 1970-01-01T00:00:00Z. ``changeSetId`` is the unpadded base64url encoding
    of ``"<date>|<hash>"``, so a client's last-seen ID encodes its position in
    the ordering and ``poll`` can return only what follows it.

The derived list is memoized against ``gis_provisioning._gis_last_loaded`` and
recomputed after each GIS (re)load.
"""

from __future__ import annotations

import base64
import binascii
import datetime
import hashlib
import logging
import threading
from dataclasses import dataclass
from typing import Any, Iterable, Optional

from lxml import etree

from src.gis import provisioning as gis_provisioning
from src.gis.records import SSAP_ATTR
from src.lost.wire.lost_xml import _NS_CA, _NS_CAE, _NS_CDX1, _NS_CDX2, _NS_PLANNED
from src.validation.models import ELEMENT_HIERARCHY

log = logging.getLogger(__name__)

_UTC = datetime.timezone.utc
_EPOCH_ISO = "1970-01-01T00:00:00Z"

_PREFIX_NS: dict[str, str] = {
    "ca":   _NS_CA,
    "cae":  _NS_CAE,
    "cdx1": _NS_CDX1,
    "cdx2": _NS_CDX2,
}

# ELEMENT_HIERARCHY slices (§3.12.3): SSAP = country..ca:HNS, RCL = country..cae:POM
_SSAP_FIELDS = ELEMENT_HIERARCHY[0:17]
_RCL_FIELDS = ELEMENT_HIERARCHY[0:14]
_ADMIN_FIELDS = frozenset({"country", "a1", "a2", "a3", "a4", "a5"})

# (namespace URI, local element name, value)
Element = tuple[str, str, str]
OrderKey = tuple[str, str]


@dataclass(frozen=True)
class ChangeSet:
    change_set_id: str
    order_key: OrderKey
    effective: datetime.datetime
    elements: tuple[Element, ...]


# ---------------------------------------------------------------------------
# Datetime helpers
# ---------------------------------------------------------------------------

def _parse_dt(value: Any) -> Optional[datetime.datetime]:
    """Parse an ISO-8601 string; naive values are UTC. None if absent/unparseable."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        dt = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_UTC)
    return dt


def _to_iso_z(dt: datetime.datetime) -> str:
    return dt.astimezone(_UTC).isoformat().replace("+00:00", "Z")


def _key_for_compare(key: OrderKey) -> tuple[datetime.datetime, str]:
    """Order keys compare by instant, not by string (ISO strings vary in width)."""
    dt = _parse_dt(key[0].replace("Z", "+00:00"))
    if dt is None:  # cannot happen for keys built or decoded here
        dt = datetime.datetime(1970, 1, 1, tzinfo=_UTC)
    return (dt, key[1])


# ---------------------------------------------------------------------------
# Identifiers
# ---------------------------------------------------------------------------

def _content_hash(effective: datetime.datetime, elements: tuple[Element, ...]) -> str:
    h = hashlib.sha256()
    h.update(_to_iso_z(effective).encode("utf-8"))
    for ns, name, value in elements:
        h.update(b"\x1e")
        h.update("\x1f".join((ns, name, value)).encode("utf-8"))
    return h.hexdigest()[:16]


def encode_id(key: OrderKey) -> str:
    raw = f"{key[0]}|{key[1]}".encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def decode_id(change_set_id: Optional[str]) -> Optional[OrderKey]:
    """Return the order key encoded in ``change_set_id``, or None if it cannot decode."""
    if not change_set_id:
        return None
    text = change_set_id.strip()
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
        decoded = raw.decode("utf-8")
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return None
    date_iso, sep, content_hash = decoded.rpartition("|")
    if not sep or len(content_hash) != 16:
        return None
    try:
        int(content_hash, 16)
    except ValueError:
        return None
    if not date_iso.endswith("Z") or _parse_dt(date_iso[:-1] + "+00:00") is None:
        return None
    return (date_iso, content_hash)


# ---------------------------------------------------------------------------
# Derivation
# ---------------------------------------------------------------------------

def _element(info: Any, value: Any) -> Optional[Element]:
    if value is None:
        return None
    text = str(value)
    if not text.strip():
        return None
    prefix, _, local = info.pidf_lo.partition(":")
    return (_PREFIX_NS[prefix], local, text)


def _ssap_elements(rec: Any) -> tuple[Element, ...]:
    out: list[Element] = []
    for info in _SSAP_FIELDS:
        field = info.civic_address_field
        if field == "hno":
            value = rec.add_number
        else:
            value = getattr(rec, SSAP_ATTR[field], None)
        el = _element(info, value)
        if el is not None:
            out.append(el)
    return tuple(out)


def _rcl_elements(rec: Any, side: str) -> tuple[Element, ...]:
    out: list[Element] = []
    for info in _RCL_FIELDS:
        field = info.civic_address_field
        if field in _ADMIN_FIELDS:
            value = getattr(rec, f"{field}_{side}", None)
        else:
            value = getattr(rec, SSAP_ATTR[field], None)
        el = _element(info, value)
        if el is not None:
            out.append(el)
    return tuple(out)


def _derive(ssap: Iterable[Any], rcl: Iterable[Any]) -> tuple[list[ChangeSet], int, int, int]:
    """Return (sorted ChangeSets, bad_expire_count, bad_date_update_count, source_count)."""
    # dedup key -> latest parsed DateUpdate (None if no source had one)
    merged: dict[tuple[datetime.datetime, tuple[Element, ...]], Optional[datetime.datetime]] = {}
    bad_expire = 0
    bad_date_update = 0
    sources = 0

    def add(rec: Any, location_sets: list[tuple[Element, ...]]) -> None:
        nonlocal bad_expire, bad_date_update, sources
        if rec.expire is None or not str(rec.expire).strip():
            return
        effective = _parse_dt(rec.expire)
        if effective is None:
            bad_expire += 1
            return
        sources += 1
        date_update = _parse_dt(getattr(rec, "date_update", None))
        if date_update is None:
            bad_date_update += 1
        for elements in location_sets:
            key = (effective, elements)
            if key not in merged:
                merged[key] = date_update
            elif date_update is not None:
                prev = merged[key]
                if prev is None or date_update > prev:
                    merged[key] = date_update

    for rec in ssap:
        if rec.expire is None:
            continue
        add(rec, [_ssap_elements(rec)])

    for rec in rcl:
        if rec.expire is None:
            continue
        left = _rcl_elements(rec, "l")
        right = _rcl_elements(rec, "r")
        add(rec, [left] if left == right else [left, right])

    change_sets: list[ChangeSet] = []
    for (effective, elements), date_update in merged.items():
        date_iso = _to_iso_z(date_update) if date_update is not None else _EPOCH_ISO
        order_key = (date_iso, _content_hash(effective, elements))
        change_sets.append(ChangeSet(
            change_set_id=encode_id(order_key),
            order_key=order_key,
            effective=effective,
            elements=elements,
        ))
    change_sets.sort(key=lambda cs: _key_for_compare(cs.order_key))
    return change_sets, bad_expire, bad_date_update, sources


# ---------------------------------------------------------------------------
# Memoization
# ---------------------------------------------------------------------------

_UNSET = object()
_lock = threading.Lock()
_memo_stamp: Any = _UNSET
_memo_list: list[ChangeSet] = []
_memo_by_id: dict[str, ChangeSet] = {}


def _change_sets() -> tuple[list[ChangeSet], dict[str, ChangeSet]]:
    global _memo_stamp, _memo_list, _memo_by_id
    stamp = gis_provisioning._gis_last_loaded
    with _lock:
        if _memo_stamp is _UNSET or stamp != _memo_stamp:
            ssap = gis_provisioning._ssap
            rcl = gis_provisioning._rcl
            change_sets, bad_expire, bad_date_update, sources = _derive(ssap, rcl)
            _memo_list = change_sets
            _memo_by_id = {cs.change_set_id: cs for cs in change_sets}
            _memo_stamp = stamp
            log.info(
                "Planned change: derived %d ChangeSet(s) from %d source record(s) (spec §3.12)",
                len(change_sets), sources,
            )
            if bad_expire:
                log.warning(
                    "Planned change: skipped %d record(s) with an unparseable Expire",
                    bad_expire,
                )
            if bad_date_update:
                log.warning(
                    "Planned change: %d source record(s) had a null or unparseable "
                    "DateUpdate; ordered as %s",
                    bad_date_update, _EPOCH_ISO,
                )
        return _memo_list, _memo_by_id


# ---------------------------------------------------------------------------
# XML (§3.12.6)
# ---------------------------------------------------------------------------

def _q(local: str) -> str:
    return f"{{{_NS_PLANNED}}}{local}"


def _serialize(root: etree._Element) -> bytes:
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8")


def _sub(parent: etree._Element, local: str, text: str) -> etree._Element:
    el = etree.SubElement(parent, _q(local))
    el.text = text
    return el


def _id_list_xml(ids: Iterable[str]) -> bytes:
    root = etree.Element(_q("PlannedChangeIdList"), nsmap={None: _NS_PLANNED})
    for cid in ids:
        _sub(root, "changeSetId", cid)
    return _serialize(root)


def _change_set_xml(cs: ChangeSet) -> bytes:
    root = etree.Element(_q("ChangeSet"), nsmap={None: _NS_PLANNED})
    _sub(root, "changeSetId", cs.change_set_id)
    _sub(root, "changeSetEffective", _to_iso_z(cs.effective))
    plist = etree.SubElement(root, _q("partialLocationList"))
    for ns, name, value in cs.elements:
        le = etree.SubElement(plist, _q("locationElement"))
        _sub(le, "namespace", ns)
        _sub(le, "caType", name)
        _sub(le, "value", value)
    return _serialize(root)


# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------

def versions() -> tuple[int, bytes]:
    root = etree.Element(_q("VersionsArray"), nsmap={None: _NS_PLANNED})
    ver = etree.SubElement(root, _q("versions"))
    _sub(ver, "major", "1")
    _sub(ver, "minor", "0")
    return 200, _serialize(root)


def poll(change_set_id: Optional[str]) -> tuple[int, bytes]:
    if gis_provisioning.is_reloading():
        return 503, b""
    change_sets, _ = _change_sets()
    after = decode_id(change_set_id)
    if after is None:
        ids = [cs.change_set_id for cs in change_sets]
    else:
        threshold = _key_for_compare(after)
        ids = [cs.change_set_id for cs in change_sets
               if _key_for_compare(cs.order_key) > threshold]
    return 200, _id_list_xml(ids)


def get_change_set(change_set_id: Optional[str]) -> tuple[int, bytes]:
    if gis_provisioning.is_reloading():
        return 503, b""
    if not change_set_id or not change_set_id.strip():
        return 400, b""
    _, by_id = _change_sets()
    cs = by_id.get(change_set_id.strip())
    if cs is None:
        return 404, b""
    return 200, _change_set_xml(cs)
