import pytest

from calc.money import split_bill, to_cents


def test_to_cents():
    assert to_cents(12.34) == 1234


def test_split_even():
    assert split_bill(900, 3) == [300, 300, 300]


def test_split_uneven_gives_extra_cents_to_first_people():
    assert split_bill(1000, 3) == [334, 333, 333]


def test_split_one_person():
    assert split_bill(5, 1) == [5]


def test_split_more_people_than_cents():
    assert split_bill(2, 3) == [1, 1, 0]


@pytest.mark.parametrize("people", [0, -1])
def test_split_rejects_non_positive_people(people):
    with pytest.raises(ValueError):
        split_bill(100, people)
