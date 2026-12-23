"""Optional note on the portfolio page: a stock is being talked about much more than usual.

Off unless ASSETFEED_API_KEY is set. See https://assetfeed.com/market-data/api
"""
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.core.cache import cache

logger = logging.getLogger(__name__)

API_URL = 'https://api.assetfeed.com/api/v2/get_chart_data'
US_EXCHANGES = ('NYSE', 'NASDAQ')
HISTORY_DAYS = 7
MIN_MENTIONS = 20
SPIKE_RATIO = 2
MAX_AGE_DAYS = 3
MAX_SYMBOLS = 10
TIMEOUT = 3
CACHE_SECONDS = 6 * 60 * 60
RETRY_SECONDS = 15 * 60


def _is_weekend(day):
    return datetime.fromisoformat(day).weekday() >= 5


def find_spike(series, today):
    """Return {'ratio', 'date'} when the newest complete day stands out, else None."""
    days = sorted(
        (point['date'][:10], point['value'])
        for point in series
        if point.get('value') is not None and point['date'][:10] < today.isoformat()
    )
    if len(days) < 3:
        return None
    date, latest = days[-1]
    if date < (today - timedelta(days=MAX_AGE_DAYS)).isoformat():
        return None
    earlier = days[:-1]
    if not _is_weekend(date):
        # Quiet weekends would drag "usual" down and make an ordinary weekday stand out.
        earlier = [(day, value) for day, value in earlier if not _is_weekend(day)]
    if len(earlier) < 2:
        return None
    usual = sum(value for _, value in earlier) / len(earlier)
    if latest < MIN_MENTIONS or usual <= 0 or latest < SPIKE_RATIO * usual:
        return None
    return {'ratio': round(latest / usual, 1), 'date': date}


def _fetch_series(symbol, key):
    query = urlencode({'class': 'stock', 'identifier': symbol, 'kind': 'mentions', 'days': HISTORY_DAYS})
    request = Request(f'{API_URL}?{query}', headers={'X-Api-Token': key, 'Accept': 'application/json'})
    with urlopen(request, timeout=TIMEOUT) as response:
        return json.load(response)['data']['series']


def spikes_for(stocks):
    """Map stock symbol to its spike for US listed holdings. Never raises."""
    key = os.environ.get('ASSETFEED_API_KEY', '').strip()
    if not key:
        return {}
    symbols = list(dict.fromkeys(
        s.stock_symbol.strip().upper() for s in stocks if s.exchange in US_EXCHANGES
    ))[:MAX_SYMBOLS]
    today = datetime.now(timezone.utc).date()
    found = {}
    for symbol in symbols:
        cache_key = f'mention_spike:{urlencode({"s": symbol})}:{today}'
        spike = cache.get(cache_key)
        if spike is None:
            if cache.get('mention_spike:pause'):
                continue
            try:
                spike = find_spike(_fetch_series(symbol, key), today) or False
            except HTTPError as error:
                logger.warning('AssetFeed request for %s failed with HTTP %s', symbol, error.code)
                if error.code in (401, 429) or error.code >= 500:
                    cache.set('mention_spike:pause', True, RETRY_SECONDS)
                else:
                    cache.set(cache_key, False, CACHE_SECONDS)
                continue
            except Exception as error:
                logger.warning('AssetFeed request failed: %s', type(error).__name__)
                cache.set('mention_spike:pause', True, RETRY_SECONDS)
                continue
            cache.set(cache_key, spike, CACHE_SECONDS)
        if spike:
            found[symbol] = spike
    return found
