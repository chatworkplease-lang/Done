#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Impulse‑Pullback tester.
GUI (PySide6) + async‑worker (python‑binance) в одном файле.
Запуск с --worker → воркер; без --worker → GUI.
"""
from __future__ import annotations
import os, sys, json, urllib.request
from typing import Dict, Any, List

# ---------------------------------------------------------------------------#
#                      ============  GUI HELPERS  ============               #
# ---------------------------------------------------------------------------#

# --- DPI‑friendly Qt attributes (ставим до QApplication) --------------------
os.environ["QT_ENABLE_HIGHDPI_SCALING"] = "1"
os.environ["QT_SCALE_FACTOR_ROUNDING_POLICY"] = "RoundPreferFloor"

from PySide6.QtCore import Qt, QProcess
from PySide6.QtGui import QGuiApplication, QIcon
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QTabWidget, QSplitter,
    QVBoxLayout, QHBoxLayout, QFormLayout, QToolBar, QStatusBar,
    QLabel, QPushButton, QSizePolicy,
    QSpinBox, QDoubleSpinBox, QTextEdit, QLineEdit, QComboBox,
    QListWidget, QListWidgetItem,
    QTableWidget, QTableWidgetItem, QHeaderView,
)



# ---------------------------------------------------------------------------#
#                                DATA HELPERS                                #
# ---------------------------------------------------------------------------#
def load_symbols() -> list[str]:
    url = "https://api.binance.com/api/v3/exchangeInfo"
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            data = json.load(resp)
        return sorted({s["symbol"] for s in data["symbols"]
                       if s.get("status") == "TRADING"})
    except Exception:
        return ["BTCUSDT", "ETHUSDT", "BNBUSDT"]

ALL_SYMBOLS: list[str] = load_symbols()

# ---------------------------------------------------------------------------#
#                             REUSABLE WIDGETS                               #
# ---------------------------------------------------------------------------#
class SymbolSelect(QWidget):
    """Поле поиска + список с мультивыбором монет."""
    def __init__(self, symbols: list[str]):
        super().__init__()
        vbox = QVBoxLayout(self)
        self.filter_edit = QLineEdit(placeholderText="Поиск монеты…")
        vbox.addWidget(self.filter_edit)

        self.listw = QListWidget(selectionMode=QListWidget.MultiSelection)
        for s in symbols:
            self.listw.addItem(QListWidgetItem(s))
        vbox.addWidget(self.listw, stretch=1)

        self.filter_edit.textChanged.connect(self._apply_filter)

    def _apply_filter(self, text: str):
        text = text.upper()
        for i in range(self.listw.count()):
            item = self.listw.item(i)
            item.setHidden(text not in item.text())

    # --- API ----------------------------------------------------------------
    def selected(self) -> list[str]:
        return [itm.text() for itm in self.listw.selectedItems()]

    def select_all(self):
        self.listw.selectAll()
        self.filter_edit.clear()            # сброс фильтра

    def clear_selection(self):
        self.listw.clearSelection()


class ResultsTable(QTableWidget):
    COLS = ["Symbol", "Candles", "Impulses", "Pullbacks", "Hit %"]
    def __init__(self):
        super().__init__(0, len(self.COLS))
        self.setHorizontalHeaderLabels(self.COLS)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.verticalHeader().setVisible(False)
        self.setEditTriggers(QTableWidget.NoEditTriggers)
        self._stats: Dict[str, Dict[str, Any]] = {}

    # --- public -------------------------------------------------------------
    def update_symbol(self, symbol: str, stat: Dict[str, Any]):
        row = self._ensure_row(symbol)
        values = [
            symbol,
            stat.get("candles_tested", 0),
            stat.get("impulse_candles", 0),
            stat.get("pullback_hits", 0),
            stat.get("hit_ratio_%", 0),
        ]
        for col, val in enumerate(values):
            self.setItem(row, col, QTableWidgetItem(str(val)))
        self._stats[symbol] = stat
        self._update_totals()

    # --- internal -----------------------------------------------------------
    def _ensure_row(self, symbol: str) -> int:
        for r in range(self.rowCount()):
            if self.item(r, 0).text() == symbol:
                return r
        self.insertRow(self.rowCount())
        return self.rowCount() - 1

    def _update_totals(self):
        if not self._stats:
            return
        agg = {
            "candles_tested":  sum(s["candles_tested"]  for s in self._stats.values()),
            "impulse_candles": sum(s["impulse_candles"] for s in self._stats.values()),
            "pullback_hits":   sum(s["pullback_hits"]   for s in self._stats.values()),
        }
        agg["hit_ratio_%"] = round(
            agg["pullback_hits"] / agg["impulse_candles"] * 100, 2
        ) if agg["impulse_candles"] else 0

        row = self._ensure_row("Σ TOTAL")
        for col, key in enumerate(["Σ TOTAL", *agg.values()]):
            self.setItem(row, col, QTableWidgetItem(str(key)))
        font = self.item(row, 0).font()
        font.setBold(True)
        for col in range(self.columnCount()):
            self.item(row, col).setFont(font)


class DetailedResultsTable(QTableWidget):
    COLS = ["Entry Time", "Growth %", "Pullback %", "Bars Until PB", "Status"]
    def __init__(self):
        super().__init__(0, len(self.COLS))
        self.setHorizontalHeaderLabels(self.COLS)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.verticalHeader().setVisible(False)
        self.setEditTriggers(QTableWidget.NoEditTriggers)

    def show_rows(self, rows: list[dict]):
        self.setRowCount(0)
        for row in rows:
            items = [
                str(row.get("entry_time", "")),
                str(row.get("growth_%", "")),
                str(row.get("pullback_%", "")),
                str(row.get("bars_until_pullback", "")),
                str(row.get("status", "")),
            ]
            r = self.rowCount()
            self.insertRow(r)
            for c, txt in enumerate(items):
                self.setItem(r, c, QTableWidgetItem(txt))

# ---------------------------------------------------------------------------#
#                                UI FACTORY                                  #
# ---------------------------------------------------------------------------#
class UiFactory:
    """Создаёт и связывает все GUI‑элементы.
    Business‑logic callbacks (run_worker, collect_stdout, ...) инжектируются
    из BacktestTab, так что сама бизнес‑логика НЕ меняется.
    """
    def __init__(self, parent: QWidget):
        self.parent = parent
        self.detailed_results: Dict[str, list[dict]] = {}

        # --- [1] Панель параметров ------------------------------------------
        self.tf_cb = QComboBox()
        self.tf_cb.addItems(["1m","3m","5m","15m","30m","1h","2h","4h","6h","8h","12h","1d","3d","1w","1M"])
        self.tf_cb.setCurrentText("15m")
        self.tf_cb.setMinimumWidth(90)

        self.pull_sb = QDoubleSpinBox(suffix=" %", minimum=1, maximum=100, value=5)
        self.win_sb  = QSpinBox(minimum=1, maximum=100, value=10)
        self.limit_sb= QSpinBox(minimum=1, maximum=10_000, value=1000)
        self.start_le= QLineEdit(placeholderText="start (опц.)")
        self.end_le  = QLineEdit(placeholderText="end (опц.)")

        # форм‑layout автоматически выравнивает подписи
        form = QFormLayout()
        form.addRow("TF:", self.tf_cb)
        form.addRow("Откат ≥", self.pull_sb)
        form.addRow("Окно баров", self.win_sb)
        form.addRow("Свечей", self.limit_sb)
        form.addRow("Start", self.start_le)
        form.addRow("End",   self.end_le)
        param_box = QWidget(); param_box.setLayout(form)

        # --- [2] Селектор монет --------------------------------------------
        self.symbol_sel = SymbolSelect(ALL_SYMBOLS)

        # --- [3] Таблицы ----------------------------------------------------
        self.results_tbl  = ResultsTable()
        self.details_tbl  = DetailedResultsTable()

        # --- [4] Лог --------------------------------------------------------
        self.log = QTextEdit(readOnly=True, maximumHeight=140)
        self.log.setFontFamily("Consolas, monospace")

        # --- [5] Layout’ы через QSplitter ----------------------------------
        splitter_h = QSplitter(Qt.Horizontal)   # слева список монет, справа результаты
        splitter_v = QSplitter(Qt.Vertical)     # верх – summary, низ – details

        splitter_h.addWidget(self.symbol_sel)
        splitter_h.addWidget(splitter_v)
        splitter_h.setStretchFactor(0, 0)       # список монет фикс. ширина
        splitter_h.setStretchFactor(1, 1)

        splitter_v.addWidget(self.results_tbl)
        splitter_v.addWidget(self.details_tbl)
        splitter_v.setStretchFactor(0, 3)
        splitter_v.setStretchFactor(1, 2)

        # --- [6] Итоговый главный layout -----------------------------------
        v_main = QVBoxLayout(parent)
        v_main.addWidget(param_box)
        v_main.addWidget(splitter_h, stretch=1)
        v_main.addWidget(self.log)

        # --- [7] Toolbar + StatusBar ---------------------------------------
        self.toolbar = QToolBar("MainToolbar")
        self.btn_run = QPushButton("▶ Запустить")
        self.btn_sel_all = QPushButton("Выбрать все")
        self.toolbar.addWidget(self.btn_run)
        self.toolbar.addWidget(self.btn_sel_all)

# ---------------------------------------------------------------------------#
#                                MAIN TAB                                    #
# ---------------------------------------------------------------------------#
class BacktestTab(QWidget):
    def __init__(self):
        super().__init__()
        self.ui = UiFactory(self)

        # процессы
        self.procs: list[QProcess] = []
        self.buffers: Dict[QProcess, bytearray] = {}

        # --- signals -------------------------------------------------------
        self.ui.btn_run.clicked.connect(self._launch_all)
        self.ui.btn_sel_all.clicked.connect(self.ui.symbol_sel.select_all)
        self.ui.results_tbl.itemSelectionChanged.connect(self._on_result_selected)

    # -------- helpers (построение арг‑строки для воркера) -------------------
    def _args_for_symbol(self, sym: str) -> list[str]:
        a = [
            "--symbol", sym,
            "--timeframe", self.ui.tf_cb.currentText(),
            "--pullback", str(self.ui.pull_sb.value()),
            "--window",   str(self.ui.win_sb.value()),
            "--limit",    str(self.ui.limit_sb.value()),
        ]
        if self.ui.start_le.text(): a += ["--start", self.ui.start_le.text()]
        if self.ui.end_le.text():   a += ["--end",   self.ui.end_le.text()]
        return a

    # -------- slots ---------------------------------------------------------
    def _launch_all(self):
        symbols = self.ui.symbol_sel.selected()
        if not symbols:
            self.ui.log.append("⚠️  Нет выбранных монет.")
            return

        # очистка
        for p in self.procs: p.kill()
        self.procs.clear(); self.buffers.clear()
        self.ui.results_tbl.setRowCount(0); self.ui.details_tbl.setRowCount(0); self.ui.log.clear()

        for sym in symbols:
            proc = QProcess(self)
            proc.setProcessChannelMode(QProcess.MergedChannels)
            proc.readyReadStandardOutput.connect(lambda p=proc: self._collect_stdout(p))
            proc.finished.connect(lambda ec, es, s=sym, p=proc: self._process_result(s, p))
            cmd = ["--worker", *self._args_for_symbol(sym)]

            if getattr(sys, 'frozen', False):     # exe‑режим
                proc.start(sys.executable, cmd)
            else:                                 # скрипт‑режим
                proc.start(sys.executable, [sys.argv[0], *cmd])

            self.procs.append(proc)
            self.buffers[proc] = bytearray()
            self.ui.log.append(f"🚀 {sym}: запущен воркер.")

    def _collect_stdout(self, proc: QProcess):
        self.buffers[proc] += proc.readAllStandardOutput().data()

    def _process_result(self, symbol: str, proc: QProcess):
        raw = self.buffers.get(proc, b"").decode(errors="ignore").strip()
        try:
            data = json.loads(raw)
            if "error" in data:
                self.ui.log.append(f"❌ {symbol}: worker error: {data['error']}\n{data.get('trace', '')[:300]}")
                return
            self.ui.detailed_results[symbol] = data.get("rows", [])
            self.ui.results_tbl.update_symbol(symbol, data["summary"])
            self.ui.log.append(f"✅ {symbol}: готово.")
        except Exception as e:
            self.ui.log.append(f"❌ {symbol}: ошибка разбора вывода ({e}).\n{raw[:300]}")

    def _on_result_selected(self):
        sel = self.ui.results_tbl.selectedItems()
        if not sel:
            self.ui.details_tbl.setRowCount(0)
            return
        sym = sel[0].text()
        rows = self.ui.detailed_results.get(sym, [])
        self.ui.details_tbl.show_rows(rows)

# ---------------------------------------------------------------------------#
#                               MAIN WINDOW                                  #
# ---------------------------------------------------------------------------#
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Impulse‑Pullback Tester")
        self.setMinimumSize(900, 560)
        self.setStyleSheet("QToolBar{spacing:8px;}")

        # --- вкладка --------------------------------------------------------
        self.tab = BacktestTab()
        tabs = QTabWidget(); tabs.addTab(self.tab, "Бэктест")
        self.setCentralWidget(tabs)

        # --- тулбар + статус‑бар -------------------------------------------
        self.addToolBar(Qt.TopToolBarArea, self.tab.ui.toolbar)
        self.setStatusBar(QStatusBar())

# ---------------------------------------------------------------------------#
#                            ============  WORKER  ============              #
# ---------------------------------------------------------------------------#
# >>>  Воркер КАК БЫЛ, так и остаётся  (ниже в коде без изменений)  <<<
# ---------------------------------------------------------------------------#
import asyncio, time, argparse
from datetime import datetime
from typing import List
from binance import AsyncClient

SEMAPHORE = asyncio.Semaphore(5); REQ_PAUSE = 0.1

async def _fetch_chunk(ac: AsyncClient, symbol: str, interval: str,
                       start_ms: int, end_ms: int, limit: int = 1000):
    async with SEMAPHORE:
        res = await ac.get_klines(symbol=symbol.upper(), interval=interval,
                                  startTime=start_ms, endTime=end_ms, limit=limit)
        await asyncio.sleep(REQ_PAUSE); return res

async def fetch_klines(symbol: str, interval: str,
                       limit=1000, start=None, end=None) -> List[List[Any]]:
    ac = await AsyncClient.create()
    try:
        if not start and not end:
            return await ac.get_klines(symbol=symbol.upper(),
                                       interval=interval, limit=limit)
        start_ts = AsyncClient._date_to_milliseconds(start or "1 day ago UTC")
        end_ts   = AsyncClient._date_to_milliseconds(end) if end else int(time.time()*1000)
        out: List[List[Any]] = []
        while start_ts < end_ts:
            chunk = await _fetch_chunk(ac, symbol, interval, start_ts, end_ts)
            if not chunk: break
            out.extend(chunk); start_ts = chunk[-1][0] + 1
        return out
    finally:
        await ac.close_connection()

async def backtest(symbol, interval, pullback_pct, window, limit, start, end):
    klines = await fetch_klines(symbol, interval, limit, start, end)
    rows: List[Dict[str, Any]] = []; impulse = hits = 0
    for idx, k in enumerate(klines):
        o, c = float(k[1]), float(k[4]); growth = (c - o)/o*100
        if growth < 15: continue
        impulse += 1; peak = c; pulled = False
        for ahead in range(1, window+1):
            if idx+ahead >= len(klines): break
            low = float(klines[idx+ahead][3]); drop = (peak-low)/peak*100
            if drop >= pullback_pct:
                hits += 1; pulled = True
                rows.append({
                    "entry_time": datetime.fromtimestamp(k[0]/1000)
                                   .isoformat(" ", "seconds"),
                    "bars_until_pullback": ahead,
                    "growth_%": round(growth,2),
                    "pullback_%": round(drop,2),
                }); break
        if not pulled:
            rows.append({
                "entry_time": datetime.fromtimestamp(k[0]/1000)
                                   .isoformat(" ", "seconds"),
                "growth_%": round(growth,2),
                "status": "no pullback within window",
            })
    summary = {
        "impulse_candles": impulse, "pullback_hits": hits,
        "hit_ratio_%": round(hits/impulse*100,2) if impulse else 0,
        "candles_tested": len(klines),
    }
    print(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False))

def _cli():
    p = argparse.ArgumentParser()
    p.add_argument("--symbol", required=True); p.add_argument("--timeframe", required=True)
    p.add_argument("--pullback", type=float, default=50); p.add_argument("--window", type=int, default=10)
    p.add_argument("--limit", type=int, default=1000)
    p.add_argument("--start"); p.add_argument("--end")
    return p.parse_args()

def run_worker_from_args():
    if '--worker' in sys.argv: sys.argv.remove('--worker')
    if sys.platform.startswith("win"):
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        a = _cli()
        asyncio.run(backtest(a.symbol, a.timeframe, a.pullback,
                             a.window, a.limit, a.start, a.end))
    except Exception as e:
        import traceback, textwrap
        print(json.dumps({
            "error": str(e),
            "trace": textwrap.dedent(traceback.format_exc())
        }, ensure_ascii=False))
        sys.exit(1)


# ---------------------------------------------------------------------------#
#                                    MAIN                                    #
# ---------------------------------------------------------------------------#
if __name__ == "__main__":
    if "--worker" in sys.argv:
        run_worker_from_args()
    else:
        app = QApplication(sys.argv)
        app.setStyle("Fusion")                  # кроссплатформенный стиль
        mw = MainWindow(); mw.show()
        sys.exit(app.exec())
