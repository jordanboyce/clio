"""Static export file names must never collide with source or generated pages."""

from services.static_export.reader import page_names


def test_reader_names_reserve_generated_names_and_resolve_secondary_collisions():
    documents = [
        {"id": "12345678aaaaaaaa", "name": "index.txt"},
        {"id": "12345678bbbbbbbb", "name": "INDEX.md"},
        {"id": "99999999aaaaaaaa", "name": "index-12345678.txt"},
        {"id": "aaaaaaaa11111111", "name": "terms.txt"},
        {"id": "aaaaaaaa22222222", "name": "terms.md"},
    ]
    names = page_names(documents)
    assert len(names) == len(set(names.values()))
    assert not set(names.values()) & {"read/index.html", "read/terms.html"}
    assert page_names(list(reversed(documents))) == names
