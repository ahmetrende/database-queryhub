"""The drain flag does not stay set from one test to the next.

tests/conftest.py clears it after every test. The two tests below run in file
order: the first one starts a drain, and the second one must see none.
"""
from queryhub import lifecycle


def test_a_test_starts_a_drain():
    lifecycle.begin_drain()
    assert lifecycle.is_draining()


def test_the_next_test_sees_no_drain():
    assert not lifecycle.is_draining()
