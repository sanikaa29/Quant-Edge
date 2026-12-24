import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import pandas as pd

from models import data


class YahooFallbackTest(unittest.TestCase):
    def test_failed_ticker_does_not_block_others_and_recovers(self):
        prices = pd.DataFrame(
            100.0, index=pd.date_range("2025-01-01", periods=60),
            columns=["Open", "High", "Low", "Close", "Volume"],
        )
        yahoo = Mock()
        yahoo.download.side_effect = [pd.DataFrame(), prices, prices]
        with (
            tempfile.TemporaryDirectory() as cache,
            patch.multiple(data, CACHE_DIR=cache, DATA_SOURCE="yahoo",
                           _cache={}, _yahoo_failed_until={}),
            patch.dict(sys.modules, yfinance=yahoo),
            patch.object(data, "time") as clock,
        ):
            clock.time.return_value = 1000
            self.assertEqual(data.get_ohlcv("TATAMOTORS").attrs["source"], "simulated")
            self.assertEqual(data.get_ohlcv("ULTRACEMCO").attrs["source"], "yahoo")
            clock.time.return_value = 1299
            self.assertEqual(data.get_ohlcv("TATAMOTORS.NS").attrs["source"], "simulated")
            self.assertEqual(yahoo.download.call_count, 2)
            clock.time.return_value = 1300
            self.assertEqual(data.get_ohlcv("TATAMOTORS").attrs["source"], "yahoo")
            self.assertEqual(
                [call.args[0] for call in yahoo.download.call_args_list],
                ["TATAMOTORS.NS", "ULTRACEMCO.NS", "TATAMOTORS.NS"],
            )
