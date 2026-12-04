from pylabwons_stub.env import PATH
from pylabwons_stub.schema.dataframe import DataFrameHeir
from pylabwons_stub.schema import market as SCHEMA
from pylabwons import TradingDate
from datetime import datetime
from pandas import DataFrame, Series, MultiIndex
from typing import Callable, Iterable, List, Optional, Tuple
from pykrx import stock
import pandas as pd
import requests, io, json, time


class Market(DataFrameHeir):
    _metadata = ['lap', 'logger', 'td']

    def __init__(self, src: str = SCHEMA.MARKET, **kwargs):
        super().__init__(src, **kwargs)
        
        self.logger = kwargs.get('logger', print)
        self.td = kwargs.get('td', TradingDate())
        self.lap = self.td.clock("%Y%m%d %H:%M")
        return

    def __call__(self, _name:str, _func, **_kwargs) -> DataFrame:
        try:
            self.logger(f'>>> {_name}', end=' ... ')
            df = _func(**_kwargs)
            self.logger('OK')
            return df
        except (KeyError, IndexError, Exception) as _e:
            self.logger(f'NG: {_e}')
            raise ConnectionError(f'FETCH FAILED')

    def fetch(self):
        tic = time.perf_counter()
        self.lap = self.td.clock('%Y%m%d %H:%M') if self.td.is_open() else f'{self.td.closed} 15:30'
        self.logger(f'| FETCH MARKET DATA ON {self.lap}')

        caps = self("MARKET CAP", self.fetch_market_cap, date=self.td.latest)
        objs = [self.fetch_general(tickers=caps.index), caps,
                self("FOREIGN RATE", self.fetch_foreign_rate, date=self.td.latest),
                self("MARKET TYPE", self.fetch_market_cap_type)]

        close = self.fetch_close(caps=caps)
        objs.append(self("MARKET RETURN", self.fetch_returns, close=close))

        try:
            objs = [df[~df.index.duplicated()] for df in objs]
            data = pd.concat(objs, axis=1)
            data = data[data['market'].isin(['kosdaq', 'kospi'])]
            data['tradingDate'] = str(self.td.latest)
            super().__init__(data)
        except (KeyError, Exception) as e:
            raise ConnectionError(e)

        self.logger(f'>>> {len(self)} STOCKS / RUNTIME: {time.perf_counter() - tic:.2f}s')
        return

    def fetch_close(self, caps:DataFrame) -> DataFrame:
        self.logger(f'>>> [MARKET PRICE]', end=' ... ')
        basis = caps.copy()
        close = pd.read_parquet(PATH.PARQUET.PRICES, engine='pyarrow')

        td = TradingDate()
        td.closed = self.td.latest
        r_columns = [td.closed] + [td - n for n in SCHEMA.YIELD_DAYS.values()]
        c_columns = sorted(close.columns.levels[0].tolist(), reverse=True)
        if r_columns == c_columns:
            basis.columns = MultiIndex.from_tuples([(td.closed, c) for c in basis])
            close.update(basis)
            self.logger('OK')
            for d, n in zip(c_columns[1:], SCHEMA.YIELD_DAYS.values()):
                self.logger(f'>>> | D-{n}: {d}')
            return close

        # 기본 데이터 설정
        basis['calc'] = 'close'

        objs = {td.closed: basis}
        for dt in r_columns[1:]:
            objs[dt] = self.fetch_market_cap(date=dt)
        data = pd.concat(objs, axis=1)
        data = data[data.index.isin(basis.index) & (data[(td.closed, 'volume')] > 0)]

        n_far = list(SCHEMA.YIELD_DAYS.values())[-1]
        shares = data[(td.closed, 'shares')] / data[(td - n_far, 'shares')] - 1
        shares_diff = shares[shares.abs() >= 0.01].index
        sized_diff = basis[basis.index.isin(shares_diff) & (basis.marketCap < basis.marketCap.median())].index
        update_diff = basis[basis.index.isin(shares_diff) & (basis.marketCap >= basis.marketCap.median())].index
        data.loc[sized_diff, (td.closed, 'calc')] = 'marketCap'

        times = [datetime.strptime(td - n, '%Y%m%d') for n in SCHEMA.YIELD_DAYS.values()]
        close_objs = {}
        for ticker in update_diff:
            close_objs[ticker] = stock.get_market_ohlcv_by_date(fromdate=td - n_far, todate=td.closed, ticker=ticker)['종가']
        close: DataFrame = pd.concat(close_objs, axis=1).reindex(times, method='ffill').T
        close.columns = MultiIndex.from_tuples([(td - n, 'close') for n in SCHEMA.YIELD_DAYS.values()])
        data.update(close)
        data.to_parquet(PATH.PARQUET.PRICES, engine='pyarrow')
        self.logger('OK')
        for d, n in zip(data.columns.levels[0].tolist()[1:], SCHEMA.YIELD_DAYS.values()):
            self.logger(f'>>> | D-{n}: {d}')
        return data

    @staticmethod
    def fetch_market_cap(date) -> DataFrame:
        data = stock.get_market_cap_by_ticker(date=date, market='ALL').astype('Int64')
        return data.rename(columns=SCHEMA.MARKET_CAP)[SCHEMA.MARKET_CAP.values()]

    # KRX 지수 코드: 코스피200 = 1028, 코스닥150 = 2203
    INDEX_MARKET_CAP_TYPE = {'1028': 'kospi200', '2203': 'kosdaq150'}

    @staticmethod
    def fetch_market_cap_type_deprecated() -> Series:
        """기존 구현 (보존용).

        지수 코드가 뒤바뀌어 있어 코스피 201종목에 'kosdaq150', 코스닥 150종목에
        'kospi200' 라벨이 들어갔다. 호출하지 않는다.
        """
        ks200 = Series(index=stock.get_index_portfolio_deposit_file('2203')).fillna('kospi200')
        kq150 = Series(index=stock.get_index_portfolio_deposit_file('1028')).fillna('kosdaq150')
        data = pd.concat([ks200, kq150], axis=0)
        data.name = 'groupByMarketCap'
        return data

    @staticmethod
    def fetch_market_cap_type() -> Series:
        """추종지수 라벨(groupByMarketCap)을 지수 코드에 맞게 부여한다.

        코스피200(1028) 구성종목에는 'kospi200', 코스닥150(2203) 구성종목에는
        'kosdaq150' 이 들어간다. 지수 코드와 라벨을 한 쌍으로 관리해 코드가
        다시 뒤바뀌지 않게 한다.
        """
        objs = []
        for code, label in Market.INDEX_MARKET_CAP_TYPE.items():
            tickers = stock.get_index_portfolio_deposit_file(code)
            if tickers is None or len(tickers) == 0:
                raise ConnectionError(f'EMPTY INDEX PORTFOLIO: {code}({label})')
            objs.append(Series(data=label, index=list(tickers), dtype=object))

        data = pd.concat(objs, axis=0)
        data = data[~data.index.duplicated(keep='first')]
        data.name = 'groupByMarketCap'
        return data

    @staticmethod
    def fetch_foreign_rate(date: str) -> DataFrame:
        data = stock.get_exhaustion_rates_of_foreign_investment(date=date, market='ALL').astype('float64')
        return data.rename(columns=SCHEMA.FOREIGN_RATE)[SCHEMA.FOREIGN_RATE.values()]

    def fetch_general(self, tickers:Optional[Iterable[str]] = None) -> DataFrame:
        self.logger('>>> GENERAL INFO', end=' ... ')
        try:
            data = self._request_general()
            self.logger('OK')
            return data
        except (ConnectionError, requests.exceptions.RequestException,
                ValueError, IndexError, KeyError, ImportError, Exception) as reason:
            self.logger(f'NG: {reason}')

        # corpList 수집/파싱 실패 → GENERAL 스키마 컬럼만 기존 BASELINE 에서 가져온다.
        # MARKET CAP, PRICES, SECTOR 등 나머지 소스는 오늘 데이터로 계속 갱신된다.
        data, label = self._load_general_fallback(tickers=tickers)
        tickers = list(tickers) if tickers is not None else None
        if tickers is None:
            self.logger(f'>>> GENERAL INFO FALLBACK TO EXISTING BASELINE [{label}] / {len(data)} TICKERS')
            return data

        self.logger(f'>>> GENERAL INFO FALLBACK TO EXISTING BASELINE [{label}] / COVERAGE {data.index.isin(tickers).sum()}/{len(tickers)} TICKERS')
        missed = [ticker for ticker in tickers if ticker not in data.index]
        if missed:
            self.logger(f'>>> | NOT IN BASELINE({len(missed)}): {", ".join(missed[:20])}{" ..." if len(missed) > 20 else ""}')
        return data[data.index.isin(tickers)]

    @staticmethod
    def _request_general() -> DataFrame:
        reason = None
        for attempt in range(1, SCHEMA.KRX_GENERAL_RETRY + 1):
            try:
                resp = requests.get(SCHEMA.KRX_GENERAL, headers=SCHEMA.KRX_HEADERS,
                                    timeout=SCHEMA.KRX_GENERAL_TIMEOUT)
                if not resp.ok:
                    reason = ConnectionError(f'HTTP {resp.status_code} {str(resp.reason).strip()}')
                    if resp.status_code < 500:
                        # 403(비정상 트래픽 차단)은 재시도해도 같은 응답을 받는다.
                        break
                    raise reason
                return Market._parse_general(resp.text)
            except (ConnectionError, requests.exceptions.RequestException,
                    ValueError, IndexError, KeyError, ImportError, Exception) as _e:
                reason = _e

            if attempt < SCHEMA.KRX_GENERAL_RETRY:
                time.sleep(SCHEMA.KRX_GENERAL_DELAY)
        raise ConnectionError(reason)

    @staticmethod
    def _parse_general(html: str) -> DataFrame:
        data = pd.read_html(io=io.StringIO(html), encoding='euc-kr')[0].set_index(keys='종목코드')
        data.index = data.index.astype(str).str.zfill(6)
        data.index.name = 'ticker'
        data.rename(columns=SCHEMA.GENERAL, inplace=True)
        data['market'] = data['market'].replace('코스닥', 'kosdaq').replace('유가', 'kospi')
        data = data[SCHEMA.GENERAL.values()]
        if data.empty:
            raise ValueError('EMPTY GENERAL INFO')
        return data

    @staticmethod
    def _general_fallback_sources() -> List[Tuple[str, Callable[[], DataFrame]]]:
        # 우선 순위대로 나열한다. 값이 있는 행이 먼저 채택되고, 비어 있는 종목/셀은 뒤 소스에서 보충된다.
        sources: List[Tuple[str, Callable[[], DataFrame]]] = [
            (f'baseline.parquet @ {Market._general_fallback_date()}',
             lambda: pd.read_parquet(PATH.PARQUET.BASELINE, engine='pyarrow')),
            ('market.parquet',
             lambda: pd.read_parquet(PATH.PARQUET.MARKET, engine='pyarrow')),
        ]

        if PATH.LOG.exists():
            logs = sorted(PATH.LOG.glob('baseline-*.parquet'))
            if logs:
                latest = logs[-1]
                sources.append((f'log/{latest.stem}',
                                lambda path=latest: pd.read_parquet(path, engine='pyarrow')))

        sources.append(('baseline.csv',
                        lambda: pd.read_csv(PATH.CSV.BASELINE, index_col=0, encoding='utf-8')))
        return sources

    @staticmethod
    def _normalize_ipo(value) -> Optional[str]:
        # BASELINE 은 ipo 를 19750611(Int64) 로, corpList 는 1975-06-11(문자) 로 준다.
        # 어떤 소스에서 보충하더라도 상장일 서식이 같도록 YYYY-MM-DD 로 맞춘다.
        try:
            if pd.isna(value):
                return None
            text = str(value).split('.')[0].replace('-', '').strip()
            if len(text) == 8 and text.isdigit():
                return f'{text[:4]}-{text[4:6]}-{text[6:]}'
        except (ValueError, TypeError, AttributeError, Exception):
            pass
        return None

    @staticmethod
    def _general_fallback_date() -> str:
        try:
            with open(PATH.JSON.BUILD, 'r', encoding='utf-8') as f:
                return str(json.load(f)['baseline']['date'])
        except (FileNotFoundError, KeyError, IndexError, ValueError, TypeError, Exception):
            return 'UNKNOWN'

    def _load_general_fallback(self, tickers:Optional[Iterable[str]] = None) -> Tuple[DataFrame, str]:
        columns = list(SCHEMA.GENERAL.values())
        target = set(tickers) if tickers is not None else None
        covered, frames, labels = set(), [], []

        for label, loader in self._general_fallback_sources():
            try:
                data = loader()
                if data is None or data.empty:
                    raise ValueError('EMPTY SOURCE')

                data = data.reindex(columns=columns)
                blank = data.isna().all()
                if blank.any():
                    raise KeyError(f'EMPTY COLUMN: {", ".join(blank[blank].index)}')

                data.index = data.index.astype(str).str.zfill(6)
                data.index.name = 'ticker'
                data['market'] = data['market'].replace({'코스닥': 'kosdaq', '유가': 'kospi'})
                data['ipo'] = data['ipo'].map(Market._normalize_ipo)
                self.logger(f'>>> | LOADED {label} ({len(data)} TICKERS)')
                frames.append(data[columns])
                labels.append(label)
                covered.update(data.index)
                if target is not None and target.issubset(covered):
                    break
            except (ConnectionError, FileNotFoundError, ValueError, IndexError, KeyError, ImportError, Exception) as reason:
                self.logger(f'>>> | UNABLE TO LOAD GENERAL FALLBACK [{label}]: {reason}')

        if not frames:
            raise ConnectionError('NO BASELINE AVAILABLE FOR GENERAL INFO FALLBACK')

        # 앞선 소스의 값을 우선하고, 비어 있는 종목/셀만 뒤 소스로 보충한다. (BASELINE 은 WICS 섹터 유니버스만 담고 있다.)
        data = pd.concat(frames, axis=0)
        data = data.groupby(level=0, sort=False).first().reindex(columns=columns)
        data = data[data.index.map(lambda x: isinstance(x, str) and len(x) == 6)]
        data.index.name = 'ticker'
        return data, ' + '.join(labels)

    @staticmethod
    def fetch_returns(close: DataFrame) -> DataFrame:
        dates = close.columns.levels[0].unique().sort_values(ascending=False)
        base = close[dates[0]].copy()

        by_price = pd.concat({date: close[(date, 'close')] for date in dates}, axis=1) \
                   .rename(columns=dict(zip(dates, ['D0'] + list(SCHEMA.YIELD_DAYS.keys()))))
        by_price = by_price[by_price.index.isin(base[base['calc'] == 'close'].index)]
        by_price = pd.concat({col: (by_price['D0'] / by_price[col] - 1) for col in by_price}, axis=1)

        by_cap = pd.concat({date: close[(date, 'marketCap')] for date in dates}, axis=1) \
                 .rename(columns=dict(zip(dates, ['D0'] + list(SCHEMA.YIELD_DAYS.keys()))))
        by_cap = by_cap[by_cap.index.isin(base[base['calc'] == 'marketCap'].index)]
        by_cap = pd.concat({col: (by_cap['D0'] / by_cap[col] - 1) for col in by_cap}, axis=1)
        return round(100 * pd.concat([by_price, by_cap], axis=0).drop(columns=['D0']), 2)

    @property
    def date(self) -> str:
        return self['tradingDate'].unique()[0]



if __name__ == '__main__':
    market = Market()
    # market.fetch()
    # print(market)
    # print(market.tradingDate)
    # print(market.logger)

    close = pd.read_parquet(PATH.PARQUET.PRICES, engine='pyarrow')
    print(market.fetch_returns(close))