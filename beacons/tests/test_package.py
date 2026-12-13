from beacons import __version__
from beacons.__main__ import main


def test_version_is_defined() -> None:
    assert __version__


def test_main_exits_successfully() -> None:
    assert main() == 0


def test_main_accepts_argv() -> None:
    assert main([]) == 0
