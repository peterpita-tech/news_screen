"""離線測試：以假回應驗證解析器、指標計算與完整建置流程（不需網路）。執行：python -m unittest discover tests"""
import json
import unittest
from unittest import mock

from dashboard import build, fetchers, news

RSS = b"""<?xml version="1.0"?><rss><channel>
<item><title>Oil prices surge as Iran tensions escalate - Reuters</title><link>https://x/1</link>
<pubDate>Sat, 10 Oct 2026 08:00:00 GMT</pubDate><source url="https://reuters.com">Reuters</source></item>
<item><title>\xe5\x8f\xb0\xe7\xa9\x8d\xe9\x9b\xbb\xe4\xb8\x8a\xe4\xbf\xae\xe8\xb3\x87\xe6\x9c\xac\xe6\x94\xaf\xe5\x87\xba</title><link>https://x/2</link></item>
</channel></rss>"""

YAHOO = json.dumps({"chart": {"result": [{"meta": {"currency": "USD", "shortName": "Test", "regularMarketPrice": 101.0},
                                          "timestamp": [1760000000 + i * 86400 for i in range(5)],
                                          "indicators": {"quote": [{"close": [100, None, 99, 100, 100.5]}]}}]}}).encode()

FRED = b"observation_date,DGS10\n2026-10-08,4.10\n2026-10-09,.\n2026-10-10,4.12\n"


class ParserTests(unittest.TestCase):
    def test_rss(self):
        with mock.patch.object(fetchers, "http_get", return_value=RSS):
            items = fetchers.rss_items("u", "Google News", "en")
        self.assertEqual(items[0]["title"], "Oil prices surge as Iran tensions escalate")
        self.assertEqual(items[0]["source"], "Reuters")
        self.assertEqual(items[0]["time"], "2026-10-10T08:00:00Z")
        self.assertEqual(len(items), 2)

    def test_yahoo(self):
        with mock.patch.object(fetchers, "http_get", return_value=YAHOO):
            h = fetchers.yahoo_history("TEST")
        self.assertEqual(len(h["close"]), 4)
        self.assertEqual(h["close"][-1], 101.0)  # 以盤中價覆蓋最後一根

    def test_fred(self):
        with mock.patch.object(fetchers, "http_get", return_value=FRED):
            s = fetchers.fred_series("DGS10")
        self.assertEqual(s, [("2026-10-08", 4.10), ("2026-10-10", 4.12)])

    def test_news_tagging(self):
        it = news.tag_item({"title": "Oil prices surge as Iran tensions escalate", "lang": "en", "time": "", "source": "", "link": ""})
        oil = [t for t in it["tags"] if t["theme"] == "oil_mideast"][0]
        self.assertEqual(oil["dir"], 1)
        self.assertIn("XOM", it["benefit"])
        self.assertIn("DAL", it["hurt"])
        it = news.tag_item({"title": "Fed signals rate cuts, yields fall", "lang": "en", "time": "", "source": "", "link": ""})
        fed = [t for t in it["tags"] if t["theme"] == "fed_rates"][0]
        self.assertEqual(fed["dir"], -1)
        self.assertIn("TLT", it["benefit"])


