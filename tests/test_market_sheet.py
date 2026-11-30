"""Q4: full-depth MarketSheet on second Lightstreamer server + MARKETSHEET_ADAPTER.

Verified live EasyTrader chunk-D75gT40y:
- server marketSheetLsUrl (e.g. https://ls-marketsheet.easytrader.ir/), adapter MARKETSHEET_ADAPTER
- snapshot GET ms/api/MarketSheet/all/{isin} -> {buySheets,sellSheets}; sum -> {buyCount,sellCount,buyVolume,sellVolume}
- aggregate topic `marketsheet` schema [buy-count,sell-count,buy-volume,sell-volume]
- details topics marketsheet-details-buy/-sell schema [meta], doNotNeedJsonParse, meta string
- deserializeLSMessage: split '$', skip empty; `cmd:rest`; rest split '|'; records space-sep numbers
  cmd add|upd -> {amount:a, price:p, volume:v}; cmd del -> {price:p}
- add/upd addOrReplace by price; del delete by price; buy sorted descending, sell ascending
- REST snapshot merge finds by price then sorts; entry shape {price,...}
"""
import unittest

from queue_watch.market_sheet import (
    MARKETSHEET_ADAPTER,
    MARKETSHEET_AGGREGATE_SCHEMA,
    MARKETSHEET_DETAILS_SCHEMA,
    MarketSheetBook,
    SheetEntry,
    SheetOp,
    deserialize_ls_message,
    market_sheet_all_url,
    market_sheet_sum_url,
    parse_aggregate,
)


class TestDeserialize(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(deserialize_ls_message(""), [])
        self.assertEqual(deserialize_ls_message(None), [])
        self.assertEqual(deserialize_ls_message("$"), [])

    def test_add_record_fields(self):
        ops = deserialize_ls_message("add:100 200 300")
        self.assertEqual(len(ops), 1)
        self.assertEqual(ops[0], SheetOp(cmd="add", amount=100, price=200, volume=300))

    def test_multi_records_pipe(self):
        ops = deserialize_ls_message("add:1 2 3|4 5 6")
        self.assertEqual(len(ops), 2)
        self.assertEqual((ops[1].amount, ops[1].price, ops[1].volume), (4, 5, 6))

    def test_multi_segments_dollar(self):
        ops = deserialize_ls_message("add:1 2 3$upd:4 5 6")
        self.assertEqual([o.cmd for o in ops], ["add", "upd"])

    def test_del_record_price_only(self):
        ops = deserialize_ls_message("del:200")
        self.assertEqual(ops[0].cmd, "del")
        self.assertEqual(ops[0].price, 200)
        self.assertIsNone(ops[0].amount)
        self.assertIsNone(ops[0].volume)

    def test_floats(self):
        ops = deserialize_ls_message("add:1.5 2.5 3.5")
        self.assertAlmostEqual(ops[0].price, 2.5)


class TestBook(unittest.TestCase):
    def test_add_replace_sorted(self):
        b = MarketSheetBook(isin="I")
        b.apply_message("add:1 100 10", side="buy")
        b.apply_message("add:1 90 10", side="buy")
        b.apply_message("add:1 110 10", side="buy")
        self.assertEqual([e.price for e in b.buy], [110, 100, 90])  # buy descending
        self.assertEqual([e.price for e in b.sell], [])

    def test_sell_ascending(self):
        b = MarketSheetBook(isin="I")
        b.apply_message("add:1 110 10", side="sell")
        b.apply_message("add:1 100 10", side="sell")
        self.assertEqual([e.price for e in b.sell], [100, 110])  # sell ascending

    def test_replace_by_price(self):
        b = MarketSheetBook(isin="I")
        b.apply_message("add:1 100 10", side="buy")
        b.apply_message("upd:5 100 7", side="buy")
        self.assertEqual(len(b.buy), 1)
        self.assertEqual(b.buy[0].volume, 7)
        self.assertEqual(b.buy[0].amount, 5)

    def test_del_removes_by_price(self):
        b = MarketSheetBook(isin="I")
        b.apply_message("add:1 100 10", side="buy")
        b.apply_message("del:100", side="buy")
        self.assertEqual(b.buy, [])

    def test_unknown_cmd_ignored(self):
        b = MarketSheetBook(isin="I")
        b.apply_message("bogus:1 2 3", side="buy")
        self.assertEqual(b.buy, [])

    def test_snapshot_merge_and_sort(self):
        b = MarketSheetBook(isin="I")
        b.load_snapshot(
            buy=[{"price": 100, "volume": 1}, {"price": 110, "volume": 2}, {"price": 100, "volume": 3}],
            sell=[{"price": 120, "volume": 1}, {"price": 115, "volume": 1}],
        )
        self.assertEqual([e.price for e in b.buy], [110, 100])
        self.assertEqual([e.price for e in b.sell], [115, 120])


class TestAggregateAndUrls(unittest.TestCase):
    def test_parse_aggregate(self):
        agg = parse_aggregate({"buy-count": "3", "sell-count": "4", "buy-volume": "100", "sell-volume": "200"})
        self.assertEqual(agg, {"buy_count": 3, "sell_count": 4, "buy_volume": 100, "sell_volume": 200})

    def test_schema_constants(self):
        self.assertEqual(MARKETSHEET_ADAPTER, "MARKETSHEET_ADAPTER")
        self.assertEqual(MARKETSHEET_DETAILS_SCHEMA, ["meta"])
        self.assertEqual(MARKETSHEET_AGGREGATE_SCHEMA, ["buy-count", "sell-count", "buy-volume", "sell-volume"])

    def test_urls(self):
        self.assertEqual(market_sheet_all_url("https://ms", "IRO1X"), "https://ms/MarketSheet/all/IRO1X")
        self.assertEqual(market_sheet_sum_url("https://ms", "IRO1X"), "https://ms/MarketSheet/sum/IRO1X")


if __name__ == "__main__":
    unittest.main()
