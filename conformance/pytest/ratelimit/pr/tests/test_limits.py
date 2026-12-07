from app.limits import RateLimiter, normalize


def test_normalize():
    assert normalize("  Asha ") == "asha"


def test_allows_first_request():
    limiter = RateLimiter()
    assert limiter.allow("asha", 0)


def test_blocks_eventually():
    limiter = RateLimiter()
    results = [limiter.allow("asha", 0) for _ in range(10)]
    assert False in results