class BuildTests(unittest.TestCase):
    def test_demo_build(self):
        d = build.collect(demo=True)
        self.assertGreater(d["counts"]["tickers"], 150)
        keys = {r["key"] for r in d["indicators"]}
        for k in ("hy_oas", "taiex_bias", "us10y", "vix", "dxy", "sahm", "erp", "spx_pe", "breadth"):
            self.assertIn(k, keys)
        self.assertIn(d["scenario"]["best"], {"goldilocks", "overheat", "recession", "stagflation"})
        json.dumps(d, ensure_ascii=False)  # 可序列化

    def test_manual_values_flow(self):
        manual = {"spx_fwd_pe": {"value": 23.0, "asof": "2026-10-09"}, "ndc_signal": {"value": 39, "asof": "2026-09-27"}}
        with mock.patch.object(build, "load_manual", return_value=manual):
            d = build.collect(demo=True)
        by = {r["key"]: r for r in d["indicators"]}
        self.assertEqual(by["spx_pe"]["level"], 2)
        self.assertEqual(by["ndc_signal"]["status"], "紅燈（過熱）")
        self.assertIsNotNone(by["erp"]["value"])


    def test_ramp_panels(self):
        from dashboard import charts
        data = [[f"2025-{m:02d}-01", 40.0 + m] for m in range(1, 13)] + [["2026-01-01", 55.0]]
        ps = charts.build_ramp({"RAMPAIALL": {"data": data}, "RAMPAIOPENAI": {"data": data[:1]}})
        self.assertEqual([p["id"] for p in ps], ["m-ramp"])  # 缺資料的面板不顯示
        self.assertEqual(ps[0]["kpis"][0]["value"], "55.0%")
        self.assertIn("月變動 +3.0 pp、年變動 +14.0 pp", ps[0]["kpis"][0]["asof"])
        self.assertEqual(charts.build_ramp({}), [])

class FredExtTests(unittest.TestCase):
    def test_parse_csv_and_zip(self):
        import io, zipfile
        from dashboard import fred_ext as fx
        a = b"observation_date,AA,BB\n2026-01-01,1.5,\n2026-02-01,.,2\n"
        self.assertEqual(fx.parse_batch(a), {"AA": [("2026-01-01", 1.5)], "BB": [("2026-02-01", 2.0)]})
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("README.txt", "x")
            z.writestr("monthly.csv", a)
            z.writestr("daily.csv", b"observation_date,CC\n2026-01-02,3\n")
        self.assertEqual(set(fx.parse_batch(buf.getvalue())), {"AA", "BB", "CC"})
        self.assertEqual(fx.parse_batch(b"<html>error</html>"), {})

    def test_daily_cache_and_fallback(self):
        from datetime import datetime, timedelta, timezone
        from dashboard import fred_catalog, fred_ext as fx
        ids = [e[0] for e in fx.EXT]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertFalse(set(ids) & {c[0] for c in fred_catalog.CATALOG})
        rows = [(f"2025-{m:02d}-01", float(m)) for m in range(1, 13)]
        t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
        calls = []

        def fetch(chunk):
            calls.append(chunk)
            return {i: rows for i in chunk}
        first = fx.build([], None, fetch, t0)
        self.assertEqual(len(first["series"]), len(ids))
        store = {"index.json": json.dumps(first["index"]).encode(), **{k: json.dumps(v).encode() for k, v in first["files"].items()}}
        calls.clear()
        again = fx.build([], store.__getitem__, fetch, t0 + timedelta(hours=5))
        self.assertEqual(calls, [])  # 20 小時內不重抓
        self.assertEqual(again["files"], first["files"])

        def broken(chunk):
            raise RuntimeError("down")
        errs = []
        old = fx.build(errs, store.__getitem__, broken, t0 + timedelta(hours=30))
        self.assertEqual(len(old["series"]), len(ids))  # 抓取失敗時沿用舊值，且下一輪會再試
        self.assertEqual(old["index"]["fetched_at"], first["index"]["fetched_at"])
        self.assertTrue(errs)
        fx.build([], store.__getitem__, fetch, t0 + timedelta(hours=30))
        self.assertTrue(calls)

class ValuationTests(unittest.TestCase):
    HEAD = "Date,SP500,Dividend,Earnings,Consumer Price Index,Long Interest Rate,Real Price,Real Dividend,Real Earnings,PE10\n"

    def _run(self, months_ago, spx=None):
        from datetime import datetime, timedelta
        from dashboard import charts
        now = datetime.now().replace(day=1)
        ds = [(now - timedelta(days=30 * k)).strftime("%Y-%m-01") for k in (months_ago + 2, months_ago)]
        body = self.HEAD + f"{ds[0]},6000,,300,,,,,,40\n{ds[1]},6600,,,,,,,,44\n"
        with mock.patch.object(fetchers, "http_get", return_value=body.encode()):
            return ds, charts.shiller_valuation(spx)

    def test_carry_eps_and_live_point(self):
        ds, v = self._run(0, {"dates": ["2999-01-02"], "close": [6900.0]})
        self.assertEqual(v["pe"], [(ds[0], 20.0), (ds[1], 22.0), ("2999-01-02", 23.0)])
        self.assertEqual(v["cape"][-1], ("2999-01-02", 46.0))
        self.assertEqual(v["eps_asof"], ds[0][:7])

    def test_stale_source_is_rejected(self):
        with self.assertRaises(RuntimeError):
            self._run(6)

