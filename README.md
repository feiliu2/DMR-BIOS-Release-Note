# DMR BIOS Release Note generator

Syncs the DMR BIOS source in a ServerGen4 workspace and generates an HTML BIOS release note between
two BIOS labels, keeping only the DMR (Oak Stream / Diamond Rapids) changes.

```
python generate_bios_release_note.py 0038.D.09 0038.D.12
```

Everything below is the detail: how the workspace is synced, how DMR changes are told apart from the
other products sharing the same tag series, and the traps found along the way.

## Workspace

`C:\OKS\ServerGen4` — Intel OKS / `cr` tooling, *not* Android `repo` (there is no `repo` command).
The three repos that matter, all tracked on `main`:

| Dir | Repo | Notes |
|---|---|---|
| `Intel` | firmware.boot.uefi.iafw.intel | essentially all the daily churn lives here |
| `FDBin` | firmware.boot.uefi.iafw.fdbinary | |
| `SvRestricted` | firmware.boot.uefi.iafw.svrestricted | |

Sync = `git fetch origin main --prune` + `git fetch origin --tags`, then fast-forward. **Tags must
be fetched explicitly** — the release note ranges over BIOS tags.

**Caveat:** the `main_gen4` combo in `repo/Manifest.xml` pins SvRestricted to `release/ver8.26`, not
`main`. `main` was requested anyway (2026-08-12), so a tree synced this way diverges from the
manifest combo and may not match a manifest build.

## Labels

DMR BIOS labels are `OAKSTRM.0.RPB.<build>.D.<nn>` and `OAKSMIN.…` (identical commits, either prefix
works) — roughly 3-6 daily builds per day. A release note runs between two labels.

List what's available:

```
python generate_bios_release_note.py --no-sync --list-labels 20
```

or straight from git:

```bash
cd /c/OKS/ServerGen4/Intel
git for-each-ref --sort=-creatordate --count=30 \
    --format='%(creatordate:short) %(refname:short)' 'refs/tags/OAKSTRM*'
```

Don't loop `git log` over tags — it takes minutes and times out.

## Generating — the whole thing is one command

```
cd "C:\Work\DMR\AI\BIOS Release note"
python generate_bios_release_note.py 0038.D.09 0038.D.12
```

