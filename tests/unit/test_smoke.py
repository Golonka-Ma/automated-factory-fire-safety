import firesafety


def test_package_has_version() -> None:
    assert isinstance(firesafety.__version__, str)
    assert firesafety.__version__
