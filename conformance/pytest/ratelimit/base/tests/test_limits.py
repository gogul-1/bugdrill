from app.limits import normalize


def test_normalize():
    assert normalize("  Asha ") == "asha"
