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

import posixpath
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

DOC_DESCRIPTIONS_RU = {
    "architecture.md": "Модули, поток запроса, движок выполнения, планировщик и модель данных.",
    "CONFIGURATION.md": "Каждая переменная окружения, что хранится в БД и порядок приоритета.",
    "DEPLOYMENT.md": "Стек Docker Compose, внешний PostgreSQL, Swarm, Helm, закрытый периметр.",
    "OPERATIONS.md": "Бэкапы и восстановление, дисковое пространство, "
    "эндпоинты здоровья и ранбуки.",
    "SECURITY.md": "Аутентификация, роли, секреты в покое и модель доверия скриптов.",
    "API.md": "REST-эндпоинты по ресурсам с запросом на каждый.",
    "DEVELOPMENT.md": "Тесты, миграции, раскладка проекта и конвенции изменений.",
    "UX_MAP.md": "Карта каждого пользовательского пути и его концов.",
    "ARTIFACTS_GUIDE.md": "Как скрипт сохраняет файл как артефакт своего запуска.",
    "AGENT_DEPLOYMENT.md": "Пошаговый ранбук деплоя, который агент исполняет буквально.",
    "README.md": "Индекс документации.",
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
  max-width: 1080px; margin: 0 auto; padding: 0.7rem 1.25rem;
  display: flex; align-items: center; justify-content: space-between; gap: 1.25rem;
}
.brand { font-size: 1.35rem; font-weight: 700; color: var(--primary); }
.brand:hover { text-decoration: none; }
.nav-inner nav { display: flex; gap: 1.1rem; font-size: 0.9rem; }
.nav-inner nav a { white-space: nowrap; }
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
::selection { background: var(--primary); color: var(--primary-content); }
:focus-visible { outline: 2px solid var(--primary); outline-offset: 2px; }
::-webkit-scrollbar { width: 10px; height: 10px; }
::-webkit-scrollbar-thumb { background: oklch(82.901% 0.031 222.959 / 0.25); border-radius: 5px; }
::-webkit-scrollbar-track { background: var(--base-200); }
.hero h1 {
  font-size: clamp(2.6rem, 6vw, 4.25rem); line-height: 1.08; letter-spacing: -0.03em;
  text-wrap: balance; max-width: 16ch; margin-left: auto; margin-right: auto;
}
.hero p.lede { max-width: 58ch; }
.browser-frame {
  border: 1px solid var(--border); border-radius: 16px; overflow: hidden;
  margin: 2.5rem auto 0; max-width: 1020px; background: var(--base-200);
  animation: rise 0.9s cubic-bezier(0.16, 1, 0.3, 1) both;
}
@keyframes rise {
  from { opacity: 0; transform: translateY(18px); }
  to { opacity: 1; transform: none; }
}
.frame-bar {
  display: flex; align-items: center; gap: 0.5rem; padding: 0.6rem 0.9rem;
  border-bottom: 1px solid var(--border); background: var(--base-200);
}
.frame-dot { width: 11px; height: 11px; border-radius: 50%; background: var(--base-300); }
.frame-url {
  margin-left: 0.6rem; font-family: "JetBrains Mono", monospace; font-size: 0.78rem;
  color: var(--base-content); opacity: 0.75; background: var(--base-300);
  padding: 0.2rem 0.8rem; border-radius: 9999px;
}
.browser-frame img { display: block; width: 100%; }
.terminal {
  position: relative; background: var(--base-300); border: 1px solid var(--border);
  border-radius: 16px; padding: 1.4rem 1.6rem; text-align: left;
  font-family: "JetBrains Mono", monospace; font-size: 0.9rem; line-height: 1.75;
  overflow-x: auto; max-width: 760px; margin: 0 auto;
}
.terminal .prompt { color: var(--primary); user-select: none; }
.terminal .comment { opacity: 0.55; }
.copy-btn {
  position: absolute; top: 0.7rem; right: 0.7rem; cursor: pointer;
  background: var(--base-200); color: var(--base-content); border: 1px solid var(--border);
  border-radius: 8px; padding: 0.3rem 0.8rem; font-size: 0.8rem; font-family: inherit;
}
.copy-btn:hover { border-color: var(--primary); color: var(--primary); }
.feat-row {
  display: grid; grid-template-columns: 1fr 1fr; gap: 3.5rem; align-items: center;
  margin: 5.5rem 0;
}
.feat-row h2 { font-size: 1.9rem; letter-spacing: -0.02em; line-height: 1.2; margin: 0 0 1rem; }
.feat-row p { opacity: 0.85; max-width: 52ch; }
.feat-row ul { list-style: none; padding: 0; margin: 1.4rem 0 0; }
.feat-row li { display: flex; gap: 0.6rem; align-items: flex-start; margin: 0.55rem 0; }
.feat-row li svg { flex: none; margin-top: 0.3rem; color: var(--primary); }
.feat-shot {
  width: 100%; border-radius: 16px; border: 1px solid var(--border); display: block;
}
.doc-row {
  display: flex; align-items: baseline; gap: 1rem; padding: 1.05rem 0.25rem;
  border-bottom: 1px solid var(--border); color: var(--base-content);
}
.doc-row:hover .doc-title { color: var(--primary); }
.terminal .s { color: oklch(74.229% 0.133 311.379); }
.terminal .t { color: var(--primary); }
.doc-row:first-of-type { border-top: 1px solid var(--border); }
.doc-row .doc-title { font-weight: 600; min-width: 210px; color: var(--base-content); }
.doc-row .doc-desc { opacity: 0.75; flex: 1; }
.doc-row .doc-arrow { color: var(--primary); display: inline-flex; }
.doc-row:hover { background: var(--base-200); text-decoration: none; }
.section-title { font-size: 1.9rem; letter-spacing: -0.02em; margin: 4.5rem 0 0.4rem; }
.section-sub { opacity: 0.8; max-width: 62ch; margin-top: 0; }
.meta-line {
  display: flex; justify-content: center; flex-wrap: wrap; gap: 0.4rem 1.8rem;
  opacity: 0.6; font-size: 0.9rem; margin-top: 1.6rem; text-align: center;
}
footer .foot-item { margin: 0 0.55rem; }
.nav-inner nav { gap: 0.85rem; font-size: 0.85rem; }
.lang-switch {
  display: inline-flex; gap: 0.55rem; margin-left: 0.5rem; padding-left: 1.1rem;
  border-left: 1px solid var(--border);
}
.lang-switch a { opacity: 0.75; }
.lang-switch a:hover { opacity: 1; }
.lang-current { color: var(--primary); font-weight: 600; }
@media (max-width: 760px) {
  .nav-inner nav a.mid { display: none; }
}
@media (max-width: 880px) {
  .feat-row { grid-template-columns: 1fr; gap: 1.6rem; margin: 3.5rem 0; }
  .doc-row { flex-wrap: wrap; }
  .doc-row .doc-title { min-width: 0; }
  .copy-btn { position: static; display: block; margin-bottom: 0.7rem; }
}
"""


def github_slugify(value: str, separator: str = "-") -> str:
    """GitHub's heading anchor rule: lowercase, drop non-word chars, spaces -> hyphens."""
    value = value.strip().lower()
    value = re.sub(r"[^\w\s-]", "", value, flags=re.UNICODE)
    return re.sub(r"\s", separator, value)


