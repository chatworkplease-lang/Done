#!/usr/bin/env python3
"""Back‑test worker that supports date ranges and respects Binance rate limits."""
from __future__ import annotations

import argparse, json, sys, asyncio, time
from datetime import datetime
from typing import List, Dict, Any, Optional

# Windows: корректный event‑loop
if sys.platform.startswith("win"):
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from binance import AsyncClient  # python‑binance >= 1.0.*

SEMAPHORE = asyncio.Semaphore(5)           # <= 5 одновременных запросов
REQ_PAUSE = 0.1                            # 100 мс – запас против лимита 1 200 req/min

async def _fetch_chunk(ac: AsyncClient, symbol: str, interval: str,
                       start_ms: int, end_ms: int, limit: int = 1000):
    async with SEMAPHORE:
        result = await ac.get_klines(
            symbol=symbol.upper(), interval=interval,
            startTime=start_ms, endTime=end_ms, limit=limit
        )
        await asyncio.sleep(REQ_PAUSE)
        return result

async def fetch_klines(symbol: str, interval: str,
                       limit: int = 1000,
                       start: Optional[str] = None,
                       end: Optional[str] = None) -> List[List[Any]]:
    """Загружает все свечи в диапазоне [start; end).

    Если обе даты не заданы – берётся `limit` последних свечей.
    """
    ac = await AsyncClient.create()            # корректный способ создать клиента
    try:
        if not start and not end:
            return await ac.get_klines(symbol=symbol.upper(),
                                       interval=interval, limit=limit)

        start_ts = AsyncClient._date_to_milliseconds(start or "1 day ago UTC")
        end_ts   = (AsyncClient._date_to_milliseconds(end)
                    if end else int(time.time() * 1000))

        klines: List[List[Any]] = []
        while start_ts < end_ts:
            chunk = await _fetch_chunk(ac, symbol, interval, start_ts, end_ts)
            if not chunk:
                break
            klines.extend(chunk)
            start_ts = chunk[-1][0] + 1        # +1 мс — избегаем дубликатов
        return klines
    finally:
        await ac.close_connection()

async def backtest(symbol: str, interval: str, pullback_pct: float, window: int,
                   limit: int, start: Optional[str], end: Optional[str]):
    klines = await fetch_klines(symbol, interval, limit, start, end)
    rows: List[Dict[str, Any]] = []
    impulse = hits = 0

    for idx, k in enumerate(klines):
        o, c = float(k[1]), float(k[4])
        growth = (c - o) / o * 100
        if growth < 15:
            continue
        impulse += 1
        peak = c
        pulled = False
        for ahead in range(1, window + 1):
            if idx + ahead >= len(klines):
                break
            low = float(klines[idx + ahead][3])
            drop = (peak - low) / peak * 100
            if drop >= pullback_pct:
                hits += 1
                pulled = True
                rows.append({
                    "entry_time": datetime.fromtimestamp(k[0] / 1000)
                                              .isoformat(" ", "seconds"),
                    "bars_until_pullback": ahead,
                    "growth_%": round(growth, 2),
                    "pullback_%": round(drop, 2),
                })
                break
        if not pulled:
            rows.append({
                "entry_time": datetime.fromtimestamp(k[0] / 1000)
                                              .isoformat(" ", "seconds"),
                "growth_%": round(growth, 2),
                "status": "no pullback within window",
            })

    summary = {
        "impulse_candles": impulse,
        "pullback_hits": hits,
        "hit_ratio_%": round(hits / impulse * 100, 2) if impulse else 0,
        "candles_tested": len(klines),
    }
    print(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False))

# ---------------------------- CLI ------------------------------------------
def _cli() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Impulse‑pullback tester (async, date‑range capable)")
    p.add_argument("--symbol", required=True)
    p.add_argument("--timeframe", required=True)
    p.add_argument("--pullback", type=float, default=50)
    p.add_argument("--window", type=int, default=10)
    p.add_argument("--limit", type=int, default=1000,
                   help="Candles if no --start/--end given")
    p.add_argument("--start",
                   help="Start date, e.g. 2024‑01‑01 or '30 days ago UTC'")
    p.add_argument("--end",
                   help="End date (exclusive). Default: now UTC")
    return p.parse_args()

def main():
    try:
        args = _cli()
        asyncio.run(backtest(args.symbol, args.timeframe, args.pullback,
                             args.window, args.limit, args.start, args.end))
    except Exception:
        import traceback
        print(traceback.format_exc())
        input("Press Enter to exit...")

if __name__ == "__main__":
    main()
