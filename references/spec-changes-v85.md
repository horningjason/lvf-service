# LVF Algorithm Specification — changes for v85

Base document: `references/LVF_Algorithm_Specification_v84_rev2.docx`. The .docx is not
edited here; apply these items in the specification project. Each item gives the current
text (quoted from v84_rev2) and the replacement. Where only part of a long paragraph
changes, the item says so and gives only that fragment.

Origin: demo-portal test, 2026-12-20. A findService with `validateLocation="true"`,
`recursive="true"` and a valid Bismarck address, sent to lvf-parent (a root AMS that also
holds its own GIS), returned
`<redirect target="http://lvf-parent.example.com/lost" source="lvf-fg.example.com">`:
the parent escalated to the Forest Guide instead of forwarding to lvf-child, and the Forest
Guide redirected back to the parent, written as a URL. Implemented in lvf-service on branch
`dev` (decisions D1–D3 below).

Contents

1. §3.7.2 Peer authorization — one sentence
2. §3.7.3 Child Coverage Routing at Query Time — replaced
3. §3.7.4 Redirect Targets and Loop Prevention — new
4. §3.8 Forest Guide Mode — two paragraphs
5. §3.9.2 Provisioning Files — `lost_server` (both files)
6. §3.10.4 Coverage and Tree Synchronization — `LVF_PARENT_URI`, `LVF_SYNC_CHILDREN`
7. §3.11.2 POST /sync — one sentence (consistency with item 6)
8. §9 Complete Algorithm Pseudologic — PRE-CHECK
9. §10 Known Gaps — three new rows
10. New decision entries D1, D2, D3

---

## 1. §3.7.2 Peer authorization (fragment of one paragraph)

The paragraph says the mapping's `<uri>` selects the routing destination. The
implementation now ignores `<uri>` for routing (§3.7.4), so the destination is bound
to the allowlisted identity. Replace only this fragment.

**Old (fragment):**

> …or introduce a previously unseen entry whose administrative tuple is more specific and
> therefore wins the longest-prefix match of §3.7.3 — and because the mapping carries its own
> &lt;uri&gt;, the asserting peer thereby selects the destination to which the affected queries
> are routed.

**New (fragment):**

> …or introduce a previously unseen entry whose administrative tuple is more specific and
> therefore wins the longest-prefix match of §3.7.3, so that queries for the affected area are
> routed to the server the asserted pair names. The mapping's &lt;uri&gt; does not select the
> destination: it is ignored for routing (§3.7.4), which binds the destination to the
> (source, sourceId) pair this constraint checks.

---

## 2. §3.7.3 Child Coverage Routing at Query Time (first paragraph replaced)

