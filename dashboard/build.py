"""彙整所有資料 → 單一 JSON（前端 web/index.html 讀取）。"""
from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import article, autofill, charts, fred_catalog, fred_ext, fetchers, indicators, integrate, market, news, scenarios, screener
from .themes import THEMES
from .universe import META, OVERVIEW, UNIVERSE

ROOT = Path(__file__).resolve().parent.parent
MANUAL_PATH = ROOT / "config" / "manual_indicators.json"

FRED_IDS = ["EFFR", "DGS1", "DGS2", "DGS10", "CPIAUCSL", "T5YIE", "SAHMREALTIME", "T10Y2Y",
            "BAMLH0A0HYM2", "NCBEILQ027S", "GDP"]
FRED_IDS += [x for x in dict.fromkeys(charts.CHART_FRED) if x not in FRED_IDS]

TPE = timezone(timedelta(hours=8))


def load_manual() -> dict:
    try:
        return json.loads(MANUAL_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _yahoo_all(get, errors):
    out = {}
    syms = [u[0] for u in UNIVERSE]

    def one(s):
        try:
            return s, get(s)
        except Exception as e:  # noqa: BLE001
            return s, e

    with ThreadPoolExecutor(max_workers=10) as ex:
        for s, res in ex.map(one, syms):
            if isinstance(res, Exception):
                errors.append(f"行情 {s}：{str(res)[:100]}")
            else:
                out[s] = res
    return out


def _fred_all(get, errors):
    out = {}

    def one(s):
        try:
            return s, get(s)
        except Exception as e:  # noqa: BLE001
            return s, e

    with ThreadPoolExecutor(max_workers=6) as ex:
        for s, res in ex.map(one, FRED_IDS):
            if isinstance(res, Exception):
                errors.append(f"FRED {s}：{str(res)[:100]}")
            else:
                out[s] = res
    return out


def _prev_fred_ext(cache_dir: Path | None):
    """擴充序列的上一版：本機讀資料夾，GitHub Actions 讀已發布網站。"""
    if cache_dir:
        return lambda fn: (cache_dir / "fred_x" / fn).read_bytes()
    url = os.environ.get("PREV_DATA_URL")
    if url:
        base = url.rsplit("/", 1)[0] + "/fred_x/"
        return lambda fn: fetchers.http_get(base + fn, timeout=20, retries=0)
    return None


def collect(demo: bool = False, cache_dir: Path | None = None) -> dict:
    t0 = time.time()
    errors: list[str] = []
    if demo:
        from . import demo as dm
        yahoo = {s: dm.yahoo_history(s) for s, *_ in UNIVERSE}
        fred = {s: dm.fred_series(s) for s in FRED_IDS}
        news_items = [news.tag_item(i) for i in dm.news_items()]
        theme_sum = news.summarize(news_items)
        mk = dm.market()
    else:
        with ThreadPoolExecutor(max_workers=4) as ex:
            fy = ex.submit(_yahoo_all, fetchers.yahoo_history, errors)
            ff = ex.submit(_fred_all, fetchers.fred_series, errors)
            fn = ex.submit(news.collect)
            fm = ex.submit(market.collect, errors)
            yahoo, fred = fy.result(), ff.result()
            news_items, theme_sum, nerr = fn.result()
            errors.extend(nerr)
            mk = fm.result()

    # FRED 失敗時，10 年期殖利率以 Yahoo ^TNX 備援
    if "DGS10" not in fred and "^TNX" in yahoo:
        h = yahoo["^TNX"]
        fred["DGS10"] = list(zip(h["dates"], h["close"]))
        errors.append("FRED DGS10 改用 Yahoo ^TNX 備援")

    # 新聞內文節錄（沿用上一版已發布的節錄，只抓新新聞）
    art_stats = {}
    if not demo:
        art_stats = article.enrich(news_items, errors, os.environ.get("PREV_DATA_URL"))

    manual = load_manual()
    if not demo:
        manual = autofill.merge(manual, autofill.collect(yahoo, errors))
    nscore = news.ticker_news_scores(news_items)

    # 標的 → 相關主題
    sym_themes: dict[str, list[str]] = {}
    for th in THEMES:
        for s in th["up_benefit"] + th["up_hurt"]:
            sym_themes.setdefault(s, []).append(th["id"])

    rows = []
    for sym, h in yahoo.items():
        if len(h["close"]) < 30:
            continue
        m = META[sym]
        row = {"symbol": sym, **m, "currency": h.get("currency", ""), **screener.metrics(h),
               "news": round(nscore.get(sym, 0), 1), "themes": sym_themes.get(sym, [])}
        rows.append(row)

    # 台美全市場：轉成篩選格式、與跨資產池去重、連結新聞
    mk_rows = integrate.merge_dups(rows, integrate.to_screen_rows(mk["rows"]))
    stats = integrate.link_news(rows, mk_rows, news_items)
    for r in rows + mk_rows:
        st = stats.get(r["symbol"])
        if st:
            r["news"] = round((r.get("news") or 0) + st["news"], 1)
            r["mentions"] = st["mentions"]
    integrate.theme_market_leaders(theme_sum, news_items)

    # 個股本益比 / 預估本益比（Yahoo quote）
    quotes = {}
    if demo:
        from . import demo as dm
        quotes = dm.quotes([r["symbol"] for r in rows + mk_rows])
    else:
        try:
            syms = [r["symbol"] for r in rows + mk_rows if r.get("asset") in ("股票", "ETF")]
            quotes = fetchers.yahoo_quotes(syms)
        except Exception as e:  # noqa: BLE001
            errors.append(f"個股本益比（Yahoo quote）：{str(e)[:100]}")
    for r in rows + mk_rows:
        q = quotes.get(r["symbol"]) or {}
        if q.get("trailingPE") and 0 < q["trailingPE"] < 2000:
            r["pe"] = round(q["trailingPE"], 1)
        elif r.get("pe") is not None and not isinstance(r.get("pe"), (int, float)):
            r.pop("pe", None)
        if q.get("forwardPE") and 0 < q["forwardPE"] < 2000:
            r["fpe"] = round(q["forwardPE"], 1)
    integrate.score_full(mk_rows)
    screener.score_all(rows)
    for r in rows:
        for k, v in list(r.items()):
            if isinstance(v, float):
                r[k] = round(v, 4 if k == "last" else 2)

    # S&P 500 本益比 / Shiller CAPE（Shiller 官方資料；備援 multpl.com）
    valuation = {}
    if demo:
        valuation = dm.valuation()
    else:
        try:
            valuation = charts.shiller_valuation(yahoo.get("^GSPC"))
        except Exception as e:  # noqa: BLE001
            errors.append(f"Shiller 估值資料（改用 multpl 備援）：{str(e)[:100]}")
            for key, path in (("pe", "s-p-500-pe-ratio"), ("cape", "shiller-pe")):
                try:
                    valuation[key] = charts.multpl_table(path)
                except Exception as e2:  # noqa: BLE001
                    errors.append(f"multpl {path}：{str(e2)[:100]}")
    chart_data = charts.build(fred, yahoo, valuation, manual.get("spx_fwd_pe"))
    chart_data["monitor"] = charts.build_monitor(fred, yahoo)
    fred_cat = fred_catalog.build(errors, dm.fred_catalog_get if demo else None)
    if demo:
        fx = fred_ext.build(errors, None, lambda ids: {i: dm.fred_series(i) for i in ids})
    else:
        fx = fred_ext.build(errors, _prev_fred_ext(cache_dir))
    chart_data["monitor"] += charts.build_ramp(fred_cat["series"])
    fred_cat["series"].update({k: v for k, v in fx["series"].items() if k not in fred_cat["series"]})
    fred_cat["cats"] = list(dict.fromkeys(fred_cat["cats"] + [s["cat"] for s in fx["series"].values()]))
    chart_data["overview"] = charts.build_overview(yahoo)

    ctx = indicators.Ctx(yahoo, fred, manual)
    ind_rows = indicators.build(ctx)
    ind_rows.append(indicators.breadth_row(rows))
    if valuation.get("pe"):
        for r in ind_rows:
            if r["key"] == "spx_pe":
                d, v = valuation["pe"][-1]
                r["note"] = (r.get("note") or "") + f"｜本益比（TTM）{v:.1f}x（{d}，{valuation.get('src', 'multpl.com')}）"
    sc = scenarios.evaluate(ind_rows)

    by_sym = {r["symbol"]: r for r in rows}
    overview = [by_sym[s] for s in OVERVIEW if s in by_sym]

    now = datetime.now(timezone.utc)
    return {
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generated_at_tpe": now.astimezone(TPE).strftime("%Y-%m-%d %H:%M"),
        "demo": demo,
        "elapsed_sec": round(time.time() - t0, 1),
        "counts": {"tickers": len(rows), "universe": len(UNIVERSE), "news": len(news_items), "market": len(mk["rows"]),
                   "fred": len(fred), "fred_total": len(FRED_IDS)},
        "groups": indicators.GROUPS,
        "indicators": ind_rows,
        "scenario": sc,
        "overview": overview,
        "screener": rows,
        "themes": theme_sum,
        "theme_names": {t["id"]: t["name"] for t in THEMES},
        "news": news_items,
        "article_stats": art_stats,
        "charts": chart_data,
        "fred_catalog": fred_cat,
        "fred_ext": fx,
        "spx_pe_ttm": valuation.get("pe", [[None, None]])[-1] if valuation.get("pe") else None,
        "market": {**{k: v for k, v in mk.items() if k != "rows"}, "rows": mk_rows},
        "names": _names(news_items, theme_sum, rows + mk_rows),
        "manual_asof": {k: v.get("asof") for k, v in manual.items() if isinstance(v, dict)},
        "errors": errors[:80],
        "error_count": len(errors),
    }


def _names(items, themes, allrows) -> dict:
    """新聞／主題中出現的全市場代號 → 名稱（前端標籤用）。"""
    names = {s: m["name"] for s, m in META.items()}
    by = {r["symbol"]: r.get("name", r["symbol"]) for r in allrows}
    for x in items + themes:
        for k in ("mk_benefit", "mk_hurt", "mk_related"):
            for sym in x.get(k, []):
                names.setdefault(sym, by.get(sym, sym))
    return names


def write_all(folder: Path, data: dict) -> None:
    """data.json（主資料）＋ market.json（台美全市場，體積大、前端延遲載入）。"""
    data = dict(data)
    mk = data.pop("market", None) or {"rows": []}
    data["market_meta"] = {k: v for k, v in mk.items() if k != "rows"} | {"count": len(mk["rows"])}
    write(folder / "market.json", mk)
    write(folder / "charts.json", data.pop("charts", None) or {"panels": []})
    fx = data.pop("fred_ext", None)
    if fx:
        for fn, d in fx["files"].items():
            write(folder / "fred_x" / fn, d)
        write(folder / "fred_x" / "index.json", fx["index"])
    write(folder / "fred.json", data.pop("fred_catalog", None) or {"series": {}})
    write(folder / "data.json", data)


def write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)
