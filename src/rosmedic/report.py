"""Reports: text for the terminal, JSON and SARIF for programs, one HTML file for people."""
from __future__ import annotations

import html
import json
import os
import sys
import time

from . import __version__
from .engine import roots
from .model import Finding, Risk, Severity
from .reader import Reader

MARK = {Severity.FATAL: "✖", Severity.ERROR: "✖", Severity.WARN: "▲", Severity.INFO: "·", Severity.DEBUG: "·"}


class Style:
    def __init__(self, on: bool | None = None):
        self.on = sys.stdout.isatty() and not os.environ.get("NO_COLOR") if on is None else on

    def __call__(self, text: str, code: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if self.on else text


def colour_diff(text: str, style: Style) -> str:
    codes = {"+": "32", "-": "31", "@": "36"}
    return "\n".join(style(line, codes[line[0]]) if line[:1] in codes else line for line in text.splitlines())


def text_finding(number: int, f: Finding, style: Style, verbose: bool = False) -> str:
    colour = "31;1" if f.severity >= Severity.ERROR else "33;1"
    out = [style(f"{number}. {MARK[f.severity]} {f.title}", colour) + style(f"   [{f.confidence.name.lower()}, {f.rule}]", "2")]
    out.append(f"   {f.cause}")
    for e in f.evidence:
        where = f"{e.source}:{e.line}" if e.line else e.source
        lines = [x.rstrip() for x in e.text.strip().split("\n") if x.strip()]
        shown = lines if verbose else lines[:3]
        out.append(style(f"   {e.kind:<11} {where}", "2"))
        out += ["     " + (line if verbose or len(line) < 220 else line[:217] + "...") for line in shown]
        if len(lines) > len(shown):
            out.append(style(f"     ... {len(lines) - len(shown)} more lines (-v shows them)", "2"))
    for fix in f.fixes:
        kind = "fix" if fix.automatic else "to do"
        out.append(style(f"   {kind:<11} {fix.title}", "32" if fix.automatic else "36") + (style(f"   [{fix.origin}, {fix.risk.name.lower()}]", "2") if fix.automatic else ""))
        if fix.why:
            out.append(f"     {fix.why}")
        out += [f"     $ {line}" for command in fix.commands for line in command.split("\n")]
    return "\n".join(out)


def text_report(findings: list[Finding], style: Style, verbose: bool = False) -> str:
    main = [f for f in findings if f.because_of is None]
    later = [f for f in findings if f.because_of is not None]
    out = [text_finding(i, f, style, verbose) + "\n" for i, f in enumerate(main, 1)]
    if later:
        out.append(style("Consequences of the above (these should disappear with it):", "2"))
        out += [style(f"   {f.title}", "2") for f in later]
    return "\n".join(out) if out else "No problems found."


def as_json(findings: list[Finding], log: Reader | None = None, **extra) -> str:
    return json.dumps({"tool": "rosmedic", "version": __version__, "healthy": not roots(findings), **extra,
                       "log": {"lines": log.lines, "sources": log.sources, "packages": log.packages} if log else None,
                       "findings": [f.to_dict() for f in findings]}, indent=2, default=str)


def as_sarif(findings: list[Finding], summaries: dict[str, str]) -> str:
    level = lambda f: "error" if f.severity >= Severity.ERROR else "warning"  # noqa: E731
    results = []
    for f in findings:
        if f.because_of:
            continue
        places = [{"physicalLocation": {"artifactLocation": {"uri": e.source}, "region": {"startLine": max(1, e.line)}}} for e in f.evidence if e.kind == "file" and e.source]
        results.append({"ruleId": f.rule, "level": level(f), "message": {"text": f"{f.title}. {f.cause}"}, "locations": places[:1], "partialFingerprints": {"rosmedic/v1": f.id}})
    used = sorted({f.rule for f in findings})
    return json.dumps({"$schema": "https://json.schemastore.org/sarif-2.1.0.json", "version": "2.1.0", "runs": [{
        "tool": {"driver": {"name": "rosmedic", "version": __version__, "rules": [{"id": r, "shortDescription": {"text": summaries.get(r, r)}} for r in used]}},
        "results": results}]}, indent=2)


# ---------------------------------------------------------------- HTML
CSS = """
:root{color-scheme:light;--page:#f9f9f9;--surface:#fff;--ink:#191919;--soft:#666;--line:#e7e7e7;--axis:#c2c2c2;--crit:#dc3c3d;--warn:#fbb315;--good:#0aac23;--add:#e6f6e8;--del:#fdeaea;--run:#84b9f3}
@media(prefers-color-scheme:dark){:root{color-scheme:dark;--page:#0b0b0b;--surface:#191919;--ink:#efefef;--soft:#9c9c9c;--line:#303030;--axis:#474747;--add:#12301a;--del:#3a1718;--run:#1757ac}}
*{box-sizing:border-box}body{margin:0;background:var(--page);color:var(--ink);font:15px/1.5 system-ui,Ubuntu,sans-serif}
main{max-width:980px;margin:0 auto;padding:32px 20px 64px}h1{font-size:24px;margin:0 0 4px;text-wrap:balance}h2{font-size:17px;margin:36px 0 12px}h3{font-size:16px;margin:0 0 6px}
.meta,.soft{color:var(--soft);font-size:13px}.card{background:var(--surface);border:1px solid var(--line);border-radius:8px;padding:18px 20px;margin:12px 0}
pre{background:var(--page);border:1px solid var(--line);border-radius:6px;padding:10px 12px;margin:8px 0;overflow-x:auto;font:12.5px/1.45 'Ubuntu Mono',ui-monospace,monospace;white-space:pre-wrap;overflow-wrap:anywhere}
.tag{font-size:12px;color:var(--soft);border:1px solid var(--line);border-radius:4px;padding:1px 7px;margin-left:8px;font-weight:400;white-space:nowrap}
.src{font:12.5px ui-monospace,monospace;color:var(--soft);margin-top:10px;overflow-wrap:anywhere}.add{background:var(--add);display:block}.del{background:var(--del);display:block}
.state{display:inline-block;width:1.3em;font-weight:700}.crit{color:var(--crit)}.good{color:var(--good)}
table{border-collapse:collapse;width:100%;font-size:13px}td,th{text-align:left;padding:5px 10px 5px 0;border-bottom:1px solid var(--line);vertical-align:top}td.n{font-variant-numeric:tabular-nums;white-space:nowrap}
.wide{overflow-x:auto}svg{display:block;width:100%;min-width:640px;height:auto}svg text{fill:var(--soft);font-size:12px}.hit{fill:transparent;cursor:pointer}.hit:focus{outline:none;stroke:var(--ink);stroke-width:1.5}
#tip{position:fixed;pointer-events:none;max-width:420px;background:var(--surface);border:1px solid var(--axis);border-radius:6px;padding:8px 10px;font-size:13px;box-shadow:0 4px 14px #0003;display:none;overflow-wrap:anywhere}
.legend{display:flex;gap:18px;flex-wrap:wrap;font-size:13px;color:var(--soft);margin-bottom:6px}
"""
SCRIPT = """
const tip=document.getElementById('tip');
function show(e,t){tip.textContent='';const b=document.createElement('strong');b.textContent=t.dataset.when;const d=document.createElement('div');d.textContent=t.dataset.text;tip.append(b,d);tip.style.display='block';
const r=t.getBoundingClientRect(),x=e.clientX??r.x,y=e.clientY??r.y;tip.style.left=Math.max(8,Math.min(x+14,innerWidth-tip.offsetWidth-8))+'px';tip.style.top=Math.min(y+16,innerHeight-tip.offsetHeight-8)+'px'}
for(const t of document.querySelectorAll('.hit')){t.addEventListener('pointermove',e=>show(e,t));t.addEventListener('focus',e=>show(e,t));for(const n of ['pointerleave','blur'])t.addEventListener(n,()=>tip.style.display='none')}
"""


def esc(value) -> str:
    return html.escape(str(value), quote=True)


def html_diff(text: str) -> str:
    rows = []
    for line in text.splitlines():
        kind = "add" if line.startswith("+") and not line.startswith("+++") else "del" if line.startswith("-") and not line.startswith("---") else ""
        rows.append(f'<span class="{kind}">{esc(line) or " "}</span>' if kind else esc(line) + "\n")
    return "<pre>" + "".join(rows) + "</pre>"


def timeline(log: Reader) -> str:
    """One row per process: when it ran, and when it warned or failed."""
    timed = [e for e in log.events if e.stamp and e.stamp > 1e8]
    if not timed or log.first_stamp is None or log.last_stamp - log.first_stamp < 0.05:
        return ""
    t0, span = log.first_stamp, log.last_stamp - log.first_stamp
    rows: dict[str, list] = {}
    for e in timed:
        rows.setdefault(e.process or e.node or "launch", []).append(e)
    bad = lambda es: sum(x.severity >= Severity.ERROR for x in es)  # noqa: E731
    order = sorted(rows, key=lambda r: (-bad(rows[r]), min(e.stamp for e in rows[r])))[:24]
    left, width, step = 210, 960, 30
    height = len(order) * step + 34
    x = lambda t: left + (t - t0) / span * (width - left - 20)  # noqa: E731
    out = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="Timeline of warnings and errors for each process">']
    tick = next(s for s in (0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 30, 60, 120, 300, 600, 1800, 3600, 7200, 21600, 86400, 1e9) if span / s <= 8)
    k = 0
    while k * tick <= span:
        px = x(t0 + k * tick)
        out.append(f'<line x1="{px:.1f}" y1="0" x2="{px:.1f}" y2="{height - 26}" stroke="var(--line)"/><text x="{px:.1f}" y="{height - 8}" text-anchor="middle">{k * tick:g} s</text>')
        k += 1
    for i, name in enumerate(order):
        y, events = i * step + step / 2, rows[name]
        a, b = min(e.stamp for e in events), max(e.last_stamp or e.stamp for e in events)
        label = name if len(name) < 30 else name[:28] + "…"
        out.append(f'<text x="{left - 12}" y="{y + 4}" text-anchor="end" style="fill:var(--ink)">{esc(label)}</text>')
        out.append(f'<line x1="{x(a):.1f}" y1="{y}" x2="{max(x(b), x(a) + 2):.1f}" y2="{y}" stroke="var(--run)" stroke-width="2" stroke-linecap="round"/>')
        for e in sorted((e for e in events if e.severity >= Severity.WARN), key=lambda e: e.severity)[:200]:
            px = x(e.stamp)
            if e.severity >= Severity.ERROR:
                shape = f'<path d="M{px - 5:.1f} {y - 5}L{px + 5:.1f} {y + 5}M{px + 5:.1f} {y - 5}L{px - 5:.1f} {y + 5}" stroke="var(--surface)" stroke-width="7" stroke-linecap="round"/><path d="M{px - 5:.1f} {y - 5}L{px + 5:.1f} {y + 5}M{px + 5:.1f} {y - 5}L{px - 5:.1f} {y + 5}" stroke="var(--crit)" stroke-width="3" stroke-linecap="round"/>'
            else:
                shape = f'<path d="M{px:.1f} {y - 6}L{px + 6:.1f} {y + 5}L{px - 6:.1f} {y + 5}Z" fill="var(--warn)" stroke="var(--surface)" stroke-width="2"/>'
            times = f" ({e.count} times)" if e.count > 1 else ""
            out.append(f'{shape}<circle class="hit" cx="{px:.1f}" cy="{y}" r="12" tabindex="0" data-when="{e.stamp - t0:.3f} s, {esc(name)}" data-text="{esc(e.head[:400] + times)}"/>')
    out.append("</svg>")
    legend = ('<div class="legend"><span><b class="crit">✕</b> error</span><span><svg style="display:inline;width:14px;min-width:0;height:12px;vertical-align:-1px" viewBox="0 0 14 12"><path d="M7 0L13 11L1 11Z" fill="var(--warn)"/></svg> warning</span>'
              '<span><svg style="display:inline;width:22px;min-width:0;height:8px;vertical-align:2px" viewBox="0 0 22 8"><path d="M1 4H21" stroke="var(--run)" stroke-width="2"/></svg> messages seen</span></div>')
    table = "".join(f'<tr><td class="n">{e.stamp - t0:.3f}</td><td>{esc(e.process or e.node)}</td><td>{e.severity.name.lower()}</td><td>{esc(e.head[:300])}</td><td class="n">{e.count}</td></tr>' for e in timed if e.severity >= Severity.WARN)
    more = f'<details><summary class="soft">The same as a table</summary><div class="wide"><table><tr><th>Time (s)</th><th>Process</th><th>Level</th><th>Message</th><th>Count</th></tr>{table}</table></div></details>' if table else ""
    note = f'<p class="soft">{len(rows) - len(order)} more processes are not drawn.</p>' if len(rows) > len(order) else ""
    return f'<h2>Timeline</h2><div class="card">{legend}<div class="wide">{"".join(out)}</div>{note}{more}</div>'


def html_finding(f: Finding) -> str:
    icon = '<span class="state crit">✕</span>' if f.severity >= Severity.ERROR else '<span class="state">▲</span>'
    out = [f'<div class="card"><h3>{icon}{esc(f.title)}<span class="tag">{f.confidence.name.lower()}</span></h3><p>{esc(f.cause)}</p>']
    for e in f.evidence:
        where = f"{e.source}:{e.line}" if e.line else e.source
        out.append(f'<div class="src">{esc(e.kind)} {esc(where)}</div><pre>{esc(e.text.strip())}</pre>')
    for fix in f.fixes:
        who = "" if fix.origin == "rule" else f'<span class="tag">suggested by {esc(fix.origin)}</span>'
        out.append(f'<div class="src">{"Fix" if fix.automatic else "To do"}: {esc(fix.title)}{who}</div>')
        if fix.why:
            out.append(f'<p class="soft">{esc(fix.why)}</p>')
        if fix.commands:
            out.append("<pre>" + esc("\n".join(fix.commands)) + "</pre>")
    return "".join(out) + "</div>"


def html_report(findings: list[Finding], log: Reader | None, command: str = "", steps=(), healthy: bool | None = None, version_note: str = "") -> str:
    main, later = [f for f in findings if f.because_of is None], [f for f in findings if f.because_of is not None]
    errors = [f for f in main if f.severity >= Severity.ERROR]
    kept = [s for s in steps if s.outcome in ("fixed", "progress")]
    if healthy is None:
        healthy = not errors
    if healthy:
        title = f"Fixed: {kept[-1].finding.title}" if kept else "No errors found"
    else:
        title = errors[0].title if errors else "The command still fails"
    parts = [f'<h1><span class="state {"good" if healthy else "crit"}">{"✓" if healthy else "✕"}</span>{esc(title)}</h1>',
             f'<div class="meta">{esc(command)}{" · " if command else ""}{time.strftime("%Y-%m-%d %H:%M")} · rosmedic {__version__}{esc(version_note)}</div>']
    if steps:
        parts.append("<h2>What was tried</h2>")
        words = {"fixed": "Worked", "progress": "Worked, next error found", "undone": "Did not help, undone", "refused": "Not applied", "declined": "Declined"}
        for s in steps:
            parts.append(f'<div class="card"><h3>{esc(s.fix.title)}<span class="tag">{words.get(s.outcome, s.outcome)}</span></h3><p>{esc(s.finding.title)}. {esc(s.finding.cause)}</p>'
                         + (f'<p class="soft">{esc(s.detail)}</p>' if s.detail else "") + (html_diff(s.diff) if s.diff else "") + "</div>")
    if main:
        parts.append(f"<h2>{'Still open' if steps else 'What is wrong'}</h2>" + "".join(html_finding(f) for f in main))
    if later:
        parts.append("<h2>Consequences</h2><div class='card'><p class='soft'>These followed from the errors above and should disappear with them.</p><ul>" + "".join(f"<li>{esc(f.title)}</li>" for f in later) + "</ul></div>")
    if log:
        parts.append(timeline(log))
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{esc(title)}</title><style>{CSS}</style></head>'
            f'<body><main>{"".join(parts)}</main><div id="tip" role="status"></div><script>{SCRIPT}</script></body></html>')
