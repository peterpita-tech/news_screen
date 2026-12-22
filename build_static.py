"""產生靜態網站（GitHub Pages 用）：複製 web/ 並寫入最新 data.json 到 site/。
用法：python build_static.py [--demo] [--out site]
"""
import argparse
import shutil
from pathlib import Path

from dashboard import build

ROOT = Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--out", default="site")
    args = ap.parse_args()
    out = ROOT / args.out
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(ROOT / "web", out)
    data = build.collect(demo=args.demo)
    build.write_all(out, data)
    (out / ".nojekyll").write_text("")
    c = data["counts"]
    print(f"完成：{out}  標的 {c['tickers']}/{c['universe']}、新聞 {c['news']}、FRED {c['fred']}/{c['fred_total']}、錯誤 {data['error_count']}")
    from collections import Counter
    top = Counter(n.get("source", "") for n in data.get("news", [])).most_common(12)
    print("新聞來源：" + "、".join(f"{k} {v}" for k, v in top))
    for name in ("動區動趨", "BigGo財經", "FinancialTimes"):
        print(f"  {name}: {sum(1 for n in data.get('news', []) if name.lower() in n.get('source', '').lower().replace(' ', ''))} 則")
    fc = (data.get("fred_catalog") or {}).get("series", {})
    print(f"FRED 圖表序列：{len(fc)} 個")
    fx = data.get("fred_ext") or {}
    print(f"FRED 擴充序列：{len(fx.get('series', {}))} 個（新抓 {fx.get('fetched', 0)}、沿用 {fx.get('reused', 0)}，抓取時間 {(fx.get('index') or {}).get('fetched_at')}）")
    for p in (data.get("charts") or {}).get("panels", []):
        if p["id"] == "valuation":
            print("S&P 500 估值：" + "、".join(f"{k['label']} {k['value']}（{k.get('asof')}）" for k in p["kpis"]))
    a = data.get("article_stats") or {}
    print(f"新聞內文節錄：沿用 {a.get('reused', 0)}、新抓 {a.get('fetched', 0)}、失敗 {a.get('failed', 0)}")
    mk = data.get("market") or {"rows": []}
    print(f"台美全市場 {len(mk['rows'])} 檔、供應鏈對應 {mk.get('chain_matched', 0)} 檔、來源日期 {mk.get('meta')}")
    for r in data["indicators"]:
        if r.get("manual") or r.get("auto"):
            print(f"  [{'自動' if r.get('auto') else '手動'}] {r['key']}: {r['display']} ({r['asof']}) {r['status']} | {r.get('note', '')[:90]}")
    for e in data["errors"][:20]:
        print("  -", e)
    if c["tickers"] < c["universe"] * 0.5:
        raise SystemExit("行情抓取成功率過低，中止發布")


if __name__ == "__main__":
    main()
