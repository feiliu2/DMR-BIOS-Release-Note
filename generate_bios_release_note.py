#!/usr/bin/env python3
r"""
DMR BIOS Release Note generator.

Reads the commit range between two BIOS labels (tags) out of the ServerGen4
workspace, keeps only the DMR (Oak Stream / Diamond Rapids) changes, enriches
them from HSD-ES, and emits a Bootstrap 5 HTML release note in the same layout
as the release-notes web tool.

Syncs the whole ServerGen4 workspace first, so a run needs nothing but the two
BIOS versions.

Usage:
    python generate_bios_release_note.py 0038.D.09 0038.D.12
    python generate_bios_release_note.py OAKSTRM.0.RPB.0038.D.09 OAKSTRM.0.RPB.0038.D.12

    python generate_bios_release_note.py --list-labels 20   # what versions exist
    python generate_bios_release_note.py 0038.D.12          # just the previous label
    python generate_bios_release_note.py --no-sync 0038.D.09 0038.D.12

DMR filtering
-------------
The release-pattern rule for DMR in the web tool is

    OAKSTRM\.\d+\.RPB\.\d+\.\w+\.\d+ - ^bios\.oakstream_diamondrapids(_ap|_rio_2s_4s|_sp|_hd)?$

The label itself is an HSD-ES field, not a git field. Each commit carries an
"Hsd-es-id:" trailer, so the article is fetched from the HSD-ES REST API and its
`release` / `release_affected` values are matched against that pattern. This is
the authoritative filter and mirrors what the web tool does.

Commits with no HSD-ES ID (or whose article cannot be read) fall back to a local
heuristic - an explicit "[DMR]" / "[Impacted Platform]" marker, or membership in
the workspace sparse-checkout build scope, which is exactly the set of files the
DMR BIOS build consumes. Those commits are badged in the report so the weaker
evidence is visible.

Automated daily version-bump commits ("Daily Updating Version/ID") are excluded
and reported as a count.
"""

import argparse
import html
import json
import re
import subprocess
import sys
import tempfile
from collections import OrderedDict
from datetime import datetime
from pathlib import Path

WORKSPACE = Path(r"C:\OKS\ServerGen4")

# Repos that contribute to the DMR BIOS: local dir -> remote repo name.
REPOS = OrderedDict(
    [
        ("Intel", "firmware.boot.uefi.iafw.intel"),
        ("FDBin", "firmware.boot.uefi.iafw.fdbinary"),
        ("SvRestricted", "firmware.boot.uefi.iafw.svrestricted"),
    ]
)

HSD_URL = "https://hsdes.intel.com/appstore/article/#/{}"
HSDES_SCRIPT = Path(__file__).with_name("fetch_hsdes.ps1")

# The DMR release label, per the web tool's release-pattern rule set.
DMR_RELEASE = re.compile(r"^bios\.oakstream_diamondrapids(_ap|_rio_2s_4s|_sp|_hd)?$", re.I)
DMR_TAG_PATTERN = re.compile(r"^OAKSTRM\.\d+\.RPB\.\d+\.\w+\.\d+$")

# ---------------------------------------------------------------- local fallback
# Top-level packages that are NOT part of the DMR (Oak Stream) BIOS binary.
NON_DMR_TOP = {
    "TitanLakeBoardPkg", "TitanLakePlatSamplePkg", "TitanLakeFspPkg",
    "TitanLakeOpenBoardPkg", "TitanLakeRestrictedPkg",
    "HammerLakeBoardPkg", "HammerLakePlatSamplePkg", "HammerLakeFspPkg",
    "HammerLakeOpenBoardPkg", "HammerLakeRestrictedPkg",
    "DunlowBoardPkg", "DunlowPlatSamplePkg", "DunlowFspPkg",
    "NovaLakeFspPkg", "ClientFspPkg", "ClientSiliconPkg", "ClientOneSiliconPkg",
    # Separate BIOS binary (SMTVLLE tag series), even though it reuses the
    # Oak Stream open board package.
    "SummitvilleRpPkg",
}
NON_DMR_SUBSCOPE = re.compile(
    r"^OneSiliconPkg/(Product|Fru)/(TitanLake|HammerLake|NovaLake|Dunlow|Ttl|Nvl|Hml)", re.I)
