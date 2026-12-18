from datetime import datetime, timedelta, timezone

# Relative on purpose: activities must start at least two hours from now.
FUTURE_DATE = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