class TwOfficialTests(unittest.TestCase):
    def test_margin_ratio_and_futures(self):
        from datetime import datetime
        from dashboard import autofill as af

        def get(url, **k):
            if "taifex" in url:
                return json.dumps([{"Date": "20261222", "ContractCode": "臺股期貨", "Item": i, "OpenInterest(Net)": n,
                                    "OpenInterest(Long)": "3849", "OpenInterest(Short)": "109015"}
                                   for i, n in (("投信", "5"), ("外資及陸資", "-105166"))]).encode()
            if "20261223" in url:  # 當日尚未公布 → 往前一個交易日
                return json.dumps({"stat": "很抱歉，沒有符合條件的資料!"}).encode()
            if "MI_MARGN" in url:
                tb = [{"data": [["融資金額(仟元)", "", "", "", "", "1,000"]]},
                      {"data": [["2330", "台積電", "", "", "", "", "1"], ["0050", "台灣50", "", "", "", "", "10"]]}]
            else:
                tb = [{}, {"fields": ["證券代號", "收盤價"], "data": [["2330", "1,000.00"], ["0050", "60.0"]]}]
            return json.dumps({"stat": "OK", "date": "20261222", "tables": tb}).encode()
        with mock.patch.object(fetchers, "http_get", side_effect=get):
            m, f = af.margin_ratio(datetime(2026, 12, 23)), af.foreign_futures()
        self.assertEqual((m["value"], m["asof"]), (160.0, "2026-12-22"))
        self.assertEqual((f["value"], f["asof"]), (-105166, "2026-12-22"))
        self.assertTrue(af.merge({"margin_ratio": {"value": 1, "asof": "2026-12-22"}}, {"margin_ratio": m})["margin_ratio"]["auto"])

    def test_foreign_futures_levels(self):
        from dashboard import indicators
        for v, lv in ((-85000, 0), (-85001, 1), (-100000, 1), (-105166, 2), (5000, 0)):
            rows = indicators.build(indicators.Ctx({}, {}, {"foreign_futures_net_oi": {"value": v, "asof": "2026-12-22"}}))
            self.assertEqual(next(r for r in rows if r["key"] == "foreign_fut")["level"], lv, v)

if __name__ == "__main__":
    unittest.main()