That syncs the **entire** ServerGen4 workspace (every repo under the root, fetch + tags +
fast-forward onto each repo's own upstream), then writes
`DMR_BIOS_Release_Note_<from-label>_to_<to-label>.html`. Nothing else is needed — no manual git.

Both ends of the range are in the filename on purpose: two different ranges can end at the same
label, and naming on the to-label alone overwrote the earlier report.

Labels can be given short or long: `0038.D.09`, `38.D.9`, `38.D09`, or the full
`OAKSTRM.0.RPB.0038.D.09`.

Or double-click **`release_note.bat`** — it lists the recent versions, prompts for from/to, runs the
generator and opens the HTML in the browser. It also takes the two versions as arguments:
`release_note.bat 0038.D.09 0038.D.12`.

| Flag | Effect |
|---|---|
| `--list-labels [N]` | print the N most recent BIOS versions and exit (default 30) |
| `--no-sync` | skip the workspace sync (much faster when re-running) |
| `--last N` | with only one label given, span the N labels before it (default 1) |
| `--out PATH` | output path |
| `--workspace PATH` | ServerGen4 root, if it ever moves off `C:\OKS\ServerGen4` |
| `--no-hsdes` | skip HSD-ES and use the local heuristic — much less accurate, see below |

Progress goes to stderr, so `> note.log` keeps only the result path and `2> note.log` captures the
full audit trail (every dropped commit and why).

Files:

- `generate_bios_release_note.py` — sync + filter + fetch + render. The only entry point.
- `fetch_hsdes.ps1` — bulk HSD-ES article fetch in **one** PowerShell process, so the Windows
  integrated-auth handshake is paid once instead of per ID. PowerShell ships with Windows, so this
  has no extra install.
- `release_note.bat` — double-click wrapper.

Requirements: Python 3.7+ (stdlib only — no pip install), git, PowerShell, and Windows domain
credentials for HSD-ES.

The sync only ever *fast-forwards*. A repo on a detached HEAD, on a branch with no upstream, or one
that has diverged is fetched and then left alone with a `[warn]`/`[keep]` line — so a PR branch is
never disturbed. If a repo can't fast-forward, the note is still generated from whatever that repo
has; check the sync lines before trusting the result.

## The DMR filter (the part that's easy to get wrong)

DMR changes are identified by the **HSD-ES `release` / `release_affected` field**, matched against
the Oakstream(DMR) release pattern:

```
^bios\.oakstream_diamondrapids(_ap|_rio_2s_4s|_sp|_hd)?$
```

This label is **not** in the git commit message — only the `Hsd-es-id:` trailer is. Fetch the
article to get it:

```
GET https://hsdes-api.intel.com/rest/article/<id>     # Windows integrated auth
```

PowerShell `Invoke-RestMethod -UseDefaultCredentials -UseBasicParsing` works. Python
`requests-negotiate-sspi` has a dependency problem on this machine.

**Why path/keyword heuristics don't work:** several products share the `OAKSTRM.*.RPB.*` tag series.
Real sibling labels seen in the ranges so far: `bios.titanlake`, `bios.titanlake_bx`,
`bios.hammerlake`, `bios.oakstream_coralrapids_sp` (Coral Rapids), `bios.summitville-palmridge` /
`bios.summitville-palmridgeBTS` (Palm Ridge — `SMTVLLE` BIOS, but it reuses `OakStreamOpenBoardPkg`,
see `Intel/SummitvilleRpPkg/Include/Dsc/PlatformPkgDefines.dsc`), `ifwi.common`. Two concrete traps:

- `COR SMT: JNC core MSR scope changes: BIOS_DONE` says `[Impacted Platform] DMR, COR` in the commit
  message but is `bios.oakstream_coralrapids_sp`.
- `[PMR] Fix incorrect platform name in BIOS Setup page` edits `OakStreamOpenBoardPkg` directly but
  is `bios.summitville-palmridgeBTS`.

Generic-looking `OneSiliconPkg` commits are frequently `bios.titanlake`.

**Fallback when a commit has no HSD-ES ID:** the workspace sparse-checkout *is* the DMR build scope
— in-scope files are checked out, everything else is flagged skip-worktree (`git ls-files -v` prints
`S` vs `H`). Weaker evidence than the HSD-ES field.

Automated `sys_cr` "Daily Updating Version/ID" commits are dropped (8 of 43 in one 3-label range,
24 of 82 in a 4-day range) and reported as a console count.

Useful HSD-ES fields: `release`, `release_affected`, `component`, `component_affected`, `parent_id`,
`title`, `subject`, `status`, `code_review_link` (holds the GitHub PR URL as embedded XML),
`central_firmware.integration_step_event.bios_interface_impact`, `fw_subcomponent`.

## Output format

Mirrors the internal release-notes web tool: Bootstrap 5 GitHub-style commit list, sticky ctrl+k
search, per-commit modal, HSD-ES feature graph, PR link, label footer. Reference sample:
`C:\Users\feiliu2\Downloads\release-notes-2026-08-12.html`.

**Match that reference exactly — do not add sections.** A version that added avatars, a commit-date
badge, a commit hash, a "DMR filter" callout, a per-repo table and a release-pattern line was
rejected (*"格式不像这个啊"*, 2026-08-12) and accepted only after all of it was stripped. Extra
analysis belongs on the console — the script already prints per-repo counts and every drop reason to
stderr. Verify with a class-name inventory rather than eyeballing:

```bash
grep -o 'class="[a-z0-9 -]*"' file.html | sort | uniq -c | sort -rn
```

Two known quirks of the reference:

- It renders `Bios interface impact: none` for 9 of 13 HSD-backed commits and omits the row for the
  other 4, even though the HSD-ES field is empty for *all* of them (same tenant, same subject). We
  always emit the row with `none` as the fallback.
- Commit ranges use **committer** date (`%cd`/`%ci`), not author date — a commit authored in
  February but landed in August would otherwise blow up the Date Range.

## Other notes

- `gh auth status` is broken on this machine ("The token in keyring is invalid"), so there's no
  GitHub API. PR links come from the HSD-ES `code_review_link` field instead. There are no merge
  commits in these ranges, so PR numbers aren't derivable from git either.
- PowerShell and Git Bash disagree about `/tmp`: `-Out /tmp/x.json` from PowerShell lands in
  `C:\Users\feiliu2\AppData\Local\Temp\x.json`. The script passes Windows paths from
  `tempfile.mkdtemp()`.
- Sibling folders under `C:\Work\DMR\AI\` (`DMR Weekly Report`, `Native DMR Weekly Report`) are a
  **different** deliverable — IFWI release status scraped from the FIV portal, not source-derived
  release notes.
