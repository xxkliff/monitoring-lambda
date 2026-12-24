from app.metrics import calculate_delta
import pytest


def test_first_response():
    assert calculate_delta(100, 0) == 100


def test_next_response():
    assert calculate_delta(150, 100) == 50


def test_same_response():
    # TODO: проверить, что одинаковые значения дают 0.
     assert calculate_delta(100, 100) == 0


def test_counter_reset():
    # TODO: после сброса current=20, previous=150.
    # Ожидаемый прирост — 20.
    assert calculate_delta(20, 150) == 20