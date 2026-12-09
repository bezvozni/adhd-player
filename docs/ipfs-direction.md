# IPFS direction (M42) — proposal, not a decision

Status: **proposal for the listener to accept or change**. Captured from a request to write down the player's future path to IPFS (2026-12-02).
Nothing here changes the running player. It records the options so that today's architecture choices keep IPFS possible.

## What IPFS could carry

| Option | What goes to IPFS | Fit today | Main risk |
|---|---|---|---|
| A. The player itself | `player.html` and its static assets as a content-addressed bundle; anyone can open a pinned version | Good: the page is already one self-contained file | The page needs a backend (`/api/*`). On IPFS it would run only in guest mode or against a local server |
| B. The shared music catalog (M37) | Depersonalized catalog snapshots (`data_scopes.py export-catalog`) published as versioned CIDs; contributors publish their own snapshots and others merge them | Good: content addressing suits immutable, versioned facts with provenance | Merging conflicting facts; spam. Needs signed snapshots and a merge policy |
| C. Audio | Recordings themselves | **Poor** | Rights: redistributing recordings is not ours to do. Also availability and pinning cost. Not recommended |
| D. Private data (M38) | Encrypted personal backups | Possible, but no clear gain over Drive | Key management. A leaked key is permanent, because published content can't be deleted |

## Recommendation

1. **B first, then A.**
   - The catalog is the part that benefits from being public, shareable and versioned.
   - `export-catalog` (PR for M37/M38) already produces a depersonalized SQLite copy. A snapshot = that file + a manifest (schema version, date, source counts, previous CID), signed by the publisher.
2. **A as a "guest player"**: publish `player.html` with a build flag that points it to a configurable backend, or to guest mode with a catalog CID.
3. **Not C.** Audio stays private (Drive, M40) or comes from the platforms.
4. **Not D** unless there's a specific need. Drive already covers private backup.

## What to keep true now so this stays possible

- Keep the catalog/private boundary explicit (`data_scopes.py`). Never publish the mixed `music.sqlite`.
- Prefer stable, platform-neutral identities in the catalog (platform + kind + external id; recordings as entities with relations). Content addressing needs deterministic exports, so sort rows and avoid timestamps inside the exported data.
- Keep `player.html` self-contained, with no build step required, so a pinned copy works as-is.

## Open questions for the listener

- Which of A/B is the path to IPFS that was meant: publishing the player, sharing the catalog, or both?
- Should catalog snapshots be signed by you only, or should others be able to publish and merge?
