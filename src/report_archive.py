"""
Index the archived weekly SWEET reports for the explorer's "Report archive" panel.

The reports, tables and figures live in a separate GitHub repository
(C.REPORTS_REPO). This module lists that repository and groups its files by
report date, so the explorer can link straight to each file.

Sources, first that works:
    1. GitHub API (one call: git/trees/<branch>?recursive=1). Set GITHUB_TOKEN
       to lift the 60 requests/hour anonymous limit (not needed for daily use).
    2. A local clone of the reports repo (C.REPORTS_LOCAL), if set and present.
    3. The last good index, cached at C.REPORTS_CACHE.
If none works the explorer is built without the archive panel.

Expected layout (both WY2025 and WY2026 styles are handled):
    WY<yyyy>/[Reports/]<...>_<yyyymmdd>.pdf                  weekly report
    WY<yyyy>/{Tables,CSV_Tables,PDF_Tables}/<yyyymmdd>_*     tables
    WY<yyyy>/Figures/<yyyymmdd>_Figures[_<set>].zip          figures
Files without an 8-digit date in the name are ignored.

Usage (check what the panel will show):  python -m src.report_archive
"""
import json
import os
import re
import urllib.request
from collections import defaultdict
from pathlib import Path
from urllib.parse import quote

from src import config as C

DATE_RE = re.compile(r"(20\d{2})(\d{2})(\d{2})")
TABLE_DIRS = {"tables", "csv_tables", "pdf_tables"}


# ---------------------------------------------------------------------------
# listing
# ---------------------------------------------------------------------------
def _from_api(repo, branch, timeout=20):
    url = f"https://api.github.com/repos/{repo}/git/trees/{quote(branch)}?recursive=1"
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": "SWEET-build-web"})
    tok = os.environ.get("GITHUB_TOKEN")
    if tok:
        req.add_header("Authorization", f"Bearer {tok}")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        tree = json.load(r)
    if tree.get("truncated"):
        raise RuntimeError("GitHub returned a truncated tree listing")
    return [(t["path"], int(t.get("size") or 0)) for t in tree["tree"] if t["type"] == "blob"]


def _from_dir(root):
    root = Path(root)
    return [(p.relative_to(root).as_posix(), p.stat().st_size)
            for p in root.rglob("*") if p.is_file() and ".git" not in p.relative_to(root).parts]


# ---------------------------------------------------------------------------
# classification
# ---------------------------------------------------------------------------
def _nice(tokens):
    """['SWE', 'Elevation', 'Maps', 'II'] -> 'SWE elevation maps II'."""
    out = [t if (t.isupper() and len(t) > 1) or t in ("I", "II", "III", "IV") else t.lower()
           for t in tokens if t]
    s = " ".join(out)
    return s[:1].upper() + s[1:]


def _classify(path):
    """-> (wy, iso_date, kind, label, sort_key) or None."""
    parts = path.split("/")
    m_wy = re.fullmatch(r"WY(\d{4})", parts[0])
    m_d = DATE_RE.search(parts[-1])
    if not m_wy or not m_d or len(parts) < 2:
        return None
    y, mo, _ = (int(g) for g in m_d.groups())
    iso = "-".join(m_d.groups())
    wy = y + 1 if mo >= 10 else y                  # water year (Oct 1 - Sep 30) from the date itself
    if wy != int(m_wy.group(1)):
        print(f"report archive: {path} is in {parts[0]} but its date falls in WY{wy}; listed under WY{wy}")
    name, folder = parts[-1], (parts[-2].lower() if len(parts) > 2 else "")
    stem, ext = os.path.splitext(name)
    ext = ext.lower().lstrip(".")
    rest = stem[m_d.end():].strip("_ ")            # text after the date, e.g. "Figures_SWE_Maps_I"

    if ext == "pdf" and folder in ("", "reports"):
        return wy, iso, "report", "Report (PDF)", 0
    if folder in TABLE_DIRS:
        if ext == "xlsx":
            return wy, iso, "tables", "Excel", 0
        if ext == "zip":
            kind = "CSV" if "csv" in rest.lower() else "PDF" if "pdf" in rest.lower() else "Tables"
            return wy, iso, "tables", f"{kind} (zip)", 1 if kind == "CSV" else 2
        m_t = re.search(r"table\s*_?(\d+)", rest, re.I)
        if m_t:
            return wy, iso, "tables", f"Table {m_t.group(1)} ({ext.upper()})", 10 + int(m_t.group(1))
        return wy, iso, "tables", _nice(rest.split("_")) or ext.upper(), 50
    if folder == "figures":
        toks = [t for t in rest.split("_") if t.lower() != "figures"]
        return wy, iso, "figures", _nice(toks) or "All figures", 0 if not toks else 1
    return wy, iso, "other", name, 0


