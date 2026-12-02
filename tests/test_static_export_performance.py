"""Export output stays identical without rereading generated source files."""

from pathlib import Path

from services import static_export as se
from tests.test_collection_bundle import env  # noqa: F401
from tests.test_static_export import _public, site  # noqa: F401


def test_llms_full_reuses_the_markdown_renderer_without_reading_pages(site, tmp_path, monkeypatch):
    cid, _ = _public(site)
    original = Path.read_text

    def no_generated_source_read(path, *args, **kwargs):
        if path.suffix == '.md' and path.parent.name == 'markdown':
            raise AssertionError('Export reread its own generated source page')
        return original(path, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, 'read_text', no_generated_source_read)
        manifest, _ = se.write_export(cid, tmp_path / 'out', confirm_public=True, include='llms')
    full = (tmp_path / 'out' / 'llms-full.txt').read_text(encoding='utf-8')
    for name in manifest['additions']['markdown']['pages'].values():
        page = (tmp_path / 'out' / name).read_text(encoding='utf-8')
        body = page.split('\n---\n', 1)[1].lstrip('\n')
        assert body.replace('\n## Page ', '\n### Page ').rstrip() in full
