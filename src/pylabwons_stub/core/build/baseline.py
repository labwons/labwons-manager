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

        def numbers(col: str) -> pd.Series:
            """비율 계산용 숫자 시리즈.

            FnGuide 재무 값에는 '흑자전환'·'적자지속' 같은 문자열이 섞일 수 있고, 그러면
            컬럼 dtype 이 object 가 되어 나눗셈이
            `TypeError: unsupported operand type(s) for /: 'float' and 'str'` 로 빌드를
            중단시킨다(장 마감 후 number 를 새로 받는 실행에서 발생).
            계산에 쓰는 순간에만 숫자로 맞추고, 표에 그대로 나가는 컬럼 타입은 건드리지 않는다.
            """
            return pd.to_numeric(self[col], errors='coerce')

        self['fiftyTwoWeekHigh'] = np.fmax(numbers('close'), numbers('fiftyTwoWeekHigh').fillna(numbers('close')))
        self['fiftyTwoWeekLow'] = np.fmin(numbers('close'), numbers('fiftyTwoWeekLow').fillna(numbers('close')))
        self['fiftyTwoWeekHighPct'] = round(100 * (numbers('close') / numbers('fiftyTwoWeekHigh') - 1), 2)
        self['fiftyTwoWeekLowPct'] = round(100 * (numbers('close') / numbers('fiftyTwoWeekLow') - 1), 2)
        self['targetPricePct'] = round(100 * (numbers('close') / numbers('targetPrice') - 1), 2)
        self['estimatedPe'] = round(numbers('close') / numbers('estimatedEps'), 2)
        self['forwardPe'] = round(numbers('close') / numbers('forwardEps'), 2)
        self['trailingPe'] = round(numbers('close') / numbers('trailingEps'), 2)
        self['trailingPs'] = round((numbers('marketCap') / 1e+8) / numbers('trailingRevenue'), 2)
        # yoyRevenue 는 화면에 그대로 나가는 텍스트 컬럼이다. 숫자형으로 들어온 값에
        # '미제공' 을 채우면 숫자·문자열이 섞여 parquet 저장이 실패하므로 문자열로 통일한다.
        self['yoyRevenue'] = (
            self['yoyRevenue'].where(self['yoyRevenue'].notna(), '미제공').astype(str)
        )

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
                self[col] = self[col].astype(str)
                self.logger(f'>>> Unable to cast <{col}: {self[col].dtype} -> numeric>, {e}')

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