def project_version() -> str:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return data["project"]["version"]


def rewrite_link(url: str, prefix: str = "", base: str = "docs") -> str:
    """Map a docs-relative link to its site or GitHub-repo equivalent.

    prefix is "" for the English tree at the site root and "../" for
    the Russian tree under ru/ — only asset paths need it, since doc
    pages are co-located within each locale. base is the source
    doc's repo directory ("docs" or "docs/ru"), used to resolve
    ../ links against the repository layout before classifying them.
    """
    if not url or url.startswith(("#", "http://", "https://", "mailto:")):
        return url
    path, _, fragment = url.partition("#")
    suffix = f"#{fragment}" if fragment else ""
    joined = posixpath.normpath(posixpath.join(base, path))
    if joined.startswith("docs/"):
        rel = joined[len("docs/") :]
        if rel.startswith("screenshots/"):
            if rel.endswith(".md"):
                # Screenshots README is prose about the images, not an asset.
                return f"{REPO_URL}/blob/master/docs/{rel}{suffix}"
            return f"{prefix}assets/{rel}{suffix}"
        if rel.endswith(".md"):
            target = Path(rel).stem
            if target == "README":  # docs index lives at docs.html on the site
                target = "docs"
            return f"{target}.html{suffix}"
        return url
    # Outside docs/: point at the repository tree/blob.
    kind = "tree" if joined.endswith("/") or "." not in Path(joined).name else "blob"
    return f"{REPO_URL}/{kind}/master/{joined}{suffix}"


