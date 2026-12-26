# Configuration packages — standard types

This excerpt covers the standard types in the [German package reference](../packages.md).

The five YAML packages (`default`, `beratungsstelle`, `awareness`, `frauenhaus`, `jugendarbeit`) provide respectively 13, 12, 11, 12 and 12 document types, including one each for person, case, episode and task. The shipped packages use schema v2. The [facility export](facility-export-schema.md) has its own schema.

The optional `icon` and `color` values are metadata for packages and exports. They currently have no visible effect in the app.

For collapsible field groups, `start_collapsed: true` starts the group closed. Omitting this setting preserves existing groups' defaults and starts new groups open.

| Entity | Standard field | Field sensitivity | Encrypted | Assistant reads |
|---|---|---|---|---|
| Person | `client-notes` | elevated | yes | no |
| Case | `standard-description` | elevated | yes | no |
| Episode | `standard-description` | elevated | yes | no |
| Task | `workitem-details` | normal | yes | yes |

The types have normal sensitivity. Effective visibility follows the higher type/field level and role; encryption depends on the current field configuration. `load_package --package <name>` loads the standard types. One active type is preselected; several require a choice. No type means no free-text detail field. Losing populated fields requires confirmation; a type switch is refused if original values are not visible. Offline tasks have no detail field; add details online. Pseudonyms and titles remain plaintext: keep them short, without real names or GDPR Art. 9 data.

`Notiz` (Note) remains available for documenting a contact with free text. New facilities start without a Note tally tile. Reimporting a package preserves the facility's current setting for the tile.

The optional field template setting `show_as_badge` enables badges for values in visible columns in People, Contacts and Cases. New templates default to `false`. Omitting the key preserves the saved setting.

The optional field template settings `show_in_read_views`, `is_searchable` and `is_filterable` control display in read views, inclusion in free-text search and availability as a field filter, respectively. All three default to `true` on new templates. Omitting a key preserves its saved setting. Search and filters still follow field eligibility and role permissions.

The optional field template setting `stopwatch_enabled` is valid for number fields only. It offers a stopwatch when a contact is created; the measured duration is entered in whole minutes. New templates default to `false`. Omitting the key preserves the saved setting; a package that carries the key applies its value on every run. All five packages enable it for `dauer` (duration).

`tally_enabled` opts active event types without a minimum contact stage into the tally. The tally can capture unconditional required numbers, single choices, and yes/no answers.

The optional event type setting `default_billable` marks new contacts as billable. New types default to `false`. Omitting the key preserves the saved setting.

Schema v2 can include time windows (`time_filters`) and quick templates
(`quick_templates`). Quote times in `"HH:MM"` format. If a stored time window
has seconds, the export and the backup include them, for example `"08:00:30"`.
Seconds are read only in such files, marked by `origin: facility` in the package
header; in any other package they remain an error. Versions up to v0.99.15 reject
a file with seconds. Quick templates refer to
document types and fields defined in the package. Import warns when it
discards part or all of a preset. Duplicate identities abort the import. The optional quick-template
entry `core_values` carries the fixed creation fields `title`, `item_type`,
`priority` and `contact_stage`, as far as the type offers them (`title` for
cases, episodes and tasks, `item_type` and `priority` for tasks,
`contact_stage` for people; none from sensitivity **Elevated** upwards). It and
`prefilled_data` work independently: when updating, a missing key keeps that
stored part and an empty mapping clears it. The export writes `core_values`
only for types with fixed fields. Without **Include preset values** both keys
are left out, and the import checkbox does the same. Packages without
`core_values` remain valid; a version that does not know the entry, including
v0.99.13, rejects a package that carries it. The quick-template example in the German reference uses the `kontakt` type and its `dauer` field from the full example. Add the two lists to that example and set `schema_version: 2`.
`load_package --default` reconciles both lists and reports the changes. Initial
facility setup populates each list when it is empty.

Use `export_package --facility <uuid-or-name> --output configuration.yaml`
to write a validated schema v2 configuration package. `--document-type` and
`--field-template` select individual objects. Selected types include their
field templates. The command uses the same maintenance role as `load_package`.

Package YAML uses UTF-8 and supports up to 512 KiB, 20 levels and
50,000 nodes. The loader rejects duplicate keys and YAML aliases.
Prefilled values must round-trip through JSON. A package header may include
`name`, `description`, `origin`, `app_version` and `exported_at`.

Application support can transfer configuration in **Management →
Configuration packages**. The preview shows changes and offers a backup.
Choose **Keep**, **Update** or **Import as copy** for existing objects.
Confirm retention changes separately. A backup imported with **Update**
restores previous values for existing objects. It does not undo a system type that
the import set on an existing type (the backup import stops with a conflict) or a report key set
by the import, restores retention periods only with their checkbox, and
cannot remove new choice options that are in use by now. The facility export has
its own schema and includes facility data.

<!-- translation-source: docs/packages.md -->
<!-- translation-version: v0.99.16 -->
<!-- source-hash: 95527cc581a82cc90e6b7ecfa48cf127ff851579 -->
<!-- translation-date: 2026-12-23 -->
