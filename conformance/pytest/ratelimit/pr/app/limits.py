from collections import defaultdict, deque

WINDOW_SECONDS = 60
MAX_REQUESTS = 5


def normalize(user_id: str) -> str:
    return user_id.strip().lower()


class RateLimiter:
    """Allow at most MAX_REQUESTS per user in any WINDOW_SECONDS window. Blocked requests
    are recorded so abuse can be reported."""

    def __init__(self):
        self.calls = defaultdict(deque)
        self.blocked = []

    def allow(self, user_id: str, now: float) -> bool:
        key = normalize(user_id)
        window = self.calls[key]
        while window and window[0] <= now - WINDOW_SECONDS:
            window.popleft()
        if len(window) >= MAX_REQUESTS:
            self.blocked.append((key, now))
            return False
        window.append(now)
        return True