The second paragraph of §3.7.3 ("A node with no GIS data … without performing any local
validation.") is unchanged.

**Old:**

> When a validation request arrives at a routing-only node (LVF_GPKG_PATH unset) that has a
> non-empty child coverage store, the submitted address is matched against stored child civic
> coverage entries using longest-prefix matching on (country, A1, A2, and optionally A3–A5)
> before Gate 0 is evaluated. If a matching child entry is found, the request is routed to that
> child's /lost endpoint: redirected (&lt;redirect&gt;) when recursive="false" or absent, or
> recursed (outbound HTTP POST returning the child's response) when recursive="true". This
> enables a routing node to act as a routing intermediary without needing its own GIS data for
> that address space. On nodes with GIS data loaded, the child coverage store is not consulted
> for incoming validation requests — Gate 0/1/2 evaluate the address against the local GIS
> data. Child coverage entries on GIS-loaded nodes are used only for getMappingsResponse
> aggregation (§3.7.2) and cascade propagation (§3.7.5).

**New:**

> When a validation request arrives at any node other than a Forest Guide (§3.8), whether or
> not GIS data is loaded, and the child coverage store is non-empty, the submitted
> (country, A1–A5) is matched against the stored child civic coverage entries by longest
> prefix (§3.3.2) before Gate 0 is evaluated. Entries whose source equals this node's
> LVF_SERVER_URI, such as root AMS provisioning entries (§3.9), describe this node. They are
> published upstream but MUST NOT be used for routing, because routing on them sends the query
> back to this node.
>
> If a child entry matches, it is compared with this node's own civic coverage region
> (§3.3.2), with both scored on the same specificity scale (the count of matched A3, A4 and A5
> fields). The request is routed to the child unless this node's own region matches at
> strictly greater specificity. At equal specificity the child entry is used: a delegation to
> a child is an explicit, allowlisted act (§3.7.2), whereas this node's own region is derived
> mechanically from its GIS data (§3.3.1) and can extend across a jurisdictional border. A
> routed request is recursed to the child (outbound request, the child's response returned)
> when recursive="true", and answered with a &lt;redirect&gt; naming the child when
> recursive="false" or absent (§3.7.4). Gates 0–2 are not evaluated locally for a routed
> request. When this node's own region matches more specifically, or no child entry matches,
> evaluation proceeds to Gate 0.
>
> When several child entries match at the same specificity, the first in store order is used.
> RFC 5582 §7.3 answers overlapping coverage by returning or querying every matching server;
> that behavior is not implemented (§10).
>
> The same pre-check applies to listServicesByLocation requests with a civic location.
>
> Basis: RFC 5582 §7.1 (coverage regions "point to a child node for further resolution";
> longest-match rules; the leaf-node example in which a node holding its own mappings directs
> Englewood queries to another LoST server) and §7.2 (recursion or iteration to the matching
> child). RFC 5582 §7.1 assumes nodes above the leaves hold only coverage regions; a node
> holding both its own GIS and child coverage is outside that model, and this section defines
> its behavior (§10).

---

## 3. §3.7.4 Redirect Targets and Loop Prevention (new section)

The number §3.7.4 is currently unused (v84_rev2 goes from §3.7.3 to §3.7.5).

**Old:** none (new section).

**New:**

> **3.7.4 Redirect Targets and Loop Prevention**
>
> *Server names.* A LoST server is identified by its U-NAPTR application unique string, a DNS
> name (RFC 5222 §4). The target attribute of every &lt;redirect&gt; this LVF returns is such a
> name (RFC 5222 §13.3; schema type appUniqueString, pattern
> `([a-zA-Z0-9\-]+\.)+[a-zA-Z0-9]+`), never a URL. This applies to redirects to a child
> (§3.7.3), to LVF_PARENT_URI (out-of-coverage, routing-only mode), and to a tree root
> (Forest Guide, §3.8). A server that recurses to a named peer resolves the name by U-NAPTR
> and appends /lost (§3.10.4). Where LVF_PARENT_URI is configured as a URL (development only,
> §3.10.1), the redirect target is the URL's host, which is the closest available name and is
> non-conformant for the same reason the URL form is.
>
> *The next hop of a coverage entry.* Each child coverage entry records the server to which
> queries in its region are sent, as a server name:
>
> - for a mapping received by &lt;pushMappings&gt;, the mapping's source attribute (a node
>   pushes only its own mappings, §3.7.1);
> - for a mapping received in a &lt;getMappingsResponse&gt;, the LVF_SYNC_CHILDREN entry that
>   was pulled, when that entry is a DNS name, so entries a child forwards from its own
>   children (§3.7.2) still route through that child; when the entry is a URL, the mapping's
>   source.
>
> The mapping's &lt;uri&gt; is not used. In a coverage-region mapping it is empty (RFC 6739),
> and in any mapping it is a service URI (RFC 5222 §5.8), not a LoST server. An entry
> persisted with a URL as its next hop by an earlier version is read with the mapping's source
> in its place.
>
> *Loop prevention.* RFC 5222 §6 includes &lt;path&gt; "to prevent loops", and §13.1 defines
> the &lt;loop&gt; error: "the server was about to visit a server that was already in the
> server list in the &lt;path&gt; element". When recursing, this LVF returns
> &lt;errors&gt;&lt;loop&gt; (source = LVF_SERVER_URI), without making or after making the
> outbound request as stated:
>
> - before the request, when this node already appears in the request's &lt;path&gt;;
> - before the request, when the server about to be visited is this node or already appears
>   in the request's &lt;path&gt;;
> - after the request, when the response is a &lt;redirect&gt; whose target is this node or
>   any server in the request's &lt;path&gt;. Such a redirect cannot make progress: following
>   it, or returning it to a client that then follows it, revisits a server already on the
>   path.
>
> Server names are compared case-insensitively. Any other &lt;redirect&gt; received during
> recursion is returned to the querier unchanged. RFC 5222 §13.3 lets a recursing server
> "decide whether it wants to follow the redirection or simply return the response to its
> upstream querier"; this LVF does not follow redirects (§10).

---

## 4. §3.8 Forest Guide Mode

### 4a. "Redirect only" paragraph

**Old:**

> Redirect only. When a matching child coverage entry is found, the LVF always returns
> &lt;redirect&gt; to the tree root URI, regardless of whether the incoming request carries
> recursive="true". This is the normative behavior defined in RFC 5582 §8: Forest Guides
> redirect; they do not recurse.

**New:**

> Redirect only. When a matching child coverage entry is found, the LVF always returns a
> &lt;redirect&gt; whose target is the tree root's server name (§3.7.4), regardless of whether
> the incoming request carries recursive="true". This is the normative behavior defined in
> RFC 5582 §8: Forest Guides redirect; they do not recurse.

### 4b. "Distinction from a root AMS" paragraph

**Old:**

> Distinction from a root AMS. A root AMS that also holds GIS data (i.e., a state-level LVF
> that is simultaneously the tree root and authoritative for some addresses) is a valid and
> distinct deployment pattern fully supported by the existing routing-only + GPKG combination.
> LVF_FOREST_GUIDE_MODE is not appropriate for that node — it is only for a node that performs
> no validation whatsoever and exists solely to direct queries to the correct tree.

**New:**

> Distinction from a root AMS. A root AMS that also holds GIS data (i.e., a state-level LVF
> that is simultaneously the tree root and authoritative for some addresses) is a valid and
> distinct deployment pattern: a GIS-holding node with a child coverage store. Queries in a
> child's coverage region are routed to that child (§3.7.3), and all other queries are
> evaluated against its own GIS. Its own provisioning entries (§3.9) are published to the
> Forest Guide but never used for its own routing. LVF_FOREST_GUIDE_MODE is not appropriate for
> that node — it is only for a node that performs no validation whatsoever and exists solely to
> direct queries to the correct tree.

---

## 5. §3.9.2 Provisioning Files — `lost_server`

The field was documented as mapping onto the LoST-Sync `<uri>` element. It never did:
coverage-region mappings carry an empty `<uri/>` (RFC 6739; §3.7.1), so the Forest Guide never
received it. The Forest Guide uses the mapping's source as the tree root's name (§3.7.4).
The field becomes optional and is ignored.

### 5a. ams_civic_coverage.json (fragments)

**Old (fragment 1):**

> Each object must contain: "source" (this node's URI), "source_id", "last_updated",
> "expires", "service", "profile" (must be "civic"), "lost_server" (the /lost endpoint URI of
> this root AMS — maps directly to the &lt;uri&gt; element in the LoST-Sync wire format per
> RFC 6739), and "civic_addresses" (a non-empty array of civic address objects).

**New (fragment 1):**

> Each object must contain: "source" (this node's LVF_SERVER_URI: the server name the Forest
> Guide redirects to, §3.7.4, and the marker that identifies the entry as this node's own,
> §3.7.3), "source_id", "last_updated", "expires", "service", "profile" (must be "civic"),
> and "civic_addresses" (a non-empty array of civic address objects). A "lost_server" field,
> required by earlier versions, is accepted and ignored: it is not sent on the wire and this
> node's own entries are not used for routing.

**Old (fragment 2, inside the example):**

> "profile": "civic", "lost_server": "https://ams.lvf.example.org/lost", "civic_addresses":

**New (fragment 2):**

> "profile": "civic", "civic_addresses":

### 5b. ams_geodetic_coverage.json (fragment)

**Old (fragment):**

> Each object must contain: "source", "source_id", "last_updated", "expires", "service",
> "profile" (must be "geodetic-2d"), "lost_server" (the /lost endpoint URI of this root AMS —
> maps directly to the &lt;uri&gt; element in the LoST-Sync wire format per RFC 6739), and
> "geodetic_geom_wkt" — …

**New (fragment):**

> Each object must contain: "source" (this node's LVF_SERVER_URI), "source_id",
> "last_updated", "expires", "service", "profile" (must be "geodetic-2d"), and
> "geodetic_geom_wkt" — … A "lost_server" field, required by earlier versions, is accepted
> and ignored.

---

## 6. §3.10.4 Coverage and Tree Synchronization

### 6a. LVF_PARENT_URI

§3.10.4 calls it a base URL; §3.11.2 calls it a DNS application unique string resolved by
U-NAPTR. The implementation accepts both: a name is resolved by U-NAPTR, and a URL is used
as-is. The replacement resolves the contradiction in favor of the name.

**Old:**

> LVF_PARENT_URI — base URL of this node's parent LVF or Forest Guide (e.g.,
> https://parent.lvf.example.com). Must not include a path — the LVF appends /lost internally
> for recursion and /sync for coverage push. Serves two purposes: (1) redirect/recursion target
> for out-of-coverage requests; (2) push target for programmatic coverage sync on non-root
> nodes. On a root AMS (LVF_ROOT_AMS=true), this SHOULD be set to the Forest Guide's base URL
> for out-of-coverage escalation; programmatic coverage push is suppressed in favor of the
> provisioned file push to LVF_FOREST_GUIDE_URI. Per NENA-STA-010 and NENA-INF-009.1-2014 §3.3,
> a root AMS MUST escalate out-of-coverage queries to the Forest Guide; LVF_PARENT_URI should
> point to the FG on root AMS nodes. In production deployments, this value MUST use https:// per
> i3 HTTPS requirements. See §3.9 and §3.11.

**New:**

> LVF_PARENT_URI — U-NAPTR application unique string (DNS name) of this node's parent LVF or
> Forest Guide (e.g., parent.lvf.example.com). Resolved via U-NAPTR on first use; the LVF
> appends /lost internally for recursion and /sync for coverage push. The name is also the
> target of every &lt;redirect&gt; to the parent (§3.7.4). Serves two purposes: (1)
> redirect/recursion target for out-of-coverage requests; (2) push target for programmatic
> coverage sync on non-root nodes. On a root AMS (LVF_ROOT_AMS=true), this SHOULD name the
> Forest Guide for out-of-coverage escalation; programmatic coverage push is suppressed in
> favor of the provisioned file push to LVF_FOREST_GUIDE_URI. Per NENA-STA-010 and
> NENA-INF-009.1-2014 §3.3, a root AMS MUST escalate out-of-coverage queries to the Forest
> Guide; LVF_PARENT_URI should name the FG on root AMS nodes. A base URL without a path (e.g.,
> https://192.0.2.10:8101) is accepted for development and testing: it is used as-is for
> recursion and push, and its host becomes the redirect target, which is not a conformant
> application unique string (§3.10.1). The U-NAPTR record MUST resolve to an https:// URL in
> production per i3 HTTPS requirements. See §3.9 and §3.11.

### 6b. LVF_SYNC_CHILDREN

**Old:**

> LVF_SYNC_CHILDREN — comma-separated list of child LVF /sync endpoint URLs this node should
> pull from on startup. When set, this node acts as a parent and populates its child coverage
> store from the listed children.

**New:**

> LVF_SYNC_CHILDREN — comma-separated list of the child LVFs this node pulls from on startup,
> each either a U-NAPTR application unique string (DNS name; /sync is appended to the resolved
> URL) or a full /sync endpoint URL (used as-is). When set, this node acts as a parent and
> populates its child coverage store from the listed children. A child given by name is
> recorded as the next hop for every mapping pulled from it (§3.7.4). For a child given by URL,
> each mapping's source is recorded instead.

---

## 7. §3.11.2 POST /sync (one sentence, for consistency with item 6)

**Old (fragment):**

> LVF_SYNC_CHILDREN accepts full endpoint URLs (e.g., https://parent.lvf.example.com/sync)
> and is used as-is without path appending. LVF_PARENT_URI and LVF_FOREST_GUIDE_URI are DNS
> application unique strings resolved via U-NAPTR; /sync is appended internally to both.

**New (fragment):**

> LVF_SYNC_CHILDREN entries may be DNS application unique strings, resolved via U-NAPTR with
> /sync appended, or full endpoint URLs (e.g., https://child.lvf.example.com/sync), used as-is
> without path appending. LVF_PARENT_URI and LVF_FOREST_GUIDE_URI are DNS application unique
> strings resolved via U-NAPTR; /sync is appended internally to both.

---

## 8. §9 Complete Algorithm Pseudologic — PRE-CHECK

**Old:**

```
PRE-CHECK — Child Coverage Store (parent nodes only; skip if child coverage store is empty):
  IF submitted (country, A1, A2[, A3, A4, A5]) matches a stored child coverage entry (longest-prefix match):
    IF recursive="true" → recurse to child /lost endpoint and return child's response
    ELSE → return <redirect> pointing to child /lost endpoint
    (child coverage routing bypasses Gate 0/1/2 — the child is authoritative for this address space)
  IF no GPKG loaded (routing-only mode):
    IF LVF_PARENT_URI configured:
      IF recursive="true" → recurse to parent; ELSE → return <redirect>
    ELSE → return <locationValidationUnavailable>
```

**New:**

```
PRE-CHECK — Child Coverage Store (any non-Forest-Guide node, with or without GIS;
            skip if child coverage store is empty) — §3.7.3:
  child = longest-prefix match of submitted (country, A1, A2[, A3, A4, A5]) against stored
          child civic coverage entries, EXCLUDING entries whose source = LVF_SERVER_URI
  IF child found:
    own_spec = specificity of this node's own civic coverage region match (-1 if none)
    IF own_spec <= child_spec:                     (tie → child)
      next_hop = child's server name (§3.7.4)
      IF recursive="true" → recurse to next_hop (U-NAPTR + /lost) and return its response
      ELSE → return <redirect target=next_hop>     (server name, never a URL)
      (child coverage routing bypasses Gate 0/1/2 — the child is authoritative for this address space)
  IF no GPKG loaded (routing-only mode):
    IF LVF_PARENT_URI configured:
      IF recursive="true" → recurse to parent; ELSE → return <redirect target=parent name>
    ELSE → return <locationValidationUnavailable>

RECURSION (every outbound recursive request — to a child or to the parent) — §3.7.4:
  IF this node, or the server about to be visited, is already in <path> → return <errors><loop>
  append <via source=LVF_SERVER_URI> to <path>; send
  IF response is <redirect> AND its target is this node or any server in the request's <path>
    → return <errors><loop>
  ELSE → return the response unchanged (redirects are not followed)
```

---

## 9. §10 Known Gaps and Recommended Actions — three new rows

| Gap | Description | Recommended Action |
|---|---|---|
| Redirects not followed during recursion | RFC 5222 §13.3 lets a recursing server either follow a &lt;redirect&gt; or return it to its upstream querier. This LVF returns it, except for redirects that would loop (§3.7.4). A consequence: a root AMS that recurses an out-of-coverage query to a Forest Guide (§3.9.1) always receives a redirect, because Forest Guides only redirect (RFC 5582 §8). A recursive client therefore receives a &lt;redirect&gt; to the other tree's root, not an answer. | A future version should follow redirects in recursive mode, bounded in hop count and subject to the §3.7.4 loop checks. A NENA profile of RFC 5222 should state whether a recursing LVF is expected to follow a Forest Guide redirect on the client's behalf. |
| Overlapping child coverage answered by one child | RFC 5582 §7.3: when a query matches several coverage regions, a node returns all server names (redirection) or queries every matching child (recursion). This LVF selects one entry by longest prefix, taking the first in store order at equal specificity (§3.7.3). RFC 5222 defines no way to merge several &lt;locationValidation&gt; results into one response. | A future revision of NENA-INF-027 or STA-010 should define LVF behavior for overlapping coverage regions, including whether overlaps are a provisioning error to be reported (e.g. by discrepancy report) rather than resolved at query time. |
| Tree node holding both mappings and child coverage | RFC 5582 §7.1 states that "leaf nodes … only maintain mappings, while tree nodes above the leaf nodes only maintain coverage regions". A state-level LVF that is a tree root with child LVFs and also authoritative for part of the state holds both. RFC 5582 does not define its query behavior. §3.7.3 defines it: longest match across its own region and its children's, a tie going to the child. | NENA-STA-010 or a NENA profile of RFC 5582 should define the behavior of a tree node that is both authoritative for some locations and a parent for others, including the precedence rule between its own data and a child's coverage region. |

---

## 10. New decision entries

### D1 — Child coverage routing on GIS-holding nodes (§3.7.3)

- **Decision:** On every node except a Forest Guide, a query matching a child's coverage
  region is routed to that child before Gate 0, whether or not the node holds GIS. It is
  recursed when recursive="true" and redirected otherwise. The node's own provisioning entries
  (source = LVF_SERVER_URI) are excluded. The node's own civic coverage region keeps the query
  only when it matches at strictly greater specificity. A tie goes to the child.
- **Replaces:** §3.7.3's statement that GIS-loaded nodes do not consult the child coverage
  store. The §9 PRE-CHECK already said they do, so v84_rev2 contradicted itself.
- **Rationale:** RFC 5582 §7.1–§7.2 (coverage regions point to the child for further
  resolution; longest match; the leaf example that delegates Englewood while holding its own
  mappings). A delegation is explicit and allowlisted, whereas the node's own region is
  derived and can spill across a border, so ties go to the child.
- **Alternatives rejected:**
  - *Consult children only when the node's own GIS says out of coverage.* When the node's own
    GIS reaches into the child's area, it answers invalid or notFound locally and never asks
    the child.
  - *Child wins unconditionally.* (a) Without excluding its own entries, a root AMS routes its
    whole provisioned area to itself and returns &lt;loop&gt;. (b) Where the node's own region
    is more specific, the child finds the address out of coverage and recurses back to the
    parent, which then returns &lt;loop&gt;.
- **Observed failure it fixes:** demo-portal test 5, 2026-12-20 (Bismarck on lvf-parent).

### D2 — Next hops and redirect targets are server names (§3.7.4)

- **Decision:** A coverage entry's next hop is an application unique string: the pushing
  node's source, or the LVF_SYNC_CHILDREN name it was pulled from (falling back to the source
  when the child is configured by URL). The mapping's &lt;uri&gt; is ignored for routing. Every
  &lt;redirect&gt; target is a server name. Recursion resolves the name by U-NAPTR and appends
  /lost. Stored URL values are normalized to the source on load. `lost_server` in root AMS
  provisioning files becomes optional and is ignored.
- **Rationale:** RFC 5222 §4 and §13.3 (target is the LoST application unique string; §15
  appUniqueString pattern); RFC 5222 §5.8 (&lt;uri&gt; is a service URI); RFC 6739
  (coverage-region mappings carry an empty &lt;uri&gt;).
- **Defects it fixes:**
  - The next hop was synthesized as `http://{source}/lost`: wrong form, wrong scheme, no port.
  - The value depended on whether the mapping arrived by push or by pull. RFC 6739 §5.2
    ignores the second copy, which carries an equal lastUpdated, so arrival order decided it.
  - A peer's &lt;uri&gt; could choose where a region's queries went, a gap the allowlist did
    not close.
- **Consequence:** the routing destination is now bound to the allowlisted (source, sourceId)
  pair (§3.7.2).

### D3 — Loop detection on recursion and on returned redirects (§3.7.4)

- **Decision:**
  - (a) Before an outbound recursive request, return &lt;loop&gt; when this node, or the
    server about to be visited, is already on the request's &lt;path&gt;.
  - (b) When the response is a &lt;redirect&gt; whose target is this node or a server on the
    &lt;path&gt;, return &lt;loop&gt; instead of the redirect.
  - Other redirects are returned unchanged and not followed.
- **Rationale:** RFC 5222 §6 (&lt;path&gt; exists "to prevent loops") and §13.1 (&lt;loop&gt;:
  "about to visit a server that was already in the server list"). RFC 5222 §13.3 permits a
  recursing server to return rather than follow a redirect.
- **Not adopted:** following redirects during recursion (recorded in §10).
