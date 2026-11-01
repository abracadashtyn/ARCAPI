import datetime


# translate the text lookback key to a timestamp relative to the current time for use in mysql queries
def get_lookback_timestamp_from_key(lookback_key):
    lookback_key = lookback_key.lower()
    if lookback_key == 'day':
        return datetime.datetime.now() - datetime.timedelta(days=1)
    elif lookback_key == 'week':
        return datetime.datetime.now() - datetime.timedelta(days=7)
    elif lookback_key == '30days':
        return datetime.datetime.now() - datetime.timedelta(days=30)
    elif lookback_key == 'all':
        return None
    raise Exception('Invalid lookback key')