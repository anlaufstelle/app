# ADR-052: Structured field filters

- **Status:** Accepted
- **Date:** 2026-11-16; extended 2026-11-17
- **Deciders:** Tobias Nix
- **Refs:** #2820, #2826, #2884, #2911, #2904

## Context

Contacts, people and cases need filtering by specific field values. Free-text search under [ADR-043](../../adr/043-suchraum-volltextsuche.md) includes only enabled, unencrypted event field values with effective Normal sensitivity, plus person pseudonyms. An Elevated entry ban therefore cannot be found through search text even though social workers may read it. “Active: Yes” also answers a different question from “valid entry ban”: an active entry may have expired.

The commissioned scope includes Contacts (`/events/`), People (`/clients/`) and Cases (`/cases/`), explicitly saved personal filters and personal list columns. Indexes for all three entities are maintained; this enables no new search queries. The decision on search logging in #2865 remains open. Existing query scope and the absence of search auditing under ADR-043 continue to apply; neither expanded person/case search nor its new neutral results notice is declared implemented here.

## Decision

1. **Type first, shared eligibility:** After selecting a visible active type, only active, assigned, unencrypted fields with `is_filterable=True` of kinds boolean, single choice, multiple choice, number and date within the role's sensitivity limit can be filtered. Effective sensitivity combines type and field levels. Social workers may filter Elevated fields; High fields remain limited to managers and application support. Display (`show_in_read_views`), free-text indexing (`is_searchable`) and structured filtering (`is_filterable`) are independent switches; none overrides its permission, encryption or field-kind boundary.
2. **Literal values:** Fields combine with AND; multiple values within one field with OR. “No” includes `false`, `null` and missing keys. “Not filled in” includes missing keys, `null`, `""` and `[]`; for choice, multiple choice, number and date it can be combined with options or an inclusive range. Inactive options remain selectable for historical data. A person or case without the selected own type satisfies no field condition.
3. **Safe SQL query:** Eligibility and field conditions apply in the same statement; ranges check JSON value types before comparison. Unknown, encrypted, hidden or wrong-type fields, unknown options, invalid values and field parameters without a valid type are silently discarded for ordinary filter URLs. Counts, chips and panels must not disclose hidden fields' existence.
4. **Person or case with a matching contact:** An optional contact block uses `Exists` to require at least one visible, live, directly assigned contact satisfying the type, all contact field conditions and optional period together. Different contacts cannot collectively satisfy the conditions. Contact type alone is permitted; own person/case conditions apply additionally. Shared resolution loads no business result records.
5. **Separate entry-ban rule:** The fixed `active_bans=1` shortcut in Contacts and People uses the banner rule: Active is set and Until is empty or unexpired. The Contacts switch and the Timeline link to it are offered only when an active entry-ban type exists and the role may see every active entry-ban type; Active and Until field sensitivity does not determine this permission. The People filter only requires an active entry-ban type. The People filter and row markers expose the safety status like the banner, even without permission to read the ban type; its contents and reason remain protected by existing read permissions.
6. **Bounded filter audit:** Contact field filters produce no access audit. Valid person/case field conditions or a used contact block produce `LIST_FIELD_FILTER` per normalized filter state in the session, with list, type, field slugs and result count, without values or record IDs. Own type alone, basic filters, discarded conditions, pagination and repeated states produce no new entry. Session deduplication retains the last 256 states; an evicted state may be logged again.
7. **URLs and interaction:** Existing controls, filter panels and removable chips are reused. Changing type clears its field conditions. URLs use `doc_type`, `f.<slug>=<value>` (boolean `1`/`0`, empty `-`), numeric `.min`/`.max` and date `.from`/`.to`. The contact block uses `e.doc_type`, `e.f.<slug>` with the same suffixes and optional `e.date_from`/`e.date_to`. Conditions survive sharing and pagination but are not automatically stored in the browser. Header search is separate; existing list `q` is preserved and local case search remains separate.
8. **Explicit personal saved filters:** `SavedListFilter` binds UUID, owner, facility and list kind to an encrypted name and versioned definition, revision and timestamps. Documentation types and field templates use UUIDs; option values use canonical option slugs. Free-text `q` and columns are excluded. Relative periods remain relative. Loading, overwriting, saving as new, renaming, copying, deletion and reset are explicit; there is no automatic/default application. Every access checks owner and facility, including manager/admin access. The entire definition is revalidated before execution: one invalid condition blocks the whole filter. A readable subset may only be offered for explicit adjustment, without hidden labels/values. Changes use CSRF-protected POSTs; revision conflicts prevent silent overwrites. Names and definitions enter neither browser/offline storage, search nor audit details. Account/facility deletion cascades; `reencrypt_fields` includes the definitions.
9. **Personal columns as a separate contract:** `PersonalListColumns` stores only sources, stable field/optional type UUIDs and order per account, facility and list; facility scoping, RLS and owner checks apply. People, Contacts, Cases and the field-template overview share the catalogue and renderer. Allowed sources are own values, fixed direct person/case relations and existing case responsibility, with no arbitrary ORM paths or new business summaries over multiple related records. Target type, role, facility, deletion state and field visibility are rechecked. `show_in_read_views=False` prevents output; readable encrypted fields remain displayable. No Contact→Case→Person reconstruction occurs, especially for anonymous contacts. Related values are labelled current. Selected values and relations are loaded in batches after pagination; row count and order remain unchanged. Navigation and mandatory status/offline controls remain, and mobile shows the same values.
10. **Separate output audit:** Actually delivered dynamic person/case values, own or referenced, produce one `LIST_COLUMN_READ` per output with source kinds, column identifiers and affected-record count, without values or person/case identifiers. This is independent of session deduplication for filter auditing. Basic columns, empty dynamic cells and HEAD responses without a body produce no entry. This contract does not decide search logging.

## Consequences

Structured conditions make Elevated and High values filterable by roles already allowed to read them. Matches and counts allow these roles to infer values, including when read display is independently disabled. Filter URLs contain values and can be shared; query strings must be excluded from access logs. Discarding invalid parameters from ordinary URLs can broaden a query. Saved definitions must never execute after silently losing conditions.

Columns show current values, not historical values at contact time. Removed or unreadable items appear neutrally as unavailable; missing values, inapplicable relations and restricted fields remain distinguishable. Central value formatting preserves 0/No and checks file references within their owner and field. Stored selections grant no rights and change neither exports nor filter eligibility.

Field filters remain JSONB queries; no denormalized value table is introduced. Person/case GIN trigram indexes cover the separate search index, not field filters. Load checks under #2825 and tests with different page sizes exercise the queries; they promise no installation-independent runtime bound.

## Alternatives considered

- **Only Normal filterable:** rejected because already-readable entry bans would remain unfilterable.
- **Filter encrypted values:** rejected; no decryption or search side channel.
- **Hide validity inside the Active field filter:** rejected; field filters stay literal.
- **An audit per person/case:** rejected for filters and columns in favor of bounded, value-free aggregate metadata.
- **Automatic personal filters, shared definitions or arbitrary database paths:** outside the contract.
- **Historical reference values, new multi-record summaries or new search logging:** require a separate decision.

## References

- [ADR-043: Free-text search scope](../../adr/043-suchraum-volltextsuche.md)
- [User Guide: Contacts](../user-guide.md#contacts-list), [People](../user-guide.md#searching-for-people), [Cases](../user-guide.md#case-list) and [personal list views](../user-guide.md#2b-personal-list-views)
- [Threat model](../threat-model.md)

<!-- translation-source: docs/adr/052-strukturierte-feldfilter.md -->
<!-- translation-version: v0.99.11 -->
<!-- source-hash: e7c00c7594bd51f92c8869b46f81c8b950816c2b -->
<!-- translation-date: 2026-11-17 -->