DMR_MARKER = re.compile(r"\bDMR\b|DIAMOND\s*RAPIDS", re.I)
AUTO_COMMIT = re.compile(r"Daily Updating Version/ID", re.I)

PR_LINK = re.compile(r'href="(https://github\.com/[^"]+/pull/\d+)"')


def log(msg=""):
    """Progress goes to stderr so stdout stays just the result path."""
    print(msg, file=sys.stderr, flush=True)


def git(repo, *args, check=True):
    cmd = ["git", "-C", str(WORKSPACE / repo)] + list(args)
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and res.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {repo}:\n{res.stderr}")
    return res.stdout


def tag_exists(repo, tag):
    return bool(git(repo, "tag", "--list", tag, check=False).strip())


def workspace_repos():
    """Every git repo directly under the workspace root, plus the root itself."""
    repos = []
    if (WORKSPACE / ".git").exists():
        repos.append(".")
    for child in sorted(WORKSPACE.iterdir()):
        if child.is_dir() and (child / ".git").exists():
            repos.append(child.name)
    return repos


def sync_workspace():
    """Sync the whole ServerGen4 workspace: fetch every repo, fast-forward each
    one onto its own upstream, and pull tags (the release note ranges over tags).

    Deliberately conservative - a repo is only fast-forwarded, never rebased or
    reset, and a detached HEAD or a branch with no upstream is left untouched, so
    local/PR work is never disturbed.
    """
    repos = workspace_repos()
    log(f"== sync {WORKSPACE}  ({len(repos)} repos)")
    for repo in repos:
        name = repo if repo != "." else WORKSPACE.name
        branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD", check=False).strip()

        res = subprocess.run(["git", "-C", str(WORKSPACE / repo),
                              "fetch", "origin", "--prune", "--tags", "--force"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace")
        if res.returncode != 0:
            log(f"[warn] {name}: fetch failed: {res.stderr.strip().splitlines()[:1]}")

        upstream = git(repo, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}",
                       check=False).strip()
        if branch == "HEAD" or not upstream:
            why = "detached HEAD" if branch == "HEAD" else f"{branch} has no upstream"
            log(f"[keep] {name}: {why} - fetched only")
            continue

        before = git(repo, "rev-parse", "--short", "HEAD", check=False).strip()
        res = subprocess.run(["git", "-C", str(WORKSPACE / repo), "merge", "--ff-only", upstream],
                             capture_output=True, text=True, encoding="utf-8", errors="replace")
        after = git(repo, "rev-parse", "--short", "HEAD", check=False).strip()
        if res.returncode != 0:
            log(f"[warn] {name}: {branch} cannot fast-forward onto {upstream} "
                f"(diverged or dirty tree); still at {after}")
        elif before == after:
            log(f"[ok]   {name}: {branch} up to date at {after}")
        else:
            n = git(repo, "rev-list", "--count", f"{before}..{after}", check=False).strip()
            log(f"[ok]   {name}: {branch} {before} -> {after} (+{n})")
    log()


def recent_labels(repo="Intel", count=40):
    """Recent DMR daily labels, oldest first, as (label, date) pairs."""
    out = git(repo, "for-each-ref", "--sort=creatordate",
              "--format=%(refname:short)\t%(creatordate:short)", "refs/tags/OAKSTRM*", check=False)
    labels = [tuple(line.split("\t")) for line in out.splitlines()
              if DMR_TAG_PATTERN.match(line.split("\t")[0].strip())]
    return labels[-count:] if count else labels


def resolve_range(from_tag, to_tag, last):
    """Fill in whichever end of the label range was not given explicitly."""
    if not (from_tag and to_tag):
        labels = [l for l, _ in recent_labels(count=0)]
        if not labels:
            sys.exit("no OAKSTRM labels found - sync first so the tags are fetched")
        to_tag = to_tag or labels[-1]
        if not from_tag:
            if to_tag not in labels:
                sys.exit(f"label {to_tag} not found in the workspace")
            i = labels.index(to_tag) - last
            if i < 0:
                sys.exit(f"only {labels.index(to_tag)} label(s) exist before {to_tag}")
            from_tag = labels[i]
    log(f"== range {from_tag} .. {to_tag}\n")
    return from_tag, to_tag


def build_scope(repo):
    """In-scope directory prefixes for this workspace (skip-worktree = out of scope)."""
    scope = set()
    for line in git(repo, "ls-files", "-v", check=False).splitlines():
        if not line or line[0] != "H":
            continue
        path = line[2:].strip() if len(line) > 2 else ""
        if not path:
            continue
        parts = path.split("/")
        for depth in range(1, min(len(parts), 3) + 1):
            scope.add("/".join(parts[:depth]))
    return scope


def path_in_scope(path, scope):
    parts = path.split("/")
    if parts[0] in NON_DMR_TOP or NON_DMR_SUBSCOPE.match(path):
        return False
    for depth in range(min(len(parts), 3), 0, -1):
        if "/".join(parts[:depth]) in scope:
            return True
    return False


def field(body, name):
    m = re.search(rf"^{re.escape(name)}\s*:\s*(.+)$", body, re.M | re.I)
    if m:
        return m.group(1).strip().strip('"')
    m = re.search(rf"^\[{re.escape(name)}\]\s*\n\s*(.+)$", body, re.M | re.I)
    if m:
        return m.group(1).strip().strip('"')
    return ""


def label_map(repo, from_tag, to_tag):
    """Map each commit in the range to the first DMR daily label containing it."""
    tags = [t.strip() for t in git(repo, "for-each-ref", "--sort=creatordate",
                                  "--format=%(refname:short)", "refs/tags/OAKSTRM*").splitlines()
            if DMR_TAG_PATTERN.match(t.strip())]
    if to_tag in tags:
        tags = tags[: tags.index(to_tag) + 1]
    if from_tag in tags:
        tags = tags[tags.index(from_tag) + 1:]

    assigned = {}
    for tag in tags:
        for sha in git(repo, "rev-list", f"{from_tag}..{tag}", check=False).split():
            assigned.setdefault(sha, tag)
    return assigned


def gather(repo, from_tag, to_tag, scope, labels):
    """Return (candidates, auto_count) - every non-automated commit in the range."""
    sep, rec = "\x01", "\x02"
    # Committer date, not author date: it reflects when the change actually
    # landed in this range, which is what a release note is reporting.
    fmt = sep.join(["%H", "%h", "%cd", "%ci", "%an", "%s", "%B"]) + rec
    raw = git(repo, "log", "--no-merges", f"--format={fmt}", "--date=short", f"{from_tag}..{to_tag}")

    out, auto = [], 0
    for chunk in raw.split(rec):
        chunk = chunk.strip("\n")
        if not chunk.strip():
            continue
        parts = chunk.split(sep)
        if len(parts) < 7:
            continue
        full, short, date, iso, author, subject, body = parts[:7]
        subject = subject.strip().strip('"')

        if AUTO_COMMIT.search(subject) or AUTO_COMMIT.search(body):
            auto += 1
            continue

        files = [f for f in git(repo, "show", "--pretty=", "--name-only", full).splitlines() if f.strip()]
        in_scope = [f for f in files if path_in_scope(f, scope)]
        platform = field(body, "Impacted Platform")

        hsd_raw = field(body, "Hsd-es-id")
        hsd_ids = [i for i in re.split(r"[,\s]+", hsd_raw) if i.isdigit()]

        pkg = field(body, "Package/Module") or \
            ", ".join(sorted({f.split("/")[0] for f in (in_scope or files)})[:3])

        out.append({
            "repo": REPOS.get(repo, repo), "repo_dir": repo,
            "sha": full, "short": short, "date": date, "iso": iso,
            "author": author, "subject": subject, "body": body.strip().strip('"'),
            "hsd_ids": hsd_ids, "package": pkg, "platform": platform,
            "in_scope": len(in_scope), "files": len(files),
            "marker_dmr": bool(DMR_MARKER.search(subject)) or bool(DMR_MARKER.search(platform)),
            "label": labels.get(full, ""),
            "hsd": None, "parent": None, "evidence": "",
        })
    return out, auto


def fetch_hsdes(ids, tmpdir, label="articles"):
    """Bulk-fetch HSD-ES articles via the PowerShell helper. Returns {id: fields}."""
    ids = sorted({i for i in ids if i})
    if not ids:
        return {}
    id_file = tmpdir / f"ids_{label}.txt"
    out_file = tmpdir / f"hsdes_{label}.json"
    id_file.write_text("\n".join(ids), encoding="utf-8")

    log(f"[hsdes] fetching {len(ids)} {label}...")
    res = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(HSDES_SCRIPT),
         "-IdFile", str(id_file), "-Out", str(out_file)],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    if not out_file.exists():
        log(f"[hsdes] FAILED: {res.stdout[-500:]}{res.stderr[-500:]}")
        return {}
    data = json.loads(out_file.read_text(encoding="utf-8-sig"))
    ok = sum(1 for v in data.values() if not v.get("error"))
    log(f"[hsdes] got {ok}/{len(ids)} {label}")
    return data


