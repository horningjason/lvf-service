"""
RFC 5222 §10 recursive-mode helpers — loop detection, Via header handling,
and the actual recursive POST to a parent or other LoST server.

Moved out of find_service.py so federation logic doesn't live inside the
findService handler file.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional
from urllib.parse import urlsplit

import dns.resolver
import httpx
from lxml import etree

from src.lost.wire import lost_xml
from src.observability import metrics as _metrics
from src import runtime_state
from src.discrepancy.discrepancy_report import (
    file_lost_dr,
    LoSTProblem, LoSTQuery, ProblemSeverity,
)
from src.utils import outbound_ssl_context

log = logging.getLogger(__name__)

_resolved_urls: dict[str, str] = {}  # cache: input URI → resolved base URL


def app_unique_string(value: Optional[str]) -> str:
    """Return the LoST application unique string (DNS name) for `value`.

    RFC 5222 §4 names LoST servers by U-NAPTR application unique string, and
    §13.3 puts exactly that in <redirect target>, never a URL (spec §3.7.4).
    A bare name is returned unchanged. A URL — the development form of
    LVF_PARENT_URI, or a legacy lost_server value — is reduced to its host,
    which is the closest name available; a URL is not resolvable through
    U-NAPTR and so has no conformant name of its own.
    """
    v = (value or "").strip()
    if not v:
        return ""
    if "://" in v:
        return (urlsplit(v).hostname or "").rstrip(".")
    v = v.split("/", 1)[0]
    if v.count(":") == 1:
        v = v.split(":", 1)[0]
    return v.rstrip(".")


def _path_vias(body: bytes) -> list[str]:
    """Return the <via source> values of a request's <path>, in order."""
    try:
        root = etree.fromstring(body, lost_xml._XML_PARSER)
    except Exception:
        return []
    path_el = root.find(f"{{{lost_xml._NS_LOST}}}path")
    if path_el is None:
        return []
    return [v.get("source", "") for v in path_el.findall(f"{{{lost_xml._NS_LOST}}}via")]


def _has_loop(body: bytes) -> bool:
    return any(via == runtime_state._server_uri for via in _path_vias(body))


def _on_path(name: str, body: bytes) -> bool:
    """Is server `name` this node, or already a <via> in the request's <path>?
    DNS names compare case-insensitively."""
    n = app_unique_string(name).lower()
    if not n:
        return False
    visited = {app_unique_string(v).lower() for v in _path_vias(body)}
    visited.add(app_unique_string(runtime_state._server_uri).lower())
    return n in visited


def _loop_error(message: str) -> bytes:
    return _make_errors_xml("loop", message)


def _pre_call_loop(request_body: bytes, target_name: str) -> Optional[bytes]:
    """D3(a), RFC 5222 §13.1: <loop> when this server is already on the path,
    or when the server about to be visited is."""
    if _has_loop(request_body):
        return _loop_error("Request loop detected — this server has already processed this request")
    if target_name and _on_path(target_name, request_body):
        return _loop_error(
            f"Request loop detected — the next server {app_unique_string(target_name)} "
            "is already on the request path"
        )
    return None


def _redirect_loop(request_body: bytes, result: bytes) -> Optional[bytes]:
    """D3(b): a <redirect> returned during recursion whose target is this node
    or any server already on the request path is a loop (RFC 5222 §6, §13.1).
    Any other redirect is passed back unchanged (RFC 5222 §13.3 lets a
    recursing server decline to follow it; this LVF does not follow, §10)."""
    try:
        root = etree.fromstring(result, lost_xml._XML_PARSER)
    except Exception:
        return None
    if root.tag != f"{{{lost_xml._NS_LOST}}}redirect":
        return None
    target = root.get("target", "")
    if not _on_path(target, request_body):
        return None
    log.warning(
        "Recursion: redirect from %s targets %s, which is already on the request path — returning <loop>",
        root.get("source", "?"), target,
    )
    return _loop_error(
        f"Request loop detected — redirect from {root.get('source', 'upstream server')} "
        f"targets {app_unique_string(target)}, which is already on the request path"
    )


def _add_via_to_request(body: bytes) -> bytes:
    try:
        root = etree.fromstring(body, lost_xml._XML_PARSER)
        path_el = root.find(f"{{{lost_xml._NS_LOST}}}path")
        if path_el is None:
            path_el = etree.SubElement(root, f"{{{lost_xml._NS_LOST}}}path")
        via_el = etree.SubElement(path_el, f"{{{lost_xml._NS_LOST}}}via")
        via_el.set("source", runtime_state._server_uri)
        return etree.tostring(root, xml_declaration=True, encoding="UTF-8")
    except Exception:
        return body


