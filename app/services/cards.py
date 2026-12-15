from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.services.stats import YearStats
from app.web.filters import MONTHS, WEEKDAYS, register_filters

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
TEMPLATES_DIR = WEB_DIR / "templates"
CARDS_CSS_PATH = WEB_DIR / "static" / "css" / "cards.css"


@dataclass(frozen=True, slots=True)
class CardSpec:
    name: str
    template: str
    width: int
    height: int


CARD_SPECS: dict[str, CardSpec] = {
    "summary": CardSpec("summary", "cards/summary.html", 1080, 1920),
    "top_artists": CardSpec("top_artists", "cards/top_artists.html", 1080, 1920),
    "genres": CardSpec("genres", "cards/genres.html", 1080, 1920),
    "og": CardSpec("og", "cards/og.html", 1200, 630),
}


@lru_cache
def get_card_env() -> Environment:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
    )
    register_filters(env)
    return env


@lru_cache
def get_cards_css() -> str:
    return CARDS_CSS_PATH.read_text(encoding="utf-8")


def render_card_html(stats: YearStats, template_name: str) -> str:
    if template_name not in CARD_SPECS:
        raise KeyError(f"Unknown card template: {template_name}")
    spec = CARD_SPECS[template_name]
    template = get_card_env().get_template(spec.template)
    return template.render(
        stats=stats,
        css=get_cards_css(),
        months=MONTHS,
        weekdays=WEEKDAYS,
        monthly_max=max(stats.monthly_counts) or 1,
        spec=spec,
    )


def render_cards(
    stats: YearStats,
    out_dir: Path,
    *,
    templates: list[str] | None = None,
) -> list[Path]:
    """Render share cards to PNG with Playwright (headless Chromium)."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover - depends on optional extra
        raise RuntimeError(
            'Playwright is not installed. Run `pip install -e ".[cards]"` '
            "and `playwright install chromium`."
        ) from exc

    names = templates or list(CARD_SPECS.keys())
    unknown = [name for name in names if name not in CARD_SPECS]
    if unknown:
        raise ValueError(f"Unknown card templates: {', '.join(unknown)}")

    out_dir.mkdir(parents=True, exist_ok=True)
    outputs: list[Path] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        try:
            for name in names:
                spec = CARD_SPECS[name]
                page.set_viewport_size({"width": spec.width, "height": spec.height})
                page.set_content(render_card_html(stats, name), wait_until="load")
                output = out_dir / f"rewind-{stats.year}-{name}.png"
                page.screenshot(path=str(output), full_page=False)
                outputs.append(output)
        finally:
            browser.close()
    return outputs
