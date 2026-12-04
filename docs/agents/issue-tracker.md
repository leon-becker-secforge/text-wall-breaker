# Issue tracker: local markdown

Tickets are markdown files under `.scratch/`. The directory is not committed (it is in
`.gitignore`): tickets are the maintainer's working notes, not project documentation.

## Conventions

- One effort per directory: `.scratch/<effort-slug>/`.
- Tickets: `.scratch/<effort-slug>/issues/<NN>-<slug>.md`, numbered from `01`.
- A `Status:` line near the top records the triage state (`docs/agents/triage-labels.md`).
  A `Type:` line and a `Blocked by:` line are optional.
- Comments append at the bottom under `## Comments`.
- To read a ticket, open the file at the path the maintainer names.
