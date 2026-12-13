"""Build the GitHub Pages site (_site/) from docs/*.md + a landing page.

Run by .github/workflows/pages.yml on every master push that touches
docs; also runnable locally: `uv run python scripts/build_site.py`.

Design notes:
- Doc pages are flat at the site root (DEPLOYMENT.html, ...), so the
  markdown cross-links between docs/*.md rewrite mechanically
  (X.md -> X.html, ../<repo path> -> github.com blob/tree URL).
- Heading ids use GitHub's slug rules so the docs' own
  [text](FILE.md#anchor) links keep working.
- Fonts are copied from the app's vendored set: zero third-party
  requests, same rule the CSP enforces in the product itself.
"""

import re
import shutil
import tomllib
from pathlib import Path

import markdown

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
OUT = ROOT / "_site"
REPO_URL = "https://github.com/aa-blinov/cronator"

DOC_ORDER = [
    "README.md",
    "architecture.md",
    "CONFIGURATION.md",
    "DEPLOYMENT.md",
    "OPERATIONS.md",
    "SECURITY.md",
    "API.md",
    "DEVELOPMENT.md",
    "UX_MAP.md",
    "ARTIFACTS_GUIDE.md",
    "AGENT_DEPLOYMENT.md",
]

DOC_DESCRIPTIONS = {
    "architecture.md": "Modules, request flow, execution engine, scheduler, data model.",
    "CONFIGURATION.md": "Every environment variable, precedence, secret files.",
    "DEPLOYMENT.md": "Compose, external PostgreSQL, Swarm, Helm, closed perimeter.",
    "OPERATIONS.md": "Backups and restore, disk space, health endpoints, runbooks.",
    "SECURITY.md": "Authentication, roles, secrets at rest, trust model.",
    "API.md": "REST endpoints grouped by resource, with examples.",
    "DEVELOPMENT.md": "Tests, migrations, project layout, change conventions.",
    "UX_MAP.md": "Every user path through the interface, mapped.",
    "ARTIFACTS_GUIDE.md": "How a script saves files as run artifacts.",
    "AGENT_DEPLOYMENT.md": "Step-by-step deploy runbook an agent executes literally.",
    "README.md": "Documentation index.",
}

CSS = """
:root {
  --primary: oklch(86.133% 0.141 139.549);
  --primary-content: oklch(17.226% 0.028 139.549);
  --base-100: oklch(30.857% 0.023 264.149);
  --base-200: oklch(25% 0.019 264.182);
  --base-300: oklch(22% 0.018 262.177);
  --base-content: oklch(82.901% 0.031 222.959);
  --border: oklch(82.901% 0.031 222.959 / 0.12);
}
* { box-sizing: border-box; }
body {
  margin: 0; background: var(--base-100); color: var(--base-content);
  font-family: Inter, ui-sans-serif, system-ui, -apple-system, sans-serif;
  font-size: 16px; line-height: 1.6;
}
code, pre { font-family: "JetBrains Mono", ui-monospace, monospace; font-size: 0.85em; }
a { color: var(--primary); text-decoration: none; }
a:hover { text-decoration: underline; }
header.topbar {
  position: sticky; top: 0; z-index: 10;
  background: oklch(25% 0.019 264.182 / 0.85); backdrop-filter: blur(10px);
  border-bottom: 1px solid var(--border);
}
.nav-inner {
  max-width: 1080px; margin: 0 auto; padding: 0.75rem 1.25rem;
  display: flex; align-items: center; gap: 1.25rem; flex-wrap: wrap;
}
.brand { font-size: 1.35rem; font-weight: 700; color: var(--primary); }
.brand:hover { text-decoration: none; }
.nav-inner nav { display: flex; gap: 1rem; flex-wrap: wrap; font-size: 0.9rem; }
.nav-inner nav a { color: var(--base-content); opacity: 0.8; }
.nav-inner nav a:hover { opacity: 1; text-decoration: none; }
.wrap { max-width: 1080px; margin: 0 auto; padding: 2rem 1.25rem 4rem; }
article.doc { max-width: 860px; }
article.doc h1 { font-size: 2rem; line-height: 1.25; margin-top: 0; }
article.doc h2 { margin-top: 2.2em; padding-bottom: 0.3em; border-bottom: 1px solid var(--border); }
article.doc table { border-collapse: collapse; display: block; overflow-x: auto; }
article.doc th, article.doc td {
  border: 1px solid var(--border); padding: 0.45rem 0.7rem; text-align: left;
}
article.doc pre {
  background: var(--base-300); border-radius: 0.5rem; padding: 1rem;
  overflow-x: auto; line-height: 1.5;
}
article.doc blockquote {
  border-left: 3px solid var(--primary); margin-left: 0; padding-left: 1rem; opacity: 0.9;
}
article.doc img { max-width: 100%; border-radius: 0.5rem; }
.hero { text-align: center; padding: 3rem 0 1rem; }
.hero h1 { font-size: 3rem; margin: 0 0 0.5rem; color: var(--primary); }
.hero p.lede { font-size: 1.2rem; opacity: 0.85; max-width: 640px; margin: 0 auto 1.5rem; }
.btn {
  display: inline-block; padding: 0.6rem 1.4rem; border-radius: 0.5rem;
  border: 1px solid var(--base-content); color: var(--base-content); margin: 0.25rem;
}
.btn.primary {
  background: var(--primary); border-color: var(--primary);
  color: var(--primary-content); font-weight: 600;
}
.btn:hover { text-decoration: none; filter: brightness(1.08); }
.screenshot-main {
  width: 100%; border-radius: 1rem; border: 1px solid var(--border); margin: 2rem 0;
}
.grid {
  display: grid; grid-template-columns: repeat(auto-fit, minmax(250px, 1fr));
  gap: 1rem; margin: 1.5rem 0;
}
.card {
  background: var(--base-200); border: 1px solid var(--border);
  border-radius: 1rem; padding: 1.25rem;
}
.card h3 { margin-top: 0; font-size: 1.05rem; }
.card p { opacity: 0.8; font-size: 0.92rem; margin-bottom: 0; }
.card a:hover { text-decoration: none; }
.shots {
  display: grid; grid-template-columns: repeat(auto-fit, minmax(250px, 1fr));
  gap: 1rem; margin: 1.5rem 0;
}
.shots img { width: 100%; border-radius: 0.75rem; border: 1px solid var(--border); }
.quickstart {
  background: var(--base-300); border-radius: 1rem; padding: 1.25rem 1.5rem;
  overflow-x: auto; text-align: left; max-width: 640px; margin: 2rem auto;
}
footer {
  border-top: 1px solid var(--border); padding: 1.5rem 1.25rem; text-align: center;
  opacity: 0.7; font-size: 0.9rem;
}
.badge-row img { vertical-align: middle; margin: 0 0.25rem; }
"""


