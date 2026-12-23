import os
from datetime import date, datetime, timedelta, timezone
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from . import mention_spike
from .models import Stock


WEEK = [10, 10, 10, 10, 10, 10, 40]


def series(today, values):
    """Daily points as they arrive: late, the last one is the day before yesterday."""
    return [
        {'date': (today - timedelta(days=len(values) + 1 - i)).isoformat(), 'value': v}
        for i, v in enumerate(values)
    ]


class FindSpikeTests(TestCase):
    today = date(2026, 1, 10)

    def test_spike_on_seven_late_points(self):
        self.assertEqual(
            mention_spike.find_spike(series(self.today, WEEK), self.today),
            {'ratio': 4.0, 'date': '2026-01-08'},
        )

    def test_quiet_small_or_short_history_is_ignored(self):
        for values in ([30, 30, 30, 31], [1, 1, 1, 10], [10, 40], [0, 0, 0, 40]):
            self.assertIsNone(mention_spike.find_spike(series(self.today, values), self.today))

    def week_ending(self, offset, latest, points=7):
        """Late series ending on each weekday in turn: 100 a weekday, 20 a weekend day."""
        last = date(2026, 1, 5) + timedelta(days=offset)  # offset 0 is a Monday
        days = [last - timedelta(days=i) for i in reversed(range(points))]
        rows = [{'date': d.isoformat(), 'value': 20 if d.weekday() >= 5 else 100} for d in days]
        rows[-1]['value'] = latest
        return mention_spike.find_spike(rows, last + timedelta(days=2))

    def test_quiet_weekend_in_the_history_does_not_inflate_a_weekday(self):
        for points in (7, 6):
            for weekday in range(5):
                with self.subTest(points=points, weekday=weekday):
                    self.assertIsNone(self.week_ending(weekday, 150, points))
                    self.assertEqual(self.week_ending(weekday, 300, points)['ratio'], 3.0)

    def test_weekend_day_is_only_noted_for_a_real_jump(self):
        for points in (7, 6):
            for weekend_day in (5, 6):
                with self.subTest(points=points, day=weekend_day):
                    self.assertIsNone(self.week_ending(weekend_day, 20, points))
                    self.assertIsNotNone(self.week_ending(weekend_day, 500, points))

    def test_old_data_is_ignored(self):
        old = series(self.today - timedelta(days=10), WEEK)
        self.assertIsNone(mention_spike.find_spike(old, self.today))


class PortfolioNoteTests(TestCase):
    def setUp(self):
        cache.clear()
        user = User.objects.create_user('u', password='p')
        for symbol, exchange in (('TSLA', 'NASDAQ'), ('TCS', 'NSE')):
            Stock.objects.create(user=user, company_name=symbol, stock_symbol=symbol,
                                 exchange=exchange, quantity=1, buy_price=1, current_price=1)
        self.client.force_login(user)

    def test_no_key_means_no_request(self):
        with mock.patch.dict(os.environ, {'ASSETFEED_API_KEY': ''}), \
                mock.patch.object(mention_spike, '_fetch_series') as fetch:
            response = self.client.get(reverse('stock_list'))
        fetch.assert_not_called()
        self.assertNotContains(response, 'more than usual')

    def test_note_only_for_us_holdings_and_cached(self):
        today = datetime.now(timezone.utc).date()
        with mock.patch.dict(os.environ, {'ASSETFEED_API_KEY': 'k'}), \
                mock.patch.object(mention_spike, '_fetch_series',
                                  return_value=series(today, WEEK)) as fetch:
            self.client.get(reverse('stock_list'))
            response = self.client.get(reverse('stock_list'))
        fetch.assert_called_once_with('TSLA', 'k')
        self.assertContains(response, 'Talked about 4.0x more than usual', count=1)

    def test_page_works_when_the_api_fails(self):
        with mock.patch.dict(os.environ, {'ASSETFEED_API_KEY': 'k'}), \
                mock.patch.object(mention_spike, '_fetch_series', side_effect=OSError):
            response = self.client.get(reverse('stock_list'))
        self.assertEqual(response.status_code, 200)
