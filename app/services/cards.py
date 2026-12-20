from __future__ import annotations

import base64
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.config import get_settings
from app.services.stats import YearStats
from app.web.filters import MONTHS, WEEKDAYS, register_filters

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
TEMPLATES_DIR = WEB_DIR / "templates"
STATIC_DIR = WEB_DIR / "static"
CARDS_CSS_PATH = STATIC_DIR / "css" / "cards.css"
FONTS_DIR = STATIC_DIR / "fonts"
HERO_IMAGE_PATH = STATIC_DIR / "img" / "p3r-hero.jpg"

CARD_FONTS = (
    ("Barlow Condensed", "normal", 600, "barlow-condensed-600-normal-latin.woff2"),
    ("Barlow Condensed", "normal", 700, "barlow-condensed-700-normal-latin.woff2"),
    ("Barlow Condensed", "normal", 800, "barlow-condensed-800-normal-latin.woff2"),
    ("Barlow Condensed", "italic", 700, "barlow-condensed-700-italic-latin.woff2"),
    ("Barlow Condensed", "italic", 800, "barlow-condensed-800-italic-latin.woff2"),
    ("Barlow", "normal", 400, "barlow-400-normal-latin.woff2"),
    ("Barlow", "normal", 500, "barlow-500-normal-latin.woff2"),
    ("Barlow", "normal", 600, "barlow-600-normal-latin.woff2"),
    ("Barlow", "normal", 700, "barlow-700-normal-latin.woff2"),
)


@dataclass(frozen=True, slots=True)
class CardSpec:
    name: str
    template: str
    width: int
    height: int


CARD_SPECS: dict[str, CardSpec] = {
    "summary": CardSpec("summary", "cards/summary.html", 1080, 1920),
    "summary_square": CardSpec("summary_square", "cards/summary_square.html", 1080, 1080),
    "top_artists": CardSpec("top_artists", "cards/top_artists.html", 1080, 1920),
    "top_tracks": CardSpec("top_tracks", "cards/top_tracks.html", 1080, 1920),
    "top_albums": CardSpec("top_albums", "cards/top_albums.html", 1080, 1920),
    "genres": CardSpec("genres", "cards/genres.html", 1080, 1920),
    "listening_clock": CardSpec("listening_clock", "cards/listening_clock.html", 1080, 1920),
    "year_in_numbers": CardSpec("year_in_numbers", "cards/year_in_numbers.html", 1080, 1920),
    "og": CardSpec("og", "cards/og.html", 1200, 630),
}

# Display labels for the dashboard Share panel: name -> (label, format note).
CARD_META: dict[str, tuple[str, str]] = {
    "summary": ("Year summary", "Story"),
    "summary_square": ("Square recap", "Feed post"),
    "top_artists": ("Top artists", "Story"),
    "top_tracks": ("Top tracks", "Story"),
    "top_albums": ("Top albums", "Story"),
    "genres": ("Genre DNA", "Story"),
    "listening_clock": ("Listening clock", "Story"),
    "year_in_numbers": ("Year in numbers", "Story"),
    "og": ("Link preview", "Open Graph"),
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


@lru_cache
def get_card_font_css() -> str:
    """Embed the open-source fonts as data URIs so Playwright needs no network."""
    rules: list[str] = []
    for family, style, weight, filename in CARD_FONTS:
        path = FONTS_DIR / filename
        if not path.exists():
            continue
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        rules.append(
            f"@font-face{{font-family:'{family}';font-style:{style};font-weight:{weight};"
            f"font-display:block;src:url(data:font/woff2;base64,{encoded}) format('woff2');}}"
        )
    return "\n".join(rules)


@lru_cache
def get_hero_data_uri() -> str:
    encoded = base64.b64encode(HERO_IMAGE_PATH.read_bytes()).decode("ascii")
    return f"data:image/jpeg;base64,{encoded}"


def render_card_html(
    stats: YearStats,
    template_name: str,
    *,
    images: Mapping[str, str] | None = None,
    interactive: bool = False,
) -> str:
    if template_name not in CARD_SPECS:
        raise KeyError(f"Unknown card template: {template_name}")
    spec = CARD_SPECS[template_name]
    template = get_card_env().get_template(spec.template)
    weekday_totals = [sum(row) for row in stats.weekday_hour]
    hour_totals = [sum(stats.weekday_hour[day][hour] for day in range(7)) for hour in range(24)]
    html = template.render(
        stats=stats,
        css=get_cards_css(),
        font_css=get_card_font_css(),
        hero_uri=get_hero_data_uri(),
        months=MONTHS,
        weekdays=WEEKDAYS,
        monthly_max=max(stats.monthly_counts) or 1,
        weekday_totals=weekday_totals,
        hour_totals=hour_totals,
        hour_max=max(hour_totals) or 1,
        weekday_max=max(weekday_totals) or 1,
        images=images or {},
        spec=spec,
    )
    if interactive:
        scripts = (
            '<script src="/static/js/html-to-image.js"></script>'
            '<script src="/static/js/card-export.js"></script>'
        )
        html = html.replace("</body>", f"{scripts}\n</body>")
    return html


def render_cards(
    stats: YearStats,
    out_dir: Path,
    *,
    templates: list[str] | None = None,
    images: Mapping[str, str] | None = None,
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
    channel = (get_settings().cards_browser_channel or "").strip() or None
    with sync_playwright() as playwright:
        launch_kwargs: dict[str, object] = {"headless": True}
        if channel:
            launch_kwargs["channel"] = channel
        try:
            browser = playwright.chromium.launch(**launch_kwargs)
        except Exception as exc:  # pragma: no cover - depends on local browser
            raise RuntimeError(
                f"Could not launch browser channel {channel!r}. Microsoft Edge must be installed "
                "(PLAYWRIGHT uses the system Edge, no Chromium download needed). Alternatively set "
                "CARDS_BROWSER_CHANNEL to another installed channel, or leave it empty to use a "
                "Playwright-managed browser if you have one."
            ) from exc
        page = browser.new_page()
        try:
            for name in names:
                spec = CARD_SPECS[name]
                page.set_viewport_size({"width": spec.width, "height": spec.height})
                page.set_content(render_card_html(stats, name, images=images), wait_until="load")
                try:
                    page.evaluate("document.fonts.ready")
                except Exception:  # pragma: no cover - defensive
                    pass
                output = out_dir / f"rewind-{stats.year}-{name}.png"
                page.screenshot(path=str(output), full_page=False)
                outputs.append(output)
        finally:
            browser.close()
    return outputs
