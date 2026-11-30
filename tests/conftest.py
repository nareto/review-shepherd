import pathlib

import pytest

import profiles

TEMPLATE = pathlib.Path(__file__).resolve().parent.parent / "template" / ".github"


@pytest.fixture
def template_text():
    return (TEMPLATE / "review-profiles.yml").read_text(encoding="utf-8")


@pytest.fixture
def config(template_text):
    return profiles.load(template_text)
