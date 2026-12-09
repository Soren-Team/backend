import soren_api


def test_package_imports_with_version() -> None:
    assert soren_api.__version__ == "0.0.0"