def rewrite_links(html: str, prefix: str = "", base: str = "docs") -> str:
    def sub(match: re.Match) -> str:
        attr, url = match.group(1), match.group(2)
        return f'{attr}="{rewrite_link(url, prefix, base)}"'

    return re.sub(r'(href|src)="([^"]+)"', sub, html)


def md_to_html(source: str, prefix: str = "", base: str = "docs") -> str:
    md = markdown.Markdown(
        extensions=["toc", "tables", "fenced_code", "sane_lists"],
        extension_configs={"toc": {"slugify": github_slugify}},
    )
    return rewrite_links(md.convert(source), prefix, base)


def doc_title(source: str, fallback: str) -> str:
    match = re.search(r"^#\s+(.+)$", source, flags=re.MULTILINE)
    return match.group(1).strip() if match else fallback


def lang_switch(locale: str, page_file: str) -> str:
    """EN | RU switcher: current locale is plain text, the other links across."""
    en_href = page_file if locale == "en" else f"../{page_file}"
    ru_href = f"ru/{page_file}" if locale == "en" else page_file
    en = '<span class="lang-current">EN</span>' if locale == "en" else f'<a href="{en_href}">EN</a>'
    ru = '<span class="lang-current">RU</span>' if locale == "ru" else f'<a href="{ru_href}">RU</a>'
    return f'<span class="lang-switch">{en}{ru}</span>'


def locale_redirect_script(lang: str, page_file: str) -> str:
    """First-visit browser-locale redirect (static hosting has no server
    negotiation): an EN page sends a Russian browser to its RU twin and
    vice versa, until the visitor picks a locale explicitly in the
    switcher — that choice is stored and never overridden again.
    """
    target = f"ru/{page_file}" if lang == "en" else f"../{page_file}"
    condition = "if (!pref && isRu)" if lang == "en" else "if (!pref && !isRu)"
    return (
        "<script>\n"
        "(function () {\n"
        "  var pref = null;\n"
        "  try { pref = localStorage.getItem('cronator-locale'); } catch (e) {}\n"
        "  var lang = ((navigator.languages && navigator.languages[0]) "
        "|| navigator.language || '').toLowerCase();\n"
        "  var isRu = lang.indexOf('ru') === 0;\n"
        f"  {condition} {{ location.replace({target!r}); }}\n"
        "  try {\n"
        "    var links = document.querySelectorAll('.lang-switch a');\n"
        "    for (var i = 0; i < links.length; i++) {\n"
        "      links[i].addEventListener('click', function () {\n"
        "        try { localStorage.setItem('cronator-locale', "
        "this.textContent.trim().toLowerCase()); } catch (e) {}\n"
        "      });\n"
        "    }\n"
        "  } catch (e) {}\n"
        "})();\n"
        "</script>"
    )