class MarketAutofillTests(unittest.TestCase):
    def test_parse_zs_data(self):
        from dashboard import market
        html = '<html><script>window.ZS_DATA = {"date":"2026-10-09","rows":[{"code":"2330","name":"台積電","s":"a};b"}]};</script></html>'
        d = market.parse_zs_data(html)
        self.assertEqual(d["rows"][0]["code"], "2330")

    def test_parse_chain(self):
        from dashboard import market
        themes = [{"group": "先進封裝", "items": [{"name": "CoWoS", "md": "## 上游 (1)\n\n- **3167 大量** (x)\n\n## 下游 (1)\n- **3131 弘塑** (y)\n## 相關公司 (1)\n- **3037 欣興** (z)"}]}]
        c = market.parse_chain(themes)
        self.assertEqual(c["3167"][0]["pos"], "上游")
        self.assertEqual(c["3131"][0]["pos"], "下游")
        self.assertEqual(c["3037"][0]["pos"], "相關")

    def test_extractors(self):
        from dashboard import autofill as a
        self.assertEqual(a._ndc("8月景氣燈號續亮紅燈 分數38分"), 38)
        self.assertEqual(a._ism("ISM manufacturing PMI rises to 49.8 in September"), 49.8)
        self.assertEqual(a._fut_oi("外資台指期淨空單增至32,150口"), -32150)
        self.assertEqual(a._export("9月外銷訂單年減3.2%"), -3.2)
        self.assertEqual(a._pct_in(100, 220)("大盤融資維持率降至158.3%"), 158.3)
        self.assertIsNone(a._pct_in(100, 220)("融資維持率逼近130%警戒線，台股賣壓能否降溫"))
        self.assertIsNone(a._ndc("景氣燈號 100分"))
        self.assertFalse(a._month_ok("4月外銷訂單年增48%", "2026-09-24"))
        self.assertTrue(a._month_ok("8月外銷訂單年增20%", "2026-09-24"))
        self.assertTrue(a._month_ok("12月景氣燈號", "2026-01-27"))

    def test_search_values_end_to_end(self):
        from dashboard import autofill as a
        fake = {
            "景氣燈號 分": [{"title": "4月景氣燈號 30分", "time": "2026-09-27T01:00:00Z", "source": "x", "link": ""},
                          {"title": "8月景氣燈號亮紅燈 41分", "time": "2026-09-26T01:00:00Z", "source": "x", "link": ""}],
            "ISM manufacturing PMI": [{"title": "ISM non-manufacturing PMI 54.9", "time": "2026-10-05T00:00:00Z", "source": "x", "link": ""},
                                      {"title": "ISM manufacturing PMI rises to 49.1", "time": "2026-10-01T00:00:00Z", "source": "x", "link": ""}],
        }
        fake["S&P 500 forward P/E ratio"] = [
            {"title": "Consumer Staples Forward P/E at 23.8x, overtaking the S&P 500", "time": "2026-10-21T00:00:00Z", "source": "x", "link": ""},
            {"title": "S&P 500 forward 12-month P/E ratio is 22.4", "time": "2026-10-18T00:00:00Z", "source": "x", "link": ""}]
        with mock.patch.object(a, "_search", side_effect=lambda q, lang, days: fake.get(q, [])):
            errs = []
            out = a.search_values(errs)
        self.assertEqual(errs, [])
        self.assertEqual(out["ndc_signal"]["value"], 41)
        self.assertEqual(out["ism_pmi"]["value"], 49.1)
        self.assertEqual(out["spx_fwd_pe"]["value"], 22.4)

    def test_merge_prefers_newer(self):
        from dashboard import autofill as a
        manual = {"ism_pmi": {"value": 48.0, "asof": "2026-08-01"}, "ndc_signal": {"value": None, "asof": None}}
        auto = {"ism_pmi": {"value": 49.5, "asof": "2026-10-01", "note": "自動"}, "ndc_signal": {"value": 33, "asof": "2026-09-27", "note": "自動"}}
        m = a.merge(manual, auto)
        self.assertEqual(m["ism_pmi"]["value"], 49.5)
        self.assertEqual(m["ndc_signal"]["value"], 33)
        m = a.merge({"ism_pmi": {"value": 48.0, "asof": "2026-11-01"}}, auto)
        self.assertEqual(m["ism_pmi"]["value"], 48.0)

    def test_ttm_yoy(self):
        from dashboard import autofill as a
        pts = [(f"2025-0{i}-30", 10.0) for i in range(1, 5)] + [(f"2026-0{i}-30", 12.0) for i in range(1, 5)]
        self.assertAlmostEqual(a._ttm_yoy(pts)[0], 20.0)
        self.assertAlmostEqual(a._ttm_yoy(pts[-5:])[0], 20.0)  # 只有 5 季：最新一季對去年同季