def release_matches(art):
    """True if the article's release / release_affected names the DMR product."""
    for key in ("release", "release_affected"):
        for token in re.split(r"[,\s]+", (art.get(key) or "")):
            if token and DMR_RELEASE.match(token):
                return True
    return False


def classify(candidates, articles, scope_ok_key="in_scope"):
    """Split candidates into DMR changes and non-DMR, using HSD-ES where available."""
    keep, dropped = [], []
    for c in candidates:
        arts = [articles.get(i) for i in c["hsd_ids"]]
        arts = [a for a in arts if a and not a.get("error")]
        c["hsd"] = arts[0] if arts else None

        if arts:
            if any(release_matches(a) for a in arts):
                c["evidence"] = "hsdes"
                keep.append(c)
            else:
                c["drop_reason"] = "HSD-ES release = " + (arts[0].get("release") or "unset")
                dropped.append(c)
            continue

        # No usable HSD-ES article -> local heuristic.
        if c["marker_dmr"] or c[scope_ok_key]:
            c["evidence"] = "heuristic"
            keep.append(c)
        else:
            c["drop_reason"] = "no HSD-ES data and outside DMR build scope"
            dropped.append(c)
    return keep, dropped


# ------------------------------------------------------------------- rendering
def esc(s):
    return html.escape(str(s or ""), quote=True)