def page_shell(
    title: str,
    body: str,
    version: str,
    nav_links: str,
    *,
    lang: str = "en",
    prefix: str = "",
    page_file: str = "index.html",
) -> str:
    full_title = title if title == "Cronator" else f"{title} — Cronator"
    en_href = page_file if lang == "en" else f"../{page_file}"
    ru_href = f"ru/{page_file}" if lang == "en" else page_file
    switcher = lang_switch(lang, page_file)
    redirect = locale_redirect_script(lang, page_file)
    return f"""<!DOCTYPE html>
<html lang="{lang}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{full_title}</title>
<meta name="description" content="Cronator documentation: {title}">
<link rel="alternate" hreflang="en" href="{en_href}">
<link rel="alternate" hreflang="ru" href="{ru_href}">
<link rel="alternate" hreflang="x-default" href="{en_href}">
<link rel="stylesheet" href="{prefix}assets/fonts/fonts.css">
<style>{CSS}</style>
</head>
<body>
<header class="topbar"><div class="nav-inner">
<a class="brand" href="{prefix}index.html">Cronator</a>
<nav>{nav_links}{switcher}</nav>
</div></header>
<div class="wrap">
{body}
</div>
<footer><span class="foot-item">Cronator v{version}</span>
<span class="foot-item">MIT</span>
<a class="foot-item" href="{REPO_URL}">GitHub</a>
<a class="foot-item" href="{REPO_URL}/releases">Releases</a></footer>
{redirect}
</body>
</html>
"""


# Short header nav: the full doc list lives on the landing and docs.html;
# eleven links in the sticky bar wrapped onto two rows and ate vertical
# space on every page. Middle links hide on narrow screens. Labels are
# per-locale (see STRINGS_*["nav"]).
NAV_LINKS_EN = [
    ("docs.html", "Documentation", ""),
    ("DEPLOYMENT.html", "Deployment", "mid"),
    ("SECURITY.html", "Security", "mid"),
    ("API.html", "API", "mid"),
    ("AGENT_DEPLOYMENT.html", "Agent runbook", "mid"),
]

NAV_LINKS_RU = [
    ("docs.html", "Документация", ""),
    ("DEPLOYMENT.html", "Деплой", "mid"),
    ("SECURITY.html", "Безопасность", "mid"),
    ("API.html", "API", "mid"),
    ("AGENT_DEPLOYMENT.html", "Ранбук агента", "mid"),
]

# Short display labels where an H1 is a sentence, not a name.
SHORT_LABELS = {
    "README.md": "Documentation",
    "UX_MAP.md": "UX Map",
    "ARTIFACTS_GUIDE.md": "Artifacts Guide",
}

SHORT_LABELS_RU = {
    "README.md": "Документация",
    "UX_MAP.md": "UX Map",
    "ARTIFACTS_GUIDE.md": "Артефакты",
}


def nav_html(nav_links: list[tuple[str, str, str]]) -> str:
    links = [
        f'<a href="{href}" class="{cls}">{label}</a>' if cls else f'<a href="{href}">{label}</a>'
        for href, label, cls in nav_links
    ]
    links.append(f'<a href="{REPO_URL}">GitHub</a>')
    return "".join(links)


CHECK = (
    '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">'
    '<path d="M2.5 8.5 6 12 13.5 4" stroke="currentColor" stroke-width="2" '
    'stroke-linecap="round" stroke-linejoin="round"/></svg>'
)

ARROW = (
    '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">'
    '<path d="M4 12h15m0 0-6-6m6 6-6 6" stroke="currentColor" stroke-width="2" '
    'stroke-linecap="round" stroke-linejoin="round"/></svg>'
)


def _checks(items: list[str]) -> str:
    return "<ul>" + "".join(f"<li>{CHECK}<span>{item}</span></li>" for item in items) + "</ul>"


QUICKSTART_EN = """\
<span class="prompt">$</span> git clone https://github.com/aa-blinov/cronator.git
<span class="prompt">$</span> cd cronator &amp;&amp; cp .env.example .env
<span class="comment"># then set ADMIN_PASSWORD, SECRET_KEY, POSTGRES_PASSWORD</span>
<span class="prompt">$</span> docker compose pull &amp;&amp; docker compose up -d
<span class="comment"># open http://localhost:8080</span>"""

QUICKSTART_RU = """\
<span class="prompt">$</span> git clone https://github.com/aa-blinov/cronator.git
<span class="prompt">$</span> cd cronator &amp;&amp; cp .env.example .env
<span class="comment"># затем задайте ADMIN_PASSWORD, SECRET_KEY, POSTGRES_PASSWORD</span>
<span class="prompt">$</span> docker compose pull &amp;&amp; docker compose up -d
<span class="comment"># открыть http://localhost:8080</span>"""