def _make_errors_xml(error_type: str, message: str = "") -> bytes:
    # RFC 5222 basicException/message pattern: the human-readable text is a
    # "message" ATTRIBUTE (not element text), and xml:lang is grouped with
    # it — both present together or neither. Mirrors
    # response_xml._serialize_errors.
    root = etree.Element(f"{{{lost_xml._NS_LOST}}}errors", nsmap={None: lost_xml._NS_LOST})
    root.set("source", runtime_state._server_uri)
    err = etree.SubElement(root, f"{{{lost_xml._NS_LOST}}}{error_type}")
    if message:
        err.set("message", message)
        err.set("{http://www.w3.org/XML/1998/namespace}lang", "en")
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True)


def _resolve_lost_url(parent_uri: str) -> str:
    """Return the HTTP base URL for parent_uri, resolving via U-NAPTR if needed.

    Results are cached in _resolved_urls keyed by input, so each DNS lookup
    happens at most once per process lifetime — including for multiple children.
    """
    if parent_uri in _resolved_urls:
        return _resolved_urls[parent_uri]

    if "://" in parent_uri:
        _resolved_urls[parent_uri] = parent_uri.rstrip("/")
        return _resolved_urls[parent_uri]

    try:
        answers = dns.resolver.resolve(parent_uri, "NAPTR")
        candidates = []
        for rr in answers:
            flags   = rr.flags.decode()   if isinstance(rr.flags,   bytes) else rr.flags
            service = rr.service.decode() if isinstance(rr.service, bytes) else rr.service
            regexp  = rr.regexp.decode()  if isinstance(rr.regexp,  bytes) else rr.regexp
            if service in ("LoST:https", "LoST:http") and flags.upper() == "U":
                proto_rank = 0 if service == "LoST:https" else 1
                candidates.append((rr.order, rr.preference, proto_rank, regexp))

        if candidates:
            candidates.sort(key=lambda c: (c[0], c[1], c[2]))
            _, _, _, regexp = candidates[0]
            delim = regexp[0]
            parts = regexp.split(delim)
            if len(parts) >= 3 and parts[2]:
                _resolved_urls[parent_uri] = parts[2].rstrip("/")
                log.info("U-NAPTR resolved %s → %s", parent_uri, _resolved_urls[parent_uri])
                return _resolved_urls[parent_uri]
            log.warning("U-NAPTR record for %s has unparseable regexp %r — falling back to http://", parent_uri, regexp)
        else:
            log.warning("U-NAPTR lookup for %s returned no LoST records — falling back to http://", parent_uri)
    except Exception as exc:
        log.warning("U-NAPTR lookup failed for %s (%s) — falling back to http://", parent_uri, exc)

    _resolved_urls[parent_uri] = f"http://{parent_uri}"
    return _resolved_urls[parent_uri]


def _do_recurse_sync(request_body: bytes) -> bytes:
    return _do_recurse_to_server_sync(request_body, runtime_state._parent_uri)


async def _do_recurse_async(request_body: bytes) -> bytes:
    return await _do_recurse_to_server_async(request_body, runtime_state._parent_uri)


def _server_lost_url(server: str) -> str:
    """The /lost URL of a named LoST server: U-NAPTR resolution of the name
    (a configured URL is used as-is), then /lost appended (§3.10.4)."""
    return _resolve_lost_url(server) + "/lost"


def _do_recurse_to_server_sync(request_body: bytes, server: str) -> bytes:
    """Recurse to a LoST server given by name (or, for a development
    LVF_PARENT_URI, by base URL)."""
    return _do_recurse_to_uri_sync(
        request_body, _server_lost_url(server), target_name=app_unique_string(server),
    )


async def _do_recurse_to_server_async(
    request_body: bytes, server: str, query: LoSTQuery = LoSTQuery.findService,
) -> bytes:
    return await _do_recurse_to_uri_async(
        request_body, _server_lost_url(server),
        target_name=app_unique_string(server), query=query,
    )