def fmt_dt(iso):
    """'2026-08-11 14:05:03 +0800' -> '8/11/2026, 2:05:03 PM'"""
    try:
        dt = datetime.strptime(iso.strip()[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return iso
    return f"{dt.month}/{dt.day}/{dt.year}, {dt.strftime('%I:%M:%S %p').lstrip('0')}"


def hsd_link(i, aria="Open HSDES article"):
    return (f'<a href="{HSD_URL.format(esc(i))}" target="_blank" aria-label="{aria}">\n'
            f'                                            {esc(i)}\n'
            f'                                        </a>')


def detail(label, value_html):
    return f"""                                <div class="detail-item">
                                    <span class="detail-label">{label}</span>
                                    <span class="detail-value">{value_html}</span>
                                </div>"""


def commit_html(c):
    art = c["hsd"] or {}
    parent = c["parent"] or {}
    parent_id = art.get("parent_id") or ""
    subj = art.get("subject") or "integration_step_event"
    parent_subj = parent.get("subject") or "feature"

    details = []
    if art and parent_id:
        graph = (f'{esc(parent_subj)} {esc(parent_id)}    &lt;-- Parent {parent_subj.title()}\n'
                 f'└─&gt; {esc(subj)} {esc(art.get("id"))}')
        details.append(f"""                                <div class="detail-item feature-graph-item">
                                    <span class="detail-label">Feature graph:</span>
                                    <pre class="feature-graph">{graph}</pre>
                                </div>""")
        ptitle = parent.get("title") or ""
        pval = hsd_link(parent_id, "Open feature HSDES article")
        if ptitle:
            pval += f"\n                                         &mdash; {esc(ptitle)}"
        details.append(detail("Parent:", pval))
    if art:
        details.append(detail(f"{esc(subj)} ID:", hsd_link(art.get("id"))))
        if parent_id:
            details.append(detail(f"{esc(parent_subj)} ID:", hsd_link(parent_id)))
        for lbl, key in (("Release:", "release"), ("Release Affected:", "release_affected"),
                         ("Component:", "component"), ("Component Affected:", "component_affected")):
            if art.get(key):
                details.append(detail(lbl, esc(art[key])))
        # The HSD-ES field is usually blank; an unset value means no declared
        # impact, which the web tool renders as "none".
        details.append(detail("Bios interface impact:",
                              esc(art.get("bios_interface_impact") or "none")))
    else:
        details.append(detail("Package/Module:", f'<code>{esc(c["package"])}</code>'))
        if c["platform"]:
            details.append(detail("Impacted Platform:", esc(c["platform"])))
        details.append(detail("HSD-ES:", '<em class="text-muted">no HSD-ES ID in commit message</em>'))

    pr = ""
    m = PR_LINK.search(art.get("code_review_link") or "")
    if m:
        pr = (f'\n                                        <a href="{esc(m.group(1))}" target="_blank" '
              f'class="github-link" aria-label="Open GitHub code review">\n'
              f'                                            <i class="bi bi-github" aria-hidden="true"></i>\n'
              f'                                        </a>')

    # Layout mirrors the release-notes web tool exactly: no avatar, no date, no
    # hash - repo / author / PR link in the meta line and the label in the footer.
    return f"""                <div class="commit-item">


                    <div class="commit-content">
                        <span class="commit-title clickable" data-bs-toggle="modal" data-bs-target="#commitModal" data-commit-title="{esc(c['subject'])}" data-commit-message="{esc(c['body'])}" data-commit-author="{esc(c['author'])}" data-commit-repo="{esc(c['repo'])}">
                            {esc(c['subject'])}
                        </span>

                        <div class="commit-meta">
                            <span class="repo-badge"> <i class="bi bi-database"></i> {esc(c['repo'])}</span>
                            <span class="ms-2"><i class="bi bi-person"></i> {esc(c['author'])}</span>
                            <span class="ms-2">{pr}
                            </span>
                        </div>

                        <div class="commit-details">
{chr(10).join(details)}
                        </div>
                        <div class="commit-footer">
                            <div class="detail-item">
                                <span class="detail-label"><i class="bi bi-tag"></i></span>
                                <span class="detail-value">{esc(c['label'])}</span>

                            </div>
                        </div>
                    </div>
                </div>"""


CSS = """
        .sticky-search { position: sticky; top: 0; z-index: 1020; background: white; border-bottom: 1px solid #dee2e6; padding: 1rem 0; }
        .search-stats { font-size: 0.875rem; color: #6c757d; }
        .generation-info { border-radius: 0.5rem; padding: 1.5rem; margin-bottom: 2rem; }

        /* GitHub-style commit history */
        .commit-list { border: 1px solid #d0d7de; border-radius: 6px; }
        .commit-item {
            border-bottom: 1px solid #d0d7de;
            padding: 16px 16px 16px 56px;
            position: relative;
            transition: background-color 0.15s ease;
            background: white;
        }
        .commit-item:last-child { border-bottom: none; }
        .commit-item:hover { background-color: #f6f8fa; }
        .commit-item.hidden { display: none; }

        .commit-avatar {
            position: absolute;
            left: 16px;
            top: 16px;
            width: 32px;
            height: 32px;
            border-radius: 50%;
            background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
            display: flex;
            align-items: center;
            justify-content: center;
            color: white;
            font-weight: 600;
            font-size: 14px;
            text-transform: uppercase;
            overflow: hidden;
            white-space: nowrap;
        }
        .commit-avatar::first-letter { font-size: 14px; }

        .commit-title {
            font-size: 14px;
            font-weight: 600;
            color: #0969da;
            text-decoration: none;
            line-height: 1.25;
            margin-bottom: 4px;
            display: block;
        }
        .commit-title:hover { text-decoration: underline; }
        .commit-title.clickable { cursor: pointer; }
        .commit-title.clickable:hover { text-decoration: underline; color: #0969da; }

        .commit-meta { font-size: 12px; color: #656d76; margin-bottom: 8px; }

        .commit-details { display: flex; gap: 10px; flex-direction: row; flex-wrap: wrap; }
        .commit-footer { display: flex; gap: 10px; margin-top: 5px; }

        .detail-item { display: flex; align-items: center; font-size: 12px; color: #656d76; }
        .detail-label { margin-right: 2px; }
        .detail-value { color: #24292f; margin-right: 6px; }

        .feature-graph-item { display: block; }
        .feature-graph {
            font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
            font-size: 12px;
            line-height: 1.4;
            background: #f6f8fa;
            border: 1px solid #d0d7de;
            border-radius: 6px;
            padding: 8px 10px;
            margin: 2px 0;
            white-space: pre;
            overflow-x: auto;
            color: #24292f;
        }

        .repo-badge { padding: 2px 6px; }

        .github-link { color: #0969da; text-decoration: none; font-size: 14px; }
        .github-link:hover { text-decoration: underline; }

        .commit-actions { position: absolute; right: 16px; top: 16px; }
"""

JS = """
        // Initialize commit avatars with first letter only
        document.querySelectorAll('.commit-avatar').forEach(avatar => {
            const text = avatar.textContent.trim();
            if (text && text !== '?') { avatar.textContent = text.charAt(0).toUpperCase(); }
        });

        // Handle commit modal population
        document.addEventListener('DOMContentLoaded', function() {
            const commitModal = document.getElementById('commitModal');
            if (commitModal) {
                commitModal.addEventListener('show.bs.modal', function(event) {
                    const button = event.relatedTarget;
                    document.getElementById('modalCommitTitle').textContent = button.getAttribute('data-commit-title') || 'No title available';
                    document.getElementById('modalCommitMessage').textContent = button.getAttribute('data-commit-message') || 'No commit message available';
                    document.getElementById('modalCommitAuthor').textContent = button.getAttribute('data-commit-author') || 'Unknown author';
                    document.getElementById('modalCommitRepo').textContent = button.getAttribute('data-commit-repo') || 'Unknown repository';
                });
            }
        });

        let allCommitItems = document.querySelectorAll(".commit-item");
        let searchInput = document.getElementById("searchInput");
        let searchStats = document.getElementById("searchStats");
        function performSearch() {
            const query = searchInput.value.toLowerCase().trim();
            let visibleCount = 0;
            allCommitItems.forEach(item => {
                if (!query) { item.classList.remove("hidden"); visibleCount++; return; }
                const text = item.textContent.toLowerCase();
                if (text.includes(query)) { item.classList.remove("hidden"); visibleCount++; }
                else { item.classList.add("hidden"); }
            });
            searchStats.textContent = query ? 'Showing ' + visibleCount + ' of ' + allCommitItems.length + ' commits' : 'Showing ' + allCommitItems.length + ' commits';
        }
        function clearSearch() { searchInput.value = ""; performSearch(); searchInput.focus(); }
        searchInput.addEventListener("input", performSearch);
        searchInput.addEventListener("keyup", function(event) { if (event.key === "Escape") clearSearch(); });
        document.addEventListener("keydown", function(event) { if (event.ctrlKey && event.key === "k") { event.preventDefault(); searchInput.focus(); } });
"""


def render(from_tag, to_tag, commits, per_repo, totals, generated):
    commits = sorted(commits, key=lambda c: c["iso"], reverse=True)
    with_hsd = sum(1 for c in commits if c["evidence"] == "hsdes")

    dates = sorted(c["iso"] for c in commits)
    date_range = f"{fmt_dt(dates[0])} - {fmt_dt(dates[-1])}" if dates else "n/a"

    active = [r for r, d in per_repo.items() if d["kept"]]
    badges = "\n".join(
        f'                        <span class="badge bg-light text-dark me-1">{esc(REPOS[r])}</span>'
        for r in active) or '                        <span class="badge bg-light text-dark me-1">none</span>'

    items = "\n".join(commit_html(c) for c in commits) or \
        '                <div class="commit-item"><em>No DMR changes in this range.</em></div>'

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Release Notes - Generated {esc(generated)}</title>
    <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/css/bootstrap.min.css" rel="stylesheet">
    <!-- Bootstrap Icons -->
    <link href="https://cdn.jsdelivr.net/npm/bootstrap-icons@1.10.5/font/bootstrap-icons.css" rel="stylesheet">
    <style>{CSS}    </style>
</head>
<body>
    <div class="container-fluid">
        <div class="generation-info">
            <h1 class="h3 mb-3">\N{ROCKET} Release Notes Report</h1>
            <div class="row">
                <div class="col-md-6">
                    <p class="mb-1"><strong>Generated:</strong> {esc(generated)}</p>
                    <p class="mb-1"><strong>Total Commits:</strong> {len(commits)}</p>
                    <p class="mb-1"><strong>Commits with HSD Data:</strong> {with_hsd}</p>
                </div>
                <div class="col-md-6">
                    <p class="mb-1"><strong>Date Range:</strong> {esc(date_range)}</p>
                    <p class="mb-1"><strong>Repositories:</strong> {len(active)}</p>
                    <div class="mt-2">
{badges}
                    </div>
                </div>
            </div>
            <p class="mb-1 mt-2"><strong>From Label:</strong> {esc(from_tag)} <strong>To Label:</strong> {esc(to_tag)}</p>
        </div>
        <div class="sticky-search">
            <div class="row align-items-center">
                <div class="col-md-8">
                    <div class="input-group">
                        <span class="input-group-text">\N{LEFT-POINTING MAGNIFYING GLASS}</span>
                        <input type="text" class="form-control" id="searchInput" placeholder="Search commits by title, message, author, HSD ID, or repository (ctrl + k)...">
                        <button class="btn btn-outline-secondary" type="button" onclick="clearSearch()">Clear</button>
                    </div>
                </div>
                <div class="col-md-4">
                    <div class="search-stats">
                        <span id="searchStats">Showing {len(commits)} commits</span>
                    </div>
                </div>
            </div>
        </div>



        <div id="commitsList">
            <div class="commit-list">
{items}
            </div>
        </div>
    </div>

    <!-- Commit Message Modal -->
    <div class="modal fade" id="commitModal" tabindex="-1" aria-labelledby="commitModalLabel" aria-hidden="true">
        <div class="modal-dialog modal-lg modal-dialog-scrollable">
            <div class="modal-content">
                <div class="modal-header">
                    <h5 class="modal-title" id="commitModalLabel">Commit Details</h5>
                    <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
                </div>
                <div class="modal-body">
                    <div class="mb-3">
                        <h6 class="text-muted mb-1">Title</h6>
                        <p id="modalCommitTitle" class="fw-bold mb-3"></p>
                    </div>
                    <div class="mb-3">
                        <h6 class="text-muted mb-1">Message</h6>
                        <pre id="modalCommitMessage" class="bg-light p-3 rounded" style="white-space: pre-wrap; font-family: 'Courier New', monospace; font-size: 0.875rem; "></pre>
                    </div>
                    <div class="row">
                        <div class="col-md-6">
                            <h6 class="text-muted mb-1">Author</h6>
                            <p id="modalCommitAuthor"></p>
                        </div>
                        <div class="col-md-6">
                            <h6 class="text-muted mb-1">Repository</h6>
                            <p id="modalCommitRepo"></p>
                        </div>
                    </div>
                </div>
                <div class="modal-footer">
                    <button type="button" class="btn btn-secondary" data-bs-dismiss="modal">Close</button>
                </div>
            </div>
        </div>
    </div>

    <script src="https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/js/bootstrap.bundle.min.js"></script>
    <script>{JS}    </script>
</body>
</html>
"""


def normalize_label(text):
    """Accept a full label or any unambiguous short form.

    'OAKSTRM.0.RPB.0038.D.09' | '0038.D.09' | '38.D.9' | '38.D09'  ->  full label
    """
    text = (text or "").strip()
    if DMR_TAG_PATTERN.match(text):
        return text
    m = re.match(r"^(?:OAKSTRM\.)?(?:(\d+)\.)?(?:RPB\.)?(\d+)\.?([A-Za-z])\.?(\d+)$", text)
    if not m:
        sys.exit(f"cannot read '{text}' as a BIOS label - use e.g. 0038.D.09 or "
                 f"OAKSTRM.0.RPB.0038.D.09")
    gen, build, kind, seq = m.group(1) or "0", m.group(2), m.group(3).upper(), m.group(4)
    return f"OAKSTRM.{gen}.RPB.{int(build):04d}.{kind}.{int(seq):02d}"


def main():
    ap = argparse.ArgumentParser(
        description="Sync the ServerGen4 workspace and generate a DMR BIOS release note (HTML).",
        epilog="example:  python generate_bios_release_note.py 0038.D.09 0038.D.12",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("labels", nargs="*", metavar="LABEL",
                    help="the two BIOS versions: FROM TO (e.g. 0038.D.09 0038.D.12)")
    ap.add_argument("--from-tag", help="baseline BIOS label (alternative to positional FROM)")
    ap.add_argument("--to-tag", help="release BIOS label (alternative to positional TO)")
    ap.add_argument("--last", type=int, default=1, metavar="N",
                    help="with no FROM given, span the N labels before TO (default 1)")
    ap.add_argument("--no-sync", action="store_true", help="skip the workspace sync")
    ap.add_argument("--list-labels", nargs="?", type=int, const=30, metavar="N",
                    help="print the N most recent BIOS labels and exit")
    ap.add_argument("--out", help="output HTML path")
    ap.add_argument("--workspace", help="ServerGen4 workspace root")
    ap.add_argument("--no-hsdes", action="store_true",
                    help="skip HSD-ES enrichment and use the local heuristic only")
    args = ap.parse_args()

    # The report and the console log both contain non-cp1252 characters.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass

    global WORKSPACE
    if args.workspace:
        WORKSPACE = Path(args.workspace)
    if not WORKSPACE.exists():
        sys.exit(f"workspace not found: {WORKSPACE}  (pass --workspace)")

    if len(args.labels) > 2:
        ap.error("give at most two labels: FROM TO")
    from_tag = args.from_tag or (args.labels[0] if len(args.labels) == 2 else None)
    to_tag = args.to_tag or (args.labels[-1] if args.labels else None)

    if not args.no_sync:
        sync_workspace()

    if args.list_labels is not None:
        for label, date in recent_labels(count=args.list_labels):
            print(f"{date}  {label}")
        return

    from_tag, to_tag = resolve_range(
        normalize_label(from_tag) if from_tag else None,
        normalize_label(to_tag) if to_tag else None,
        args.last)
    args.from_tag, args.to_tag = from_tag, to_tag

    tmpdir = Path(tempfile.mkdtemp(prefix="dmr_rn_"))
    per_repo, candidates, totals = OrderedDict(), [], {"raw": 0, "auto": 0, "dropped": 0}

    for repo in REPOS:
        if not (WORKSPACE / repo).exists():
            log(f"[skip] {repo}: not present in workspace")
            continue
        branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()

        if not tag_exists(repo, args.from_tag) or not tag_exists(repo, args.to_tag):
            log(f"[skip] {repo}: label range not present in this repo")
            per_repo[repo] = {"branch": branch, "range": "label(s) not in repo", "total": 0, "kept": 0}
            continue

        scope = build_scope(repo)
        labels = label_map(repo, args.from_tag, args.to_tag)
        cands, auto = gather(repo, args.from_tag, args.to_tag, scope, labels)
        total = int(git(repo, "rev-list", "--no-merges", "--count",
                        f"{args.from_tag}..{args.to_tag}").strip() or 0)

        totals["raw"] += total
        totals["auto"] += auto
        candidates.extend(cands)
        per_repo[repo] = {
            "branch": branch, "total": total, "kept": 0,
            "range": f'{git(repo, "rev-parse", "--short", args.from_tag).strip()}..'
                     f'{git(repo, "rev-parse", "--short", args.to_tag).strip()}',
        }
        log(f"[{repo}] {total} in range, {auto} auto-bump, {len(cands)} candidates")

    articles = {}
    if not args.no_hsdes:
        articles = fetch_hsdes({i for c in candidates for i in c["hsd_ids"]}, tmpdir, "articles")

    kept, dropped = classify(candidates, articles)
    totals["dropped"] = len(dropped)

    # Second pass: parent features for the feature graph.
    if articles:
        parents = fetch_hsdes({(c["hsd"] or {}).get("parent_id") for c in kept}, tmpdir, "parents")
        for c in kept:
            pid = (c["hsd"] or {}).get("parent_id")
            if pid and pid in parents and not parents[pid].get("error"):
                c["parent"] = parents[pid]

    for c in kept:
        per_repo[c["repo_dir"]]["kept"] += 1

    log(f"\n=> {len(kept)} DMR changes kept, {len(dropped)} dropped, {totals['auto']} auto-bump")
    for c in dropped:
        log(f"   [drop] {c['short']} {c['subject'][:60]} :: {c.get('drop_reason', '')}")

    now = datetime.now()
    generated = f"{now.month}/{now.day}/{now.year}, {now.strftime('%I:%M:%S %p').lstrip('0')}"
    # Both ends go in the name: two different ranges can share a to-label, and
    # naming on the to-label alone silently overwrote the earlier report.
    short_to = args.to_tag.split("RPB.")[-1]
    out = Path(args.out) if args.out else \
        Path(f"DMR_BIOS_Release_Note_{args.from_tag}_to_{short_to}.html")
    out.write_text(render(args.from_tag, args.to_tag, kept, per_repo, totals, generated),
                   encoding="utf-8")
    print(f"\nWrote {out.resolve()}")


if __name__ == "__main__":
    main()