def _url(repo, branch, path, kind, ext):
    # PDFs and CSVs open in GitHub's viewer; everything else downloads directly
    how = "blob" if ext in ("pdf", "csv") else "raw"
    return f"https://github.com/{repo}/{how}/{quote(branch)}/{quote(path, safe='/')}"


def build_index(files, repo=None, branch=None):
    """files: [(path, size_bytes)] -> list of reports in date order (oldest first), so
    each water year runs October -> September."""
    repo, branch = repo or C.REPORTS_REPO, branch or C.REPORTS_BRANCH
    by_date = defaultdict(lambda: {"report": [], "tables": [], "figures": [], "other": []})
    wy_of = {}
    for path, size in files:
        c = _classify(path)
        if not c:
            continue
        wy, iso, kind, label, key = c
        ext = path.rsplit(".", 1)[-1].lower()
        f = {"l": label, "u": _url(repo, branch, path, kind, ext), "z": size, "x": ext}
        if kind == "figures":
            # CORS-enabled URL: the explorer fetches a date's figure zips and merges them
            # into one download (github.com/.../raw/... redirects without CORS headers)
            f["f"] = f"https://raw.githubusercontent.com/{repo}/{quote(branch)}/{quote(path, safe='/')}"
        by_date[iso][kind].append((key, label, f))
        wy_of[iso] = wy
    out = []
    for iso in sorted(by_date):
        g = by_date[iso]
        rec = {"d": iso, "wy": wy_of[iso]}
        for kind in ("report", "tables", "figures", "other"):
            if g[kind]:
                rec[kind] = [f for _, _, f in sorted(g[kind], key=lambda t: (t[0], t[1]))]
        out.append(rec)
    return out


def load(verbose=True):
    """Archive index for build_web; never raises. Returns (reports, source_text)."""
    repo, branch = C.REPORTS_REPO, C.REPORTS_BRANCH
    if not repo:
        return [], "disabled"
    cache = Path(C.REPORTS_CACHE)
    attempts = [("GitHub API", lambda: _from_api(repo, branch))]
    if C.REPORTS_LOCAL and Path(C.REPORTS_LOCAL).is_dir():
        attempts.append((f"local clone {C.REPORTS_LOCAL}", lambda: _from_dir(C.REPORTS_LOCAL)))
    for name, fn in attempts:
        try:
            idx = build_index(fn(), repo, branch)
        except Exception as e:                       # network down, rate limit, ...
            if verbose:
                print(f"report archive: {name} failed ({e})")
            continue
        if idx:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(idx, separators=(",", ":")), encoding="utf-8")
            return idx, name
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8")), f"cache {cache.name}"
    return [], "unavailable"


if __name__ == "__main__":
    idx, src = load()
    print(f"{len(idx)} report dates from {src}")
    for r in idx:
        n = {k: len(r.get(k, [])) for k in ("report", "tables", "figures", "other")}
        print(f"  WY{r['wy']} {r['d']}  report {n['report']}  tables {n['tables']}  "
              f"figures {n['figures']}" + (f"  other {n['other']}" if n["other"] else ""))