def _do_recurse_to_uri_sync(request_body: bytes, validate_uri: str, target_name: Optional[str] = None) -> bytes:
    loop_err = _pre_call_loop(request_body, target_name or app_unique_string(validate_uri))
    if loop_err is not None:
        return loop_err
    modified = _add_via_to_request(request_body)
    _t0 = time.monotonic()
    log.debug("Recursion (sync): POST %s", validate_uri)
    try:
        with httpx.Client(timeout=10.0, verify=outbound_ssl_context()) as client:
            resp = client.post(
                validate_uri,
                content=modified,
                headers={
                    "Content-Type": "application/lost+xml",
                    "Cache-Control": "no-cache",
                },
            )
        elapsed = time.monotonic() - _t0
        _metrics.recursion_duration_seconds.observe(elapsed)
        _metrics.recursion_total.labels(outcome="success").inc()
        log.debug(
            "Recursion (sync): %s responded in %.3fs (status=%d)",
            validate_uri, elapsed, resp.status_code,
        )
        if resp.status_code == 200:
            try:
                result = resp.content
                etree.fromstring(result)
            except Exception:
                return _make_errors_xml("serverError", "Target LVF returned unparseable XML")
            return _redirect_loop(request_body, result) or result
        return _make_errors_xml("serverError", f"Target LVF returned HTTP {resp.status_code}")
    except httpx.TimeoutException:
        elapsed = time.monotonic() - _t0
        _metrics.recursion_duration_seconds.observe(elapsed)
        _metrics.recursion_total.labels(outcome="timeout").inc()
        log.warning("Recursion (sync): %s timed out after %.3fs", validate_uri, elapsed)
        return _make_errors_xml("serverTimeout", "Request to target LVF timed out")
    except Exception as exc:
        elapsed = time.monotonic() - _t0
        _metrics.recursion_duration_seconds.observe(elapsed)
        _metrics.recursion_total.labels(outcome="error").inc()
        log.error(
            "Recursion (sync) to %s failed after %.3fs: %s",
            validate_uri, elapsed, exc,
        )
        return _make_errors_xml("serverError", "An internal error occurred.")


async def _do_recurse_to_uri_async(
    request_body: bytes,
    validate_uri: str,
    target_name: Optional[str] = None,
    query: LoSTQuery = LoSTQuery.findService,
) -> bytes:
    loop_err = _pre_call_loop(request_body, target_name or app_unique_string(validate_uri))
    if loop_err is not None:
        return loop_err
    modified = _add_via_to_request(request_body)
    _t0 = time.monotonic()
    log.debug("Recursion (async): POST %s", validate_uri)
    try:
        async with httpx.AsyncClient(timeout=10.0, verify=outbound_ssl_context()) as client:
            resp = await client.post(
                validate_uri,
                content=modified,
                headers={
                    "Content-Type": "application/lost+xml",
                    "Cache-Control": "no-cache",
                },
            )
        elapsed = time.monotonic() - _t0
        _metrics.recursion_duration_seconds.observe(elapsed)
        _metrics.recursion_total.labels(outcome="success").inc()
        log.debug(
            "Recursion (async): %s responded in %.3fs (status=%d)",
            validate_uri, elapsed, resp.status_code,
        )
        if resp.status_code == 200:
            try:
                result = resp.content
                etree.fromstring(result)
            except Exception:
                err = _make_errors_xml("serverError", "Target LVF returned unparseable XML")
                asyncio.create_task(file_lost_dr(
                    query=query,
                    request_xml=request_body.decode("utf-8", errors="replace"),
                    response_xml=resp.content.decode("utf-8", errors="replace"),
                    problem=LoSTProblem.OtherLoST,
                    severity=ProblemSeverity.Moderate,
                ))
                return err
            return _redirect_loop(request_body, result) or result
        err = _make_errors_xml("serverError", f"Target LVF returned HTTP {resp.status_code}")
        asyncio.create_task(file_lost_dr(
            query=query,
            request_xml=request_body.decode("utf-8", errors="replace"),
            response_xml=f"HTTP {resp.status_code}",
            problem=LoSTProblem.OtherLoST,
            severity=ProblemSeverity.Moderate,
        ))
        return err
    except httpx.TimeoutException:
        elapsed = time.monotonic() - _t0
        _metrics.recursion_duration_seconds.observe(elapsed)
        _metrics.recursion_total.labels(outcome="timeout").inc()
        log.warning("Recursion (async): %s timed out after %.3fs", validate_uri, elapsed)
        return _make_errors_xml("serverTimeout", "Request to target LVF timed out")
    except Exception as exc:
        elapsed = time.monotonic() - _t0
        _metrics.recursion_duration_seconds.observe(elapsed)
        _metrics.recursion_total.labels(outcome="error").inc()
        log.error(
            "Recursion (async) to %s failed after %.3fs: %s",
            validate_uri, elapsed, exc,
        )
        return _make_errors_xml("serverError", "An internal error occurred.")