MCP_SNIPPET = """{
  <span class="s">"mcpServers"</span>: {
    <span class="s">"cronator"</span>: {
      <span class="s">"url"</span>: <span class="t">"http://localhost:8080/mcp"</span>,
      <span class="s">"headers"</span>: {
        <span class="s">"Authorization"</span>: <span class="t">"Bearer ctk_…"</span>
      }
    }
  }
}"""

STRINGS_EN = {
    "nav": NAV_LINKS_EN,
    "hero_h1": "Python scripts on a schedule. Watched while they run.",
    "hero_lede": (
        "Cronator gives every script its own virtualenv and cron "
        "time, runs it as its own process, and keeps the record — "
        "status, output, failures — in one place."
    ),
    "get_started": "Get started",
    "documentation": "Documentation",
    "quickstart_code": QUICKSTART_EN,
    "quickstart_title": "Up in two commands",
    "quickstart_sub": (
        "One process serves the interface, the REST API, the "
        "scheduler and the MCP endpoint. PostgreSQL is bundled; an "
        "external one works too."
    ),
    "meta": ["19 built-in templates", "17 MCP tools", "one process, no queue", "MIT license"],
    "feat1_h2": "Write it in the browser. Schedule it in UTC.",
    "feat1_p": (
        "A friendly editor with live test runs, version snapshots "
        "on every save, and dependencies resolved by uv before "
        "anything touches disk. Each script keeps its own Python "
        "version and package set."
    ),
    "feat1_items": [
        "Test runs never put a draft on the schedule by surprise",
        "Revert any version in one click when an edit goes wrong",
        "Retries, overlap protection and timeouts per script",
    ],
    "feat2_h2": "When it breaks, you see it first.",
    "feat2_p": (
        "The dashboard puts failed today and silent-for-a-week "
        "scripts at the top. Every run — including the skipped, "
        "cancelled and missed ones — is stored with its output "
        "and exit code."
    ),
    "feat2_items": [
        "Live logs over SSE while a run is going",
        "Missed schedules recorded after downtime, not vanished",
        "SMTP and webhook alerts, delivery errors shown on the script",
    ],
    "feat3_h2": "An agent can run your scheduler.",
    "feat3_p": (
        "The MCP server at <code>/mcp</code> exposes the same "
        "operations as tools — inspect, create, run, wait, revert — "
        "under the same Basic or Bearer authentication. Secrets "
        "never come back through a tool: environment variable "
        "values stay on the server."
    ),
    "feat3_items": [
        "Read tools open to viewer; mutations need admin",
        "Full-access or read-only API tokens, revocable any time",
        "Runs are attributed: triggered_by shows mcp:&lt;user&gt;",
    ],
    "docs_title": "Documentation",
    "docs_sub": (
        "The same markdown that lives in the repository, rendered. "
        "Start with deployment if you just want it running."
    ),
    "copy_label": "Copy",
    "copied_label": "Copied",
}

