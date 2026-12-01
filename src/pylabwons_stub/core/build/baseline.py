from pylabwons_stub.schema.dataframe import DataFrameHeir
from pylabwons_stub.schema.const.baseline import BASELINE
from pylabwons_stub.core.fetch.market import Market
from pylabwons_stub.core.fetch.number import Number
from pylabwons_stub.core.fetch.sector import Sector
from pylabwons_stub.env import HOST, PATH, RUNTIME
from datetime import datetime
from pathlib import Path
from typing import Callable, List, Union
import numpy as np
import pandas as pd
import pylabwons as lw
import json, os, xlsxwriter
pd.set_option('display.expand_frame_repr', False)
pd.set_option('future.no_silent_downcasting', True)


def _as_float(value) -> float:
    """숫자로 읽을 수 없는 값을 NaN 으로 돌려준다. (예: '흑자전환', '적자지속', 빈 문자열)

    float() 가 받아들이지 못하는 값과 무한대는 비어 있는 값으로 본다.
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        return np.nan
    return number if np.isfinite(number) else np.nan


class Baseline(DataFrameHeir):

    _metadata = ['logger', 'log', 'td',
                 'market', 'number', 'sector']

    def __init__(self, logger:Callable=print):
        self.logger = logger
        self.td = lw.TradingDate()
        with open(PATH.JSON.BUILD, 'r', encoding='utf-8') as f:
            self.log = lw.DataDictionary(json.load(f))

        self.market = Market(src=PATH.PARQUET.MARKET, logger=logger, td=self.td)
        self.number = Number(src=PATH.PARQUET.NUMBER, logger=logger)
        self.sector = Sector(src=PATH.PARQUET.SECTOR, logger=logger)

        try:
            super().__init__(pd.read_parquet(PATH.PARQUET.BASELINE, engine='pyarrow'))
            return
        except (ConnectionError, FileNotFoundError, IndexError, Exception):
            self._capture_baseline(
            PATH.PARQUET.SECTOR,
                PATH.PARQUET.MARKET,
                PATH.PARQUET.NUMBER
            )
        return

    def _capture_baseline(self, *args):
        self.logger(f'| CAPTURE BASELINE ON {self.log.market.date}')
        super().__init__(*args, method='join')

        self._typecast()
        self['fiftyTwoWeekHigh'] = np.fmax(self['close'], self['fiftyTwoWeekHigh'].fillna(self['close']))
        self['fiftyTwoWeekLow'] = np.fmin(self['close'], self['fiftyTwoWeekLow'].fillna(self['close']))
        self['fiftyTwoWeekHighPct'] = round(100 * (self['close'] / self['fiftyTwoWeekHigh'] - 1), 2)
        self['fiftyTwoWeekLowPct'] = round(100 * (self['close'] / self['fiftyTwoWeekLow'] - 1), 2)
        self['targetPricePct'] = round(100 * (self['close'] / self['targetPrice'] - 1), 2)
        self['estimatedPe'] = round(self['close'] / self['estimatedEps'], 2)
        self['forwardPe'] = round(self['close'] / self['forwardEps'], 2)
        self['trailingPe'] = round(self['close'] / self['trailingEps'], 2)
        self['trailingPs'] = round((self['marketCap'] / 1e+8) / self['trailingRevenue'], 2)
        self['yoyRevenue'] = self['yoyRevenue'].fillna('미제공')

        trailingPe = pd.to_numeric(self.trailingPe, errors='coerce')
        trailingEps = pd.to_numeric(self.trailingEps, errors='coerce')
        yoyEps = pd.to_numeric(self.yoyEps, errors='coerce')
        forwardPe = pd.to_numeric(self.forwardPe, errors='coerce')
        forwardEps = pd.to_numeric(self.forwardEps, errors='coerce')
        self['trailingPeg'] = round(trailingPe / yoyEps, 2)
        self['forwardPeg'] = round(forwardPe / 100 * (forwardEps / trailingEps - 1), 2)
        self.sort_values(by='marketCap', ascending=False, inplace=True)

        super().__init__(self[BASELINE.keys()])
        return

    def _typecast(self):
        for col in self.columns:
            meta = BASELINE[col]
            if meta.data_type == str:
                continue

            self[col] = self[col].apply(lambda x: np.nan if str(x) == 'nan' else x)
            if col == 'ipo':
                self[col] = self[col].astype(str).str.replace('-', '')
            try:
                if meta.data_type == int:
                    self[col] = pd.to_numeric(self[col], errors='coerce')
                    self[col] = self[col].astype('Int64')
                else:
                    self[col] = pd.to_numeric(self[col])
            except (ValueError, TypeError, Exception) as e:
                # 숫자로 바꿀 수 없는 값(예: '흑자전환', '적자지속')이 섞이면 컬럼 전체를 문자열로
                # 두어 왔는데, 그러면 이후 나눗셈(estimatedPe/trailingPs 등)에서
                # TypeError: unsupported operand type(s) for /: 'float' and 'str' 로 빌드가 중단된다.
                # 숫자가 아닌 값만 NaN 으로 두고 컬럼은 숫자형으로 유지한다.
                converted = pd.Series(
                    [_as_float(value) for value in self[col]],
                    index=self.index,
                    dtype='float64',
                )
                if meta.data_type == int:
                    try:
                        converted = converted.astype('Int64')
                    except (TypeError, ValueError, OverflowError):
                        self.logger(f'>>> Unable to cast <{col} -> Int64>, kept as float')
                self[col] = converted
                self.logger(
                    f'>>> Unable to cast <{col} -> numeric>, {e} '
                    f'({int(converted.isna().sum())} values kept empty)'
                )

            if meta.data_type == self[col].dtype == float:
                self[col] = round(self[col], BASELINE[col].round)
        return

    def get_tickets(self, *tickets) -> List[str]:
        if tickets:
            return list(tickets)

        if HOST == 'hkefico':
            return []

        tickets = []
        if self.td.is_open():
            tickets.append("market")
        else:
            if not ((self.market.date == self.td.latest) and
                self.log.market.date.endswith("15:30") and
                self.log.prices.time.endswith("15:30")):
                tickets.append('market')

        if not self.sector.date == self.sector.server_date == self.log.sector.date:
            tickets.append('sector')

        if not self.number.date == self.number.server_date == self.log.number.date:
            tickets.append('number')

        if HOST == 'github_action':
            if 8 <= self.td.clock().hour < 20:
                if 'sector' in tickets:
                    tickets.remove('sector')
                if 'number' in tickets:
                    tickets.remove('number')
        return tickets

    def build(self, *tickets):
        tickets = self.get_tickets(*tickets)
        status = "OPEN" if self.td.is_open() else "CLOSED"
        self.logger(f'[BUILD BASELINE]')
        self.logger(f'| TRADING DATE: {self.td.latest} ({status})')
        self.logger(f'| TICKETS: {"NO TICKETS" if not tickets else ", ".join(tickets).upper()}')

        if 'market' in tickets:
            try:
                self.market.fetch()
                self.market.to_parquet(PATH.PARQUET.MARKET, engine='pyarrow')
                self.log.prices.time = self.log.market.date = self.market.lap
            except (ConnectionError, IndexError, KeyError, Exception) as e:
                self.logger(f'>>> FAILED TO BUILD AFTER MARKET: {e}')

        if 'sector' in tickets:
            try:
                self.sector.fetch()
                self.sector.to_parquet(PATH.PARQUET.SECTOR, engine='pyarrow')
                self.log.sector.date = str(self.sector.date)
            except (ConnectionError, IndexError, KeyError, Exception) as e:
                self.logger(f'>>> FAILED TO BUILD SECTOR: {e}')

        if 'number' in tickets:
            base = self.market[self.market['marketCap'] >= self.market['marketCap'].median()] \
                  .sort_values(by='marketCap', ascending=False)
            try:
                self.number.fetch(*base.index)
                self.number.to_parquet(PATH.PARQUET.NUMBER, engine='pyarrow')
                self.log.number.date = str(self.number.date)
            except (ConnectionError, IndexError, KeyError, Exception) as e:
                self.logger(f'>>> FAILED TO BUILD NUMBERS: {e}')

        if tickets or (HOST == 'github_action' and RUNTIME == 'workflow_dispatch'):
            self._capture_baseline(self.sector, self.market, self.number)
            self.to_parquet(PATH.PARQUET.BASELINE, engine='pyarrow')
            self.to_parquet(PATH.LOG / f'baseline-{self.td.latest}.parquet', engine='pyarrow')
            self.to_csv(PATH.CSV.BASELINE, encoding='utf-8', index=True)

            self.log.baseline.date = self.log.market.date
            if len(os.listdir(PATH.LOG)) > 20:
                logs = os.listdir(PATH.LOG)
                logs.sort()
                dump = logs[:-20]
                self.logger(f'| SHIFT AND CLEAN BASELINE LOG')
                self.logger(f'>>> DROP: {dump}')
                for f in dump:
                    (PATH.LOG / f).unlink(missing_ok=True)
            self.log.baseline.log = sorted(os.listdir(PATH.LOG))
            with open(PATH.JSON.BUILD, 'w', encoding='utf-8') as f:
                json.dump(self.log, f, ensure_ascii=False, indent=4)

        for key, value in self.log.items():
            if key == 'baseline':
                self.logger(f'>>> {key.upper()} ON {value.date}')
                self.logger(f'>>> - LOGS({len(value.log)}): {value.log[0]} ~ {value.log[-1]}' \
                            .replace(".parquet", "") \
                            .replace("baseline-", ""))
                continue

            self.logger(f'>>> {key.upper()} ON {value.time if key == "prices" else value.date}')
        return



if __name__ == "__main__":
    baseline = Baseline()
    # print(baseline.market.date)
    # print(baseline)
    # print(baseline.columns)
    baseline.build('number')
    # baseline.market.to_excel(PATH.DOWNLOADS / 'market.xlsx')
    # baseline.number.to_excel(PATH.DOWNLOADS / 'number.xlsx')
    # baseline.sector.to_excel(PATH.DOWNLOADS / 'sector.xlsx')
    print(baseline)
    print(baseline.log)
