"""The catalog page is loaded as a separate safe script."""
from pathlib import Path


def test_catalog_page_script_and_safe_rendering():
    root = Path(__file__).resolve().parents[1] / 'src/fox3d/static/pages'
    html = (root / 'readiness.html').read_text(encoding='utf-8')
    script = (root / 'readiness-catalog.js').read_text(encoding='utf-8')
    assert html.count('/admin/pages/assets/readiness-catalog.js') == 1
    assert 'innerHTML' not in script
    assert "dialog.returnValue = ''" in script
    assert 'textContent' in script and 'superseded' in script
