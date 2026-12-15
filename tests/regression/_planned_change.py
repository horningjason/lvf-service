"""
Regression-test helper for the planned change poll interface (spec §3.12).

Shared by tests/regression/seed.py and tests/regression/runner.py. A request
file whose root is ``<plannedChangeTest xmlns="urn:lvf:test:plannedChange"
op="versions|poll|get" [changeSetId="..."]/>`` is dispatched here instead of
through handle_find_service(); the (status, body) result is wrapped in a
``<plannedChangeResult status="...">`` element so it can be compared to a
golden file like any other response.
"""

from __future__ import annotations

from lxml import etree

TEST_NS = "urn:lvf:test:plannedChange"


def is_request(root) -> bool:
    return root.tag == f"{{{TEST_NS}}}plannedChangeTest"


def run(root) -> bytes:
    from src.lost import planned_change

    op = root.get("op")
    change_set_id = root.get("changeSetId")

    if op == "versions":
        status, body = planned_change.versions()
    elif op == "poll":
        status, body = planned_change.poll(change_set_id)
    elif op == "get":
        status, body = planned_change.get_change_set(change_set_id)
    else:
        raise ValueError(f"unknown plannedChangeTest op: {op!r}")

    wrapper = etree.Element(f"{{{TEST_NS}}}plannedChangeResult", nsmap={None: TEST_NS})
    wrapper.set("status", str(status))
    if body:
        wrapper.append(etree.fromstring(body))
    return etree.tostring(wrapper, xml_declaration=True, encoding="UTF-8")
