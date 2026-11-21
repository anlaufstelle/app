# Configuration packages — standard types

This excerpt covers the standard types in the [German package reference](../packages.md).

The five YAML packages (`default`, `beratungsstelle`, `awareness`, `frauenhaus`, `jugendarbeit`) provide respectively 13, 12, 11, 12 and 12 documentation types, including one each for person, case, episode and task. Package format remains schema v1; the separate [facility export](facility-export-schema.md) uses schema v2.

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

The optional field template setting `stopwatch_enabled` is valid for number fields only. It offers a stopwatch when a contact is created; the measured duration is entered in whole minutes. New templates default to `false`. Omitting the key preserves the saved setting; a package that carries the key applies its value on every run. All five packages enable it for `dauer` (duration).

`tally_enabled` opts active event types without a minimum contact stage into the tally. The tally can capture unconditional required numbers, single choices, and yes/no answers.

<!-- translation-source: docs/packages.md -->
<!-- translation-version: v0.99.11 -->
<!-- source-hash: 27359c6f1ac6bcbf2c7f40527c3bdd99a29713c3 -->
<!-- translation-date: 2026-11-21 -->
