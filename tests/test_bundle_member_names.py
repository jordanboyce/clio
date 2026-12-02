"""Only source payload names use the importer's filename rewrite path."""

import pytest

from services.collection_bundle import BundleError, _check_member


@pytest.mark.parametrize('name', ['figures/doc/figure:1.png', 'artifacts/report/report:1.pdf'])
def test_generated_payload_names_with_colons_are_refused_cleanly(name):
    with pytest.raises(BundleError, match='unsafe path'):
        _check_member(name)


def test_linux_source_names_can_be_rewritten_by_the_importer():
    _check_member('sources/doc/Minutes 10:30.txt')
