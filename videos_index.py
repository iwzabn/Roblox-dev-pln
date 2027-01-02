#!/usr/bin/env python3
"""Central video library: one catalog + one page listing every generated video.

Every render (episode or short) is uploaded as an asset on the rolling `videos`
GitHub release, recorded in videos/catalog.json, and the static page in
docs/index.html is regenerated so there is a single place to download from.
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def repo_name() -> str:
    """owner/name of the repo this copy runs in, so a fork links to its own uploads."""
    name = os.getenv("GITHUB_REPOSITORY", "").strip()
    if name:
        return name
    try:
        origin = subprocess.run(["git", "-C", str(ROOT), "remote", "get-url", "origin"],
                                capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        origin = ""
    found = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$", origin)
    return found.group(1) if found else "lloydmwangi982/Roblox-dev-pln"


CATALOG = ROOT / "videos" / "catalog.json"
PAGE = ROOT / "docs" / "index.html"
REPO = repo_name()
TAG = "videos"
DOWNLOAD_BASE = f"https://github.com/{REPO}/releases/download/{TAG}"


def probe(path: Path) -> tuple[float, int, int]:
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height:format=duration",
             "-of", "json", str(path)],
            capture_output=True, text=True, check=True).stdout
        data = json.loads(out or "{}")
        dur = float(data.get("format", {}).get("duration") or 0.0)
        st = (data.get("streams") or [{}])[0]
        return dur, int(st.get("width") or 0), int(st.get("height") or 0)
    except Exception:
        return 0.0, 0, 0


def load() -> dict:
    if CATALOG.is_file():
        try:
            data = json.loads(CATALOG.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("videos"), list):
                return data
        except Exception:
            pass
    return {"videos": []}


def mmss(seconds: float) -> str:
    s = int(round(seconds))
    return f"{s // 60}:{s % 60:02d}"


def render_page(catalog: dict) -> None:
    vids = sorted(catalog["videos"], key=lambda v: v.get("created", ""), reverse=True)
    total_mb = sum(float(v.get("size_mb") or 0) for v in vids)
    rows = []
    for v in vids:
        title = html.escape(str(v.get("title") or v.get("file") or "Untitled"))
        kind = "Short" if v.get("kind") == "short" else "Episode"
        aspect = html.escape(str(v.get("aspect") or "16:9"))
        dur = mmss(float(v.get("duration_s") or 0))
        size = f"{float(v.get('size_mb') or 0):.1f} MB"
        when = str(v.get("created") or "")[:16].replace("T", " ")
        url = html.escape(str(v.get("url") or ""))
        rows.append(f"""      <li class="card">
        <div class="meta"><span class="pill {v.get('kind', 'episode')}">{kind}</span>
          <span class="dim">{when} · {dur} · {aspect} · {size}</span></div>
        <h2>{title}</h2>
        <a class="dl" href="{url}" download>Download MP4</a>
      </li>""")
    body = "\n".join(rows) or '      <li class="empty">No videos yet. Run a render and it will appear here.</li>'
    PAGE.parent.mkdir(parents=True, exist_ok=True)
    PAGE.write_text(f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Video library · Roblox-dev-pln</title>
<style>
  :root {{ color-scheme: dark; }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; padding: 48px 20px 80px; background: #0e0d13; color: #f5f3ff;
         font: 16px/1.5 ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }}
  .wrap {{ max-width: 860px; margin: 0 auto; }}
  h1 {{ font-size: 30px; margin: 0 0 6px; letter-spacing: -0.02em; }}
  .sub {{ color: #a5a1b8; margin: 0 0 28px; }}
  ul {{ list-style: none; margin: 0; padding: 0; display: grid; gap: 14px; }}
  .card {{ background: #181622; border: 1px solid #272335; border-radius: 16px; padding: 18px 20px; }}
  .card h2 {{ font-size: 18px; margin: 6px 0 14px; font-weight: 600; }}
  .meta {{ display: flex; align-items: center; gap: 10px; flex-wrap: wrap; font-size: 13px; }}
  .dim {{ color: #8d89a0; }}
  .pill {{ font-size: 11px; text-transform: uppercase; letter-spacing: .08em;
           padding: 3px 9px; border-radius: 999px; background: #2b2545; color: #c9bcff; }}
  .pill.short {{ background: #1f3b33; color: #8ff0c4; }}
  .dl {{ display: inline-block; padding: 10px 18px; border-radius: 10px; text-decoration: none;
         background: #6d4dff; color: #fff; font-weight: 600; font-size: 14px; }}
  .dl:hover {{ background: #7d61ff; }}
  .empty {{ color: #8d89a0; padding: 24px; border: 1px dashed #2b2740; border-radius: 14px; }}
  footer {{ margin-top: 40px; color: #6f6b82; font-size: 13px; }}
  a {{ color: #b9a9ff; }}
</style>
</head>
<body>
  <div class="wrap">
    <h1>Video library</h1>
    <p class="sub">{len(vids)} video{'s' if len(vids) != 1 else ''} · {total_mb:.0f} MB total · newest first</p>
    <ul>
{body}
    </ul>
    <footer>Generated by <code>videos_index.py</code>. Files live on the
      <a href="https://github.com/{REPO}/releases/tag/{TAG}">videos release</a>.</footer>
  </div>
</body>
</html>
""", encoding="utf-8")


def cmd_add(args) -> int:
    path = Path(args.file)
    if not path.is_file():
        raise SystemExit(f"ERROR: {path} not found")
    dur, w, h = probe(path)
    if not args.aspect:
        args.aspect = "9:16" if h > w else "16:9"
    catalog = load()
    name = path.name
    url = args.url or f"{DOWNLOAD_BASE}/{name}"
    entry = {
        "title": args.title or path.stem.replace("_", " ").title(),
        "file": name,
        "url": url,
        "duration_s": round(dur, 2),
        "size_mb": round(path.stat().st_size / 1048576, 2),
        "kind": args.kind,
        "aspect": args.aspect,
        "created": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "run": args.run or "",
    }
    catalog["videos"] = [v for v in catalog["videos"] if v.get("file") != name] + [entry]
    CATALOG.parent.mkdir(parents=True, exist_ok=True)
    CATALOG.write_text(json.dumps(catalog, indent=1), encoding="utf-8")
    render_page(catalog)
    print(f"Library: added '{entry['title']}' ({mmss(dur)}, {entry['size_mb']} MB) -> {url}")
    return 0


def cmd_rebuild(_args) -> int:
    catalog = load()
    render_page(catalog)
    print(f"Library page rebuilt with {len(catalog['videos'])} videos")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add")
    a.add_argument("--file", required=True)
    a.add_argument("--title", default="")
    a.add_argument("--kind", choices=("episode", "short"), default="episode")
    a.add_argument("--aspect", default="")
    a.add_argument("--url", default="")
    a.add_argument("--run", default="")
    a.set_defaults(func=cmd_add)
    r = sub.add_parser("rebuild")
    r.set_defaults(func=cmd_rebuild)
    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