def github_slugify(value: str, separator: str = "-") -> str:
    """GitHub's heading anchor rule: lowercase, drop non-word chars, spaces -> hyphens."""
    value = value.strip().lower()
    value = re.sub(r"[^\w\s-]", "", value, flags=re.UNICODE)
    return re.sub(r"\s", separator, value)


def project_version() -> str:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return data["project"]["version"]


def rewrite_link(url: str) -> str:
    """Map a docs-relative link to its site or GitHub-repo equivalent."""
    if not url or url.startswith(("#", "http://", "https://", "mailto:")):
        return url
    path, _, fragment = url.partition("#")
    suffix = f"#{fragment}" if fragment else ""
    if path.startswith("../"):
        # Outside docs/: point at the repository tree/blob.
        rel = path[3:]
        kind = "tree" if rel.endswith("/") or "." not in Path(rel).name else "blob"
        return f"{REPO_URL}/{kind}/master/{rel}{suffix}"
    if path.startswith("screenshots/"):
        if path.endswith(".md"):
            # Screenshots README is prose about the images, not an asset.
            return f"{REPO_URL}/blob/master/docs/{path}{suffix}"
        return f"assets/{path}{suffix}"
    if path.endswith(".md"):
        target = Path(path).stem
        if target == "README":  # docs index lives at docs.html on the site
            target = "docs"
        return f"{target}.html{suffix}"
    return url


def rewrite_links(html: str) -> str:
    def sub(match: re.Match) -> str:
        attr, url = match.group(1), match.group(2)
        return f'{attr}="{rewrite_link(url)}"'

    return re.sub(r'(href|src)="([^"]+)"', sub, html)


def md_to_html(source: str) -> str:
    md = markdown.Markdown(
        extensions=["toc", "tables", "fenced_code", "sane_lists"],
        extension_configs={"toc": {"slugify": github_slugify}},
    )
    return rewrite_links(md.convert(source))


def doc_title(source: str, fallback: str) -> str:
    match = re.search(r"^#\s+(.+)$", source, flags=re.MULTILINE)
    return match.group(1).strip() if match else fallback


