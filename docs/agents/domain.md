# Domain Docs

How the engineering skills consume jot's domain documentation. Layout: **single-context**.

## Before exploring, read these

- **`GLOSSARY.md`** at the repo root, if it exists.
- **`docs/decisions/`** in this repo: ADRs that affect only this repo.
- **`../jot-planning/docs/decisions/`**: product-wide ADRs. They win if the two disagree.
- **`../jot-planning/docs/api-contract.md`** and **`docs/openapi.yaml`** there: the contract.

If a file doesn't exist, proceed silently. `/domain-modeling` creates `GLOSSARY.md` lazily
when terms get resolved.

## Use the glossary's vocabulary

Name domain concepts (issue titles, test names, proposals) with the terms in `GLOSSARY.md`
and in the planning repo's spec (`User`, `Session`, `Note`, `version`). Don't drift to
synonyms.

## Flag ADR conflicts

If your output contradicts an ADR, say so explicitly, stop, and ask (constitution III):

> _Contradicts ADR-0005 (server-side sessions), but worth reopening because…_
