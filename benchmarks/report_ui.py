"""Generate offline HTML evidence pages from normalized benchmark results."""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from html import escape
import json
import math
from pathlib import Path, PurePosixPath
import re
from shutil import copyfile
from urllib.parse import quote, urlsplit


ASSETS = Path(__file__).with_name("report_assets")
STATUSES = ("pass", "fail", "unknown")
LABELS = {"pass": "Passed", "fail": "Failed", "unknown": "Unscored"}


def _e(value):
    return escape(str(value if value is not None else ""), quote=True)


def _status(value):
    if value is True:
        return "pass"
    if value is False:
        return "fail"
    if value is None:
        return "unknown"
    raise ValueError("Case 'passed' must be true, false or null")


def _counts(cases):
    return Counter(_status(c["passed"]) for c in cases)


def _rate(counts):
    scored = counts["pass"] + counts["fail"]
    return f'{counts["pass"] * 100 / scored:.1f}'.rstrip("0").rstrip(".") + "%" if scored else "—"


def _display(value):
    if isinstance(value, str):
        return _e(value).replace("\r", "&#13;")
    return _e(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False))


def _evidence_url(value):
    if not isinstance(value, str) or not value or re.search(r'[\x00-\x20\\<>"]', value):
        return ""
    parts = urlsplit(value)
    if parts.scheme or parts.netloc or parts.path.startswith("/") or not parts.path:
        return ""
    if PurePosixPath(parts.path).suffix.lower() not in {".json", ".jsonl", ".csv", ".txt", ".md", ".tsv"}:
        return ""
    return _e(value)


def _date_label(raw):
    try:
        stamp = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        return stamp.strftime("%d %b %Y")
    except ValueError:
        return str(raw) if raw else "Date unavailable"


def _icon(name):
    paths = {
        "overview": "M3 3h8v8H3z M14 3h7v5h-7z M3 14h8v7H3z M14 11h7v10h-7z",
        "case": "M4 5h16v14H4z M4 9h16 M7 7h.1 M10 7h.1",
        "layers": "m12 3 9 5-9 5-9-5z M3 12l9 5 9-5 M3 16l9 5 9-5",
        "arrow": "M4 12h15 M13 6l6 6-6 6",
        "search": "M16 10a6 6 0 1 1-12 0 6 6 0 0 1 12 0 M15 15l5 5",
        "calendar": "M4 6h16v15H4z M8 3v6 M16 3v6 M4 11h16",
        "check": "m4 12 5 5L20 6",
        "chart": "M3 3v17h18 M7 16V9 M12 16V5 M17 16v-4",
        "file": "M5 3h9l5 5v13H5z M14 3v6h5 M8 13h8 M8 16h6",
        "download": "M12 3v12 m-5-5 5 5 5-5 M4 16v5h16v-5",
        "menu": "M4 6h16 M4 12h16 M4 18h16",
    }
    return (f'<svg aria-hidden="true" class="icon" viewBox="0 0 24 24"><path d="{paths[name]}"/>'
            '</svg>')


def _stack(counts):
    total = sum(counts.values())
    parts = []
    for key in STATUSES:
        if counts[key]:
            parts.append(f'<i class="segment {key}" style="width:{counts[key] * 100 / total:.5f}%"></i>')
    return '<span class="stack" aria-hidden="true">' + "".join(parts) + "</span>"


def _pill(status, text=None):
    return f'<span class="pill {status}"><i></i>{_e(text or LABELS[status])}</span>'


def _rollup(counts):
    if counts["fail"]:
        return "fail", "Has failures"
    if counts["unknown"] and counts["pass"]:
        return "unknown", "Partially scored"
    if counts["pass"]:
        return "pass", "Passed"
    return "unknown", "Unscored"


def _summary(counts, first):
    labels = [first,
              (f'{sum(counts.values()):,}', "Recorded cases", "case"),
              (f'{counts["fail"]:,}', "Failed cases", "chart"),
              (_rate(counts), "Pass rate", "check")]
    cells = "".join(f'<div class="stat"><span>{_icon(icon)}{_e(label)}</span><b>{_e(value)}</b></div>'
                    for value, label, icon in labels)
    return f'<section class="stats" aria-label="Recorded outcomes">{cells}</section>'


def _sidebar(groups, active=None):
    links = []
    for key, n in groups.items():
        current = ' aria-current="true"' if key == active else ""
        links.append(f'<a class="family" href="index.html?group={_e(_query(key))}"{current}>'
                     f'<span>{_e(key)}</span><small>{n}</small></a>')
    return f'''<aside class="sidebar" id="sidebar"><a href="index.html" class="brand" aria-label="Factory Benchmarks overview"><span class="mark" aria-hidden="true"><i></i><i></i><i></i></span><span>Factory <b>Bench</b></span></a><nav aria-label="Reports"><a href="index.html" class="nav-overview">{_icon("overview")} Overview</a><div class="sidebar-label">Benchmark groups</div><div class="families">{"".join(links)}</div></nav></aside>'''