def page_shell(title: str, body: str, version: str, nav_links: str) -> str:
    full_title = title if title == "Cronator" else f"{title} — Cronator"
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{full_title}</title>
<meta name="description" content="Cronator documentation: {title}">
<link rel="stylesheet" href="assets/fonts/fonts.css">
<style>{CSS}</style>
</head>
<body>
<header class="topbar"><div class="nav-inner">
<a class="brand" href="index.html">Cronator</a>
<nav>{nav_links}</nav>
</div></header>
<div class="wrap">
{body}
</div>
<footer>Cronator v{version} · MIT ·
<a href="{REPO_URL}">GitHub</a> ·
<a href="{REPO_URL}/releases">Releases</a></footer>
</body>
</html>
"""


def nav_html(pages: list[tuple[str, str]]) -> str:
    links = [f'<a href="{href}">{label}</a>' for href, label in pages]
    links.append(f'<a href="{REPO_URL}">GitHub</a>')
    return "".join(links)


FEATURES = [
    (
        "Scheduled Python scripts",
        "Five-field cron in UTC, one APScheduler job per script, retries "
        "and overlap protection per script.",
    ),
    (
        "An environment per script",
        "Each script gets its own uv virtualenv with its own Python "
        "version and pinned packages — no shared-env conflicts.",
    ),
    (
        "History and live logs",
        "Every run is stored with status, output, exit code and "
        "duration. Watch stdout over SSE while it runs.",
    ),
    (
        "Alerts that reach you",
        "SMTP and webhook notifications on failure or success, "
        "throttled, with delivery errors surfaced on the script page.",
    ),
    (
        "Agents welcome",
        "An MCP server at /mcp exposes the same operations as tools "
        "under the same authentication — 17 tools, viewer-safe reads.",
    ),
    (
        "Production shapes",
        "Bundled PostgreSQL, external database, Docker Swarm stack "
        "and a Helm chart — one pinned, verifiable image.",
    ),
]


def landing_html(version: str, doc_pages: list[tuple[str, str, str]]) -> str:
    cards = "\n".join(
        f'<div class="card"><h3>{head}</h3><p>{text}</p></div>' for head, text in FEATURES
    )
    docs = "\n".join(
        f'<div class="card"><h3><a href="{href}">{label}</a></h3>'
        f"<p>{DOC_DESCRIPTIONS.get(source_name, '')}</p></div>"
        for href, label, source_name in doc_pages
    )
    body = f"""
<section class="hero">
<h1>Cronator</h1>
<p class="lede">Your recurring Python automations, on a schedule —
each in its own environment, every run recorded and watchable.</p>
<p class="badge-row">
<a href="{REPO_URL}/actions/workflows/ci.yml"><img alt="CI"
src="{REPO_URL}/actions/workflows/ci.yml/badge.svg"></a>
<a href="{REPO_URL}/releases/tag/v{version}"><img alt="Release v{version}"
src="https://img.shields.io/github/v/release/aa-blinov/cronator"></a>
</p>
<p>
<a class="btn primary" href="#quickstart">Quick start</a>
<a class="btn" href="docs.html">Documentation</a>
<a class="btn" href="{REPO_URL}">GitHub</a>
</p>
</section>
<img class="screenshot-main" src="assets/screenshots/dashboard.png"
     alt="Cronator dashboard">
<section><h2>What it does</h2><div class="grid">{cards}</div></section>
<section><h2>See it</h2><div class="shots">
<img src="assets/screenshots/editor.png" alt="Script editor">
<img src="assets/screenshots/executions.png" alt="Execution history">
<img src="assets/screenshots/settings.png" alt="Settings">
</div></section>
<section id="quickstart"><h2>Quick start</h2>
<div class="quickstart"><pre>git clone {REPO_URL}.git
cd cronator
cp .env.example .env   # set ADMIN_PASSWORD, SECRET_KEY, POSTGRES_PASSWORD
docker compose pull
docker compose up -d   # http://localhost:8080</pre></div>
<p style="text-align:center">External PostgreSQL, Swarm and Helm:
<a href="DEPLOYMENT.html">deployment guide</a> ·
agent-executable version: <a href="AGENT_DEPLOYMENT.html">runbook</a></p>
</section>
<section><h2>Documentation</h2><div class="grid">{docs}</div></section>
"""
    return body


def main() -> None:
    version = project_version()
    if OUT.exists():
        shutil.rmtree(OUT)
    (OUT / "assets" / "screenshots").mkdir(parents=True)

    # Assets: screenshots + the app's vendored fonts (zero third-party requests).
    for png in (DOCS / "screenshots").glob("*.png"):
        shutil.copy2(png, OUT / "assets" / "screenshots" / png.name)
    fonts_src = ROOT / "app" / "static" / "vendor" / "fonts"
    shutil.copytree(fonts_src, OUT / "assets" / "fonts")

    doc_files = [DOCS / name for name in DOC_ORDER if (DOCS / name).exists()]
    doc_files += sorted(p for p in DOCS.glob("*.md") if p not in doc_files)

    pages: list[tuple[str, str, str]] = []
    rendered: dict[str, tuple[str, str]] = {}
    for path in doc_files:
        source = path.read_text(encoding="utf-8")
        out_name = "docs.html" if path.name == "README.md" else f"{path.stem}.html"
        label = doc_title(source=source, fallback=path.stem)
        pages.append((out_name, label, path.name))
        rendered[out_name] = (label, md_to_html(source))

    nav = nav_html([(href, label) for href, label, _ in pages])
    (OUT / "index.html").write_text(
        page_shell("Cronator", landing_html(version, pages), version, nav), encoding="utf-8"
    )
    for out_name, (label, body_html) in rendered.items():
        wrapped = f'<article class="doc">\n{body_html}\n</article>'
        (OUT / out_name).write_text(page_shell(label, wrapped, version, nav), encoding="utf-8")

    print(f"built _site: index + {len(rendered)} doc pages (Cronator v{version})")


if __name__ == "__main__":
    main()