STRINGS_RU = {
    "nav": NAV_LINKS_RU,
    "hero_h1": "Python-скрипты по расписанию. Под наблюдением, пока выполняются.",
    "hero_lede": (
        "Cronator даёт каждому скрипту своё виртуальное окружение "
        "и время запуска, выполняет его отдельным процессом и "
        "хранит запись: статус, вывод, неудачи — всё в одном месте."
    ),
    "get_started": "Начать",
    "documentation": "Документация",
    "quickstart_code": QUICKSTART_RU,
    "quickstart_title": "Запуск в две команды",
    "quickstart_sub": (
        "Один процесс отдаёт интерфейс, REST API, планировщик и "
        "MCP-эндпоинт. PostgreSQL идёт в комплекте; внешний тоже "
        "работает."
    ),
    "meta": ["19 встроенных шаблонов", "17 MCP-тулов", "один процесс, без очереди", "лицензия MIT"],
    "feat1_h2": "Пишите в браузере. Расписание — в UTC.",
    "feat1_p": (
        "Удобный редактор с живыми тестовыми запусками, снимками "
        "версий при каждом сохранении и разрешением зависимостей "
        "через uv до записи на диск. У каждого скрипта своя версия "
        "Python и свой набор пакетов."
    ),
    "feat1_items": [
        "Тестовый запуск никогда не ставит черновик на расписание сюрпризом",
        "Откат любой версии в один клик, если правка пошла не так",
        "Повторы, защита от перекрытия и таймауты на каждый скрипт",
    ],
    "feat2_h2": "Когда что-то ломается, вы видите это первым.",
    "feat2_p": (
        "Дашборд поднимает наверх упавшие сегодня и молчащие неделю "
        "скрипты. Каждый запуск — включая пропущенные, отменённые "
        "и пропущенные по лимиту, — сохраняется с выводом и кодом "
        "выхода."
    ),
    "feat2_items": [
        "Живые логи по SSE, пока запуск идёт",
        "Пропущенные расписания записываются после простоя, а не исчезают",
        "Алерты по SMTP и вебхуку, ошибки доставки видны на странице скрипта",
    ],
    "feat3_h2": "Агент может управлять вашим планировщиком.",
    "feat3_p": (
        "MCP-сервер на <code>/mcp</code> предоставляет те же операции "
        "тулами — смотреть, создавать, запускать, ждать, "
        "откатывать, — под той же Basic или Bearer-аутентификацией. "
        "Секреты через тулы не возвращаются: значения "
        "environment_vars остаются на сервере."
    ),
    "feat3_items": [
        "Read-тулы открыты viewer, мутации требуют admin",
        "Токены полного доступа или read-only, отзыв в любой момент",
        "Запуски атрибутируются: triggered_by показывает mcp:&lt;user&gt;",
    ],
    "docs_title": "Документация",
    "docs_sub": (
        "Тот же markdown, что лежит в репозитории, отрендеренный. "
        "Начните с деплоя, если нужно просто запустить."
    ),
    "copy_label": "Копировать",
    "copied_label": "Скопировано",
}


def landing_html(
    version: str,
    doc_pages: list[tuple[str, str, str]],
    descriptions: dict[str, str],
    S: dict,
    prefix: str = "",
) -> str:
    doc_rows = "\n".join(
        f'<a class="doc-row" href="{href}"><span class="doc-title">{label}</span>'
        f'<span class="doc-desc">{descriptions.get(source_name, "")}</span>'
        f'<span class="doc-arrow" aria-hidden="true">{ARROW}</span></a>'
        for href, label, source_name in doc_pages
        if source_name != "README.md"
    )
    meta = "".join(f"<span>{item}</span>" for item in S["meta"])
    body = f"""
<section class="hero">
<h1>{S["hero_h1"]}</h1>
<p class="lede">{S["hero_lede"]}</p>
<p>
<a class="btn primary" href="#quickstart">{S["get_started"]}</a>
<a class="btn" href="docs.html">{S["documentation"]}</a>
<a class="btn" href="{REPO_URL}">GitHub</a>
</p>
<p class="badge-row">
<a href="{REPO_URL}/actions/workflows/ci.yml"><img alt="CI"
src="{REPO_URL}/actions/workflows/ci.yml/badge.svg"></a>
<a href="{REPO_URL}/releases/tag/v{version}"><img alt="Release v{version}"
src="https://img.shields.io/github/v/release/aa-blinov/cronator"></a>
</p>
<div class="browser-frame">
<div class="frame-bar"><span class="frame-dot"></span><span class="frame-dot"></span>
<span class="frame-dot"></span><span class="frame-url">localhost:8080</span></div>
<img src="{prefix}assets/screenshots/dashboard.png" alt="Cronator dashboard">
</div>
</section>

<section><h2 class="section-title" id="quickstart">{S["quickstart_title"]}</h2>
<p class="section-sub">{S["quickstart_sub"]}</p>
<div class="terminal"><button class="copy-btn" id="copy-quickstart"
type="button">{S["copy_label"]}</button>
<pre id="quickstart-code" style="margin:0">{S["quickstart_code"]}</pre></div>
<p class="meta-line">{meta}</p>
</section>

<section class="feat-row">
<div>
<h2>{S["feat1_h2"]}</h2>
<p>{S["feat1_p"]}</p>
{_checks(S["feat1_items"])}
</div>
<img class="feat-shot" src="{prefix}assets/screenshots/editor.png" alt="Script editor">
</section>

<section class="feat-row">
<img class="feat-shot" src="{prefix}assets/screenshots/executions.png" alt="Execution history">
<div>
<h2>{S["feat2_h2"]}</h2>
<p>{S["feat2_p"]}</p>
{_checks(S["feat2_items"])}
</div>
</section>

<section class="feat-row">
<div>
<h2>{S["feat3_h2"]}</h2>
<p>{S["feat3_p"]}</p>
{_checks(S["feat3_items"])}
</div>
<div class="terminal"><pre style="margin:0">{MCP_SNIPPET}</pre></div>
</section>

<section>
<h2 class="section-title">{S["docs_title"]}</h2>
<p class="section-sub">{S["docs_sub"]}</p>
{doc_rows}
</section>
<script>
(function () {{
  var btn = document.getElementById('copy-quickstart');
  var code = document.getElementById('quickstart-code');
  if (!btn || !code) return;
  btn.addEventListener('click', function () {{
    var text = code.innerText.replace(/\\$ /g, '');
    if (navigator.clipboard) {{
      navigator.clipboard.writeText(text);
      btn.textContent = '{S["copied_label"]}';
      setTimeout(function () {{ btn.textContent = '{S["copy_label"]}'; }}, 1500);
    }}
  }});
}})();
</script>
"""
    return body


