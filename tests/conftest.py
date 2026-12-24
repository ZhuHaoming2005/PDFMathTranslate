from pathlib import Path

import pytest

from .mock_server import Scenario, mock_service

FIXTURES = Path(__file__).parent / "fixtures"
PLAIN = FIXTURES / "translate.cli.plain.text.pdf"


def pytest_addoption(parser):
    parser.addoption(
        "--engine", action="store_true", help="run native BabelDOC tests with local assets"
    )
    parser.addoption(
        "--soak", action="store_true", help="include repeated translation and process tests"
    )


def pytest_configure(config):
    if config.getoption("--engine"):
        from pdftrans.runtime.process_tree import configure_pdf_helpers

        configure_pdf_helpers()


def pytest_collection_modifyitems(config, items):
    for item in items:
        for mark in ("engine", "soak"):
            if mark in item.keywords and not config.getoption("--" + mark):
                item.add_marker(pytest.mark.skip(reason=f"enable with --{mark}"))


@pytest.fixture
def backend():
    scenario = Scenario()
    with mock_service(scenario) as url:
        yield scenario, url