class IntegrateTests(unittest.TestCase):
    def test_merge_and_news_link(self):
        from dashboard import integrate as ig
        cross = [{"symbol": "2330.TW", "name": "台積電", "market": "台灣", "asset": "股票", "sector": "半導體", "news": 0}]
        mk = ig.to_screen_rows([
            {"code": "2330", "name": "台積電", "mkt": "上市", "region": "台股", "score": 60, "chain": [{"theme": "CoWoS", "group": "g", "pos": "上游"}]},
            {"code": "3131", "name": "弘塑", "mkt": "上櫃", "region": "台股", "score": 70, "chain": [{"theme": "CoWoS", "group": "g", "pos": "下游"}]},
            {"code": "MU", "name": "Micron Technology, Inc. Common Stock", "mkt": "NASDAQ", "region": "美股", "score": 80, "mcap": 1e11},
        ])
        rest = ig.merge_dups(cross, mk)
        self.assertEqual([r["symbol"] for r in rest], ["3131.TWO", "MU"])
        self.assertEqual(cross[0]["chain"][0]["theme"], "CoWoS")
        items = [
            {"title": "Micron shares surge on HBM demand", "lang": "en", "time": "", "tags": [{"theme": "memory", "dir": 1}]},
            {"title": "弘塑接單強勁 營收創新高", "lang": "zh", "time": "", "tags": [{"theme": "ai_semis", "dir": 1}]},
        ]
        stats = ig.link_news(cross, rest, items)
        self.assertIn("MU", items[0]["mk_benefit"])
        self.assertIn("3131.TWO", items[1]["mk_benefit"])
        self.assertIn("2330.TW", items[1]["mk_benefit"])  # 供應鏈傳導
        self.assertEqual(stats["3131.TWO"]["mentions"], 1)
        self.assertGreater(stats["3131.TWO"]["news"], stats["2330.TW"]["news"])
        ig.score_full(rest)
        self.assertIsNotNone(rest[0]["score"])


class ArticleTests(unittest.TestCase):
    def test_extract_ld_json(self):
        from dashboard import article
        page = '<script type="application/ld+json">{"@type":"NewsArticle","articleBody":"台積電今日公布第三季財報，營收創新高，毛利率與營業利益率皆優於市場預期，法人看好後市。\\n公司表示人工智慧相關需求依舊強勁，將上修全年資本支出並加速先進封裝產能擴充。\\n訂閱電子報"}</script>'
        out = article.extract(page)
        self.assertEqual(len(out), 2)
        self.assertTrue(out[0].startswith("台積電"))

    def test_extract_paragraphs_and_limit(self):
        from dashboard import article
        long = "A" * 300
        page = "<article>" + "".join(f"<p>Paragraph {i} text that is clearly long enough to count as content. {long}</p>" for i in range(8)) + "<p>Subscribe to our newsletter for more</p></article>"
        out = article.extract(page)
        self.assertLessEqual(sum(len(p) for p in out), article.MAX_CHARS + 5)
        self.assertTrue(all("newsletter" not in p for p in out))

    def test_rss_summary(self):
        rss = (b'<?xml version="1.0"?><rss><channel><item><title>Fed holds rates</title><link>https://x</link>'
               b'<description>&lt;p&gt;The Federal Reserve kept rates unchanged on Wednesday, citing sticky inflation.&lt;/p&gt;</description></item></channel></rss>')
        with mock.patch.object(fetchers, "http_get", return_value=rss):
            items = fetchers.rss_items("u", "CNBC", "en")
        self.assertIn("Federal Reserve kept rates", items[0]["summary"])


class FredCatalogTests(unittest.TestCase):
    def test_build_and_freq(self):
        from dashboard import fred_catalog as fc
        monthly = [(f"20{y:02d}-{m:02d}-01", float(m)) for y in range(10, 26) for m in range(1, 13)]
        daily = [((__import__("datetime").date(2010, 1, 1) + __import__("datetime").timedelta(days=i)).isoformat(), 1.0) for i in range(6000)]
        get = lambda sid, start: daily if sid.startswith("DGS") else monthly
        errs = []
        out = fc.build(errs, get)
        self.assertEqual(out["series"]["UNRATE"]["freq"], "月")
        self.assertEqual(out["series"]["DGS10"]["freq"], "日")
        self.assertTrue(all(d >= fc.DAILY_START for d, _ in out["series"]["DGS10"]["data"]))
        self.assertGreater(len(out["series"]), 80)