def main() -> None:
    version = project_version()
    if OUT.exists():
        shutil.rmtree(OUT)
    (OUT / "assets" / "screenshots").mkdir(parents=True)

    # Assets once at the root; the ru/ tree references them via ../assets.
    for png in (DOCS / "screenshots").glob("*.png"):
        shutil.copy2(png, OUT / "assets" / "screenshots" / png.name)
    fonts_src = ROOT / "app" / "static" / "vendor" / "fonts"
    shutil.copytree(fonts_src, OUT / "assets" / "fonts")

    # (code, output subdir, relative prefix back to site root, docs dir, ...)
    locales = [
        ("en", "", "", DOCS, STRINGS_EN, DOC_DESCRIPTIONS, SHORT_LABELS),
        ("ru", "ru/", "../", DOCS / "ru", STRINGS_RU, DOC_DESCRIPTIONS_RU, SHORT_LABELS_RU),
    ]
    built = 0
    for code, subdir, prefix, docs_dir, strings, descriptions, short_labels in locales:
        nav = nav_html(strings["nav"])
        out_dir = OUT / subdir.rstrip("/") if subdir else OUT
        out_dir.mkdir(parents=True, exist_ok=True)
        doc_files = [docs_dir / name for name in DOC_ORDER if (docs_dir / name).exists()]
        doc_files += sorted(p for p in docs_dir.glob("*.md") if p not in doc_files)

        pages: list[tuple[str, str, str]] = []
        rendered: dict[str, tuple[str, str]] = {}
        for path in doc_files:
            source = path.read_text(encoding="utf-8")
            out_name = "docs.html" if path.name == "README.md" else f"{path.stem}.html"
            label = short_labels.get(path.name) or doc_title(source=source, fallback=path.stem)
            pages.append((out_name, label, path.name))
            base = "docs/ru" if prefix else "docs"
            rendered[out_name] = (label, md_to_html(source, prefix, base))

        (out_dir / "index.html").write_text(
            page_shell(
                "Cronator",
                landing_html(version, pages, descriptions, strings, prefix),
                version,
                nav,
                lang=code,
                prefix=prefix,
                page_file="index.html",
            ),
            encoding="utf-8",
        )
        for out_name, (label, body_html) in rendered.items():
            wrapped = f'<article class="doc">\n{body_html}\n</article>'
            (out_dir / out_name).write_text(
                page_shell(
                    label,
                    wrapped,
                    version,
                    nav,
                    lang=code,
                    prefix=prefix,
                    page_file=out_name,
                ),
                encoding="utf-8",
            )
        built += len(rendered)

    print(f"built _site: en + ru, {built} doc pages (Cronator v{version})")


if __name__ == "__main__":
    main()