def _query(value):
    return quote(str(value), safe="")


def _page(title, content, groups, meta, detail=False, group=None):
    trail = ('<a href="index.html">Benchmarks</a><i>/</i><span>Report</span>' if detail
             else '<span>Benchmarks</span><i>/</i><span>Overview</span>')
    date = _date_label(meta.get("generated_at"))
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light"><title>{_e(title)} · Factory Bench</title><link rel="stylesheet" href="assets/bench.css"><script defer src="assets/bench.js"></script></head>
<body data-page="{'detail' if detail else 'overview'}"><a class="skip" href="#main">Skip to results</a><div class="shell">{_sidebar(groups, group)}<div class="workspace"><header class="top"><button class="mobile-nav" id="nav-toggle" aria-label="Toggle report navigation" aria-controls="sidebar" aria-expanded="false">{_icon("menu")}</button><div class="crumb">{trail}</div><time title="{_e(meta.get('generated_at'))}">{_icon("calendar")} {_e(date)}</time></header><main id="main" tabindex="-1">{content}</main></div></div></body></html>'''


def _dashboard(reports, groups, meta):
    totals = Counter()
    by_group = {g: Counter() for g in groups}
    rows = []
    for report in reports:
        cs = _counts(report["cases"])
        totals.update(cs)
        group = report["group"]
        by_group[group].update(cs)
        status, label = _rollup(cs)
        rows.append(f'''<tr data-report data-group="{_e(group)}" data-status="{status}" data-unscored="{int(bool(cs["unknown"]))}"><th scope="row"><a class="report-link" href="{_e(report["slug"])}.html">{_e(report["title"])} {_icon("arrow")}</a></th><td>{_e(group)}</td><td class="num">{len(report["cases"]):,}</td><td class="num">{_rate(cs)}</td><td>{_pill(status, label)}</td></tr>''')
    rank = sorted(by_group, key=lambda k: -sum(by_group[k].values()))
    largest = max([sum(c.values()) for c in by_group.values()] + [1])
    group_rows = []
    for g in rank:
        c = by_group[g]
        n = sum(c.values())
        explanation = f'{g} · {c["pass"]} passed, {c["fail"]} failed, {c["unknown"]} unscored'
        group_rows.append(f'<button class="group-bar" data-group-select="{_e(g)}" title="{_e(explanation)}" aria-label="{_e(explanation)}. Show benchmarks."><span>{_e(g)}</span><span class="track"><span class="scaled" style="--size:{100 * n / largest:.4f}%">{_stack(c)}</span></span><b class="num" data-cases="{n:,}" data-rate="{_rate(c)}">{n:,}</b></button>')
    legend = "".join(f'<span><i class="key {k}"></i>{LABELS[k]}</span>' for k in STATUSES)
    opts = "".join(f'<option value="{_e(g)}">{_e(g)}</option>' for g in groups)
    titles = {r["slug"]: r["title"] for r in reports}
    featured = " ".join(f'<a class="action" href="{slug}.html">{_e(label)}</a>'
                        for slug, label in (("lineage", "GraphRAG lineage"), ("short-memory", "Short-term memory"),
                                            ("episodic-memory", "Episodic memory"), ("swarm", "Agent swarm"))
                        if slug in titles)
    content = f'''<div class="pageheading"><div class="eyebrow"><i></i> EVALUATION SUITE</div><h1>Benchmark overview</h1><p>The totals count cases on each report. Some reports reuse the same prompts. Pass rates exclude unscored observations.</p><div class="heading-actions">{featured}</div></div>
{_summary(totals, (f"{len(reports):,}", "Benchmarks", "layers"))}
<section class="chart-panel"><header><div><div class="eyebrow dark">OUTCOME DISTRIBUTION</div><h2>Cases by group</h2></div><div class="switch" role="group" aria-label="Chart scale"><button data-scale="count" aria-pressed="true">Count</button><button data-scale="rate" aria-pressed="false">Share</button></div></header><div class="chart-scroll" id="group-chart">{"".join(group_rows) or '<p>No cases recorded.</p>'}</div><footer><div class="legend">{legend}</div><span id="chart-caption">Bar length shows case count.</span></footer></section>
<section class="card" id="inventory"><div class="cardhead"><div><h2>Benchmark reports</h2><p>Pass rate uses scored cases. Each benchmark defines its own expectations.</p></div></div><div class="toolbar"><label class="search">{_icon("search")}<input id="search" type="search" aria-label="Search benchmark reports" placeholder="Find a benchmark…"><kbd>/</kbd></label><label><span class="sr">Filter by group</span><select id="group-filter"><option value="">All groups</option>{opts}</select></label><label><span class="sr">Filter by outcome</span><select id="report-filter"><option value="">All outcomes</option><option value="pass">Passed</option><option value="fail">Has failures</option><option value="unknown">Includes unscored</option></select></label></div><div class="tablewrap"><table><thead><tr><th scope="col">Benchmark</th><th scope="col">Group</th><th scope="col">Cases</th><th scope="col">Pass rate</th><th scope="col">Outcome</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div><p class="empty" id="no-results" hidden>No benchmarks match these filters.</p><div class="tablefoot"><span aria-live="polite" id="row-count">{len(reports)} benchmarks</span><button class="textbtn" id="clear-filters">Clear filters</button></div></section>
{_run_line(meta)}'''
    return _page("Benchmark overview", content, groups, meta)


def _run_line(meta):
    return (f'<p class="runline">Report run <code>{_e(meta.get("run_id", ""))}</code>'
            f'<span>Generated {_e(meta.get("generated_at", ""))}</span></p>')


def _metric_panel(metrics):
    if not metrics:
        return ""
    max_by_unit = {}
    for metric in metrics:
        value = metric["value"]
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            unit = str(metric.get("unit", ""))
            max_by_unit[unit] = max(max_by_unit.get(unit, 0), abs(value))
    entries = []
    for metric in metrics:
        unit, value = str(metric.get("unit", "")), metric["value"]
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            size = (abs(value) / max_by_unit[unit] * 100) if max_by_unit[unit] else 0
            bar = f'<span class="metric-track"><i style="width:{size:.3f}%"></i></span>'
        else:
            bar = ""
        entries.append(f'<li><span>{_e(metric["label"])}</span><strong>{_display(value)} <small>{_e(unit)}</small></strong>{bar}</li>')
    return '<section class="card metric-panel"><h2>Measured indicators</h2><p>Bars use absolute magnitude and are scaled within each unit.</p><ul class="metrics">' + "".join(entries) + '</ul></section>'



def _paired_panel(cases):
    pairs = []
    for case in cases:
        baseline = case.get("baseline")
        if isinstance(baseline, dict) and type(baseline.get("passed")) is bool and type(case["passed"]) is bool:
            pairs.append((baseline["passed"], case["passed"]))
    if not pairs:
        return ""
    n = len(pairs)
    base = sum(a for a, _ in pairs)
    current = sum(b for _, b in pairs)
    gained = sum(not a and b for a, b in pairs)
    lost = sum(a and not b for a, b in pairs)
    names = (("Baseline", base), ("Component enabled", current))
    lines = "".join(
        f'<li><span>{label}</span><span class="pair-track" aria-hidden="true"><i style="width:{100 * count / n:.3f}%"></i></span><strong>{count} / {n}</strong></li>'
        for label, count in names
    )
    return (f'<section class="card paired"><h2>Paired comparison</h2>'
            f'<p>Same {n} scored cases in both conditions. {gained} gained a pass and {lost} lost a pass.</p>'
            f'<ul>{lines}</ul></section>')


def _scorecard_notes(report):
    sections = []
    for key, heading in (("findings", "What the cases show"), ("anti_patterns", "Anti-patterns"),
                         ("measurement_notes", "Measurement scope")):
        notes = report.get(key, ())
        if not notes:
            continue
        items = []
        for entry in notes if isinstance(notes, list) else [notes]:
            if isinstance(entry, dict):
                observation = entry.get("finding") or entry.get("pattern")
                if observation:
                    detail = entry.get("observable", "")
                    ids = entry.get("cases") or [entry.get("case")]
                    references = ", ".join(str(i) for i in ids if i)
                    entry = " ".join(x for x in [observation, detail, f"({references})" if references else ""] if x)
            items.append(f"<li>{_display(entry)}</li>")
        sections.append(f"<h3>{_e(heading)}</h3><ul>{''.join(items)}</ul>")
    sources = []
    raw_profile = _evidence_url(report.get("profile_url"))
    if raw_profile:
        sources.append(f'<a href="{raw_profile}">Download profile samples</a>')
    for slug, title in report.get("related", []):
        if re.fullmatch(r"[a-z0-9][a-z0-9_-]*", slug):
            sources.append(f'<a href="{_e(slug)}.html">{_e(title)}</a>')
    if sources:
        sections.append('<p>' + ' · '.join(sources) + '</p>')
    if not sections:
        return ""
    return '<section class="card methods"><h2>Component scorecard</h2>' + ''.join(sections) + '</section>'


def _case_rows(cases):
    tiles, rows = [], []
    for i, case in enumerate(cases, 1):
        state = _status(case["passed"])
        name = _e(case["name"])
        tiles.append(f'<a class="tile {state}" href="#case-{i}" data-case-link="{i}" data-status="{state}" aria-label="Case {i}: {name}, {LABELS[state]}" title="{name} · {LABELS[state]}">{i}</a>')
        details = []
        for key, label in (("input", "Input / setup"), ("expected", "Expected"), ("actual", "Observed")):
            details.append(f'<div class="payload"><h4>{label}</h4><pre>{_display(case.get(key))}</pre></div>')
        baseline = case.get("baseline")
        if baseline is not None:
            details.append(f'<div class="payload baseline"><h4>Baseline comparison</h4><pre>{_display(baseline)}</pre></div>')
        extra = {k: v for k, v in case.items() if k not in {"name", "input", "expected", "actual", "baseline", "passed"}}
        if extra:
            details.append(f'<div class="payload"><h4>Recorded context</h4><pre>{_display(extra)}</pre></div>')
        rows.append(f'<details class="case" id="case-{i}" data-status="{state}"><summary><span class="idx">{i:02d}</span><strong>{name}</strong>{_pill(state)}<span class="chev" aria-hidden="true">⌄</span></summary><div class="casebody">{"".join(details)}</div></details>')
    return "".join(tiles), "".join(rows)


def _detail(report, groups, meta):
    cases = report["cases"]
    counts = _counts(cases)
    status, label = _rollup(counts)
    tiles, records = _case_rows(cases)
    evidence = _evidence_url(report.get("evidence_url"))
    evidence_link = f'<a class="action" href="{evidence}">{_icon("file")} Evidence file</a>' if evidence else ""
    filters = "".join(f'<button aria-pressed="false" data-case-filter="{key}"><i class="key {key}"></i>{LABELS[key]} <b>{counts[key]}</b></button>' for key in STATUSES)
    content = f'''<div class="pageheading"><div class="eyebrow"><i></i>{_e(report["group"])}</div><h1>{_e(report["title"])}</h1><div class="heading-actions">{_pill(status,label)}{evidence_link}<a href="index.html" class="textbtn">All benchmarks</a></div></div>
{_summary(counts,(f'{counts["pass"]:,}',"Passed cases","layers"))}
<section class="chart-panel"><header><div><div class="eyebrow dark">CASE OUTCOMES</div><h2>Result map</h2></div><span class="chart-note">Select a case to inspect its evidence</span></header><div class="tile-wrap">{tiles or '<p>No cases recorded.</p>'}</div><footer><div class="case-filters" role="group" aria-label="Filter case outcomes"><button aria-pressed="true" data-case-filter="all">All <b>{len(cases)}</b></button>{filters}</div></footer></section>
{_paired_panel(cases)}{_metric_panel(report.get("metrics", []))}{_scorecard_notes(report)}
<section class="card evidence"><div class="cardhead"><div><h2>Case evidence</h2><p>Expand a case to compare its input, expected outcome and observed result.</p></div></div><p class="sr" id="visible-cases" aria-live="polite"></p><div id="case-list">{records}</div><p class="empty" id="no-cases" {'hidden' if cases else ''}>No matching cases.</p></section>
<section class="card methods"><h2>How to interpret this benchmark</h2><dl><dt>Method</dt><dd>{_display(report["method"])}</dd><dt>Limits</dt><dd>{_display(report["limitations"])}</dd><dt>Implementation</dt><dd>{_display(report["implementation"])}</dd><dt>Provenance</dt><dd>{_display(report["provenance"])}</dd></dl></section>{_run_line(meta)}'''
    return _page(report["title"], content, groups, meta, True, report["group"])


def render_site(output: Path, reports: list[dict], meta: dict) -> None:
    """Write an index, a complete HTML page per report and local static assets."""
    output = Path(output)
    slugs = [r["slug"] for r in reports]
    if len(slugs) != len(set(slugs)) or any(
        not isinstance(s, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", s) or s == "index"
        for s in slugs
    ):
        raise ValueError("Report slugs must be unique safe filenames; index is reserved")
    groups = dict(sorted(Counter(r["group"] for r in reports).items()))
    pages = {r["slug"]: _detail(r, groups, meta) for r in reports}
    pages["index"] = _dashboard(reports, groups, meta)
    assets = output / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    for name in ("bench.css", "bench.js"):
        copyfile(ASSETS / name, assets / name)
    for slug, html in pages.items():
        (output / f"{slug}.html").write_text(html, encoding="utf-8")
