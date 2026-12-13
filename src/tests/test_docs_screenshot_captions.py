"""Screenshot captions name the pages the way the application does today."""

import re
from pathlib import Path

import pytest
from django.utils.translation import gettext, override

from core.nav import BERICHTE, ZUGAENGE

pytestmark = pytest.mark.architecture
ROOT = Path(__file__).resolve().parents[2]
# (language, gallery, image suffix, "mobile" as the gallery writes it, word for packages)
GALLERIES = [
    ("de", "docs/screenshots.md", "", ("mobil", "Mobil"), "Pakete"),
    ("en", "docs/screenshots.en.md", "-en", ("mobile", "mobile"), "packages"),
]


def _heading_and_alt(text: str, image: str) -> tuple[str, str]:
    match = re.search(rf"^### (.+)\n!\[([^\]]*)\]\(screenshots/{re.escape(image)}\.webp\)", text, re.M)
    assert match, image
    return match.group(1), match.group(2)


@pytest.mark.parametrize(("language", "gallery", "suffix", "mobile", "packages"), GALLERIES)
def test_event_list_captions_use_the_page_title(language, gallery, suffix, mobile, packages):
    template = (ROOT / "src/templates/core/events/list.html").read_text()
    assert re.search(r'<h1 data-mobile-heading\b[^>]*>\s*\{% translate "Ereignisse" %\}\s*</h1>', template)
    with override(language):
        title = gettext("Ereignisse")
    text = (ROOT / gallery).read_text()
    heading, alt = _heading_and_alt(text, f"kontakte{suffix}")
    assert heading.split(" — ")[0] == title
    assert alt == title
    assert f"{title} ({mobile[1]})" in text
    assert f"![{title} {mobile[0]}](screenshots/kontakte-mobil{suffix}.webp)" in text


@pytest.mark.parametrize(("language", "gallery", "suffix", "mobile", "packages"), GALLERIES)
def test_administration_caption_names_access_reports_and_packages(language, gallery, suffix, mobile, packages):
    with override(language):
        access = str(ZUGAENGE.label)
        reports = str(BERICHTE.label)
    heading, _ = _heading_and_alt((ROOT / gallery).read_text(), f"verwaltung-uebersicht{suffix}")
    # Same order as the tabs of the section: access comes before reports.
    assert -1 < heading.lower().find(access.lower()) < heading.lower().find(reports.lower())
    assert packages.lower() in heading.lower()
