from pylabwons_stub.env import PATH
from pylabwons_stub.core.build.baseline import Baseline
from pylabwons_stub.schema.const.baseline import BASELINE
from pylabwons_stub.schema.const.marketmap import COLORS, MARKETMAP
from pylabwons_stub.utils import tools
from datetime import datetime
from pandas import DataFrame
from jinja2 import Environment, FileSystemLoader
from json import dumps
from typing import Callable, Dict, Hashable, List
import numpy as np
import pandas as pd
import plotly.graph_objs as go
import pylabwons as lw


class MarketMap(Baseline):

    # PER 지표와 그 값이 비는 이유(적자 여부)를 판단하는 EPS 컬럼
    PE_EPS = {'trailingPe': 'trailingEps', 'forwardPe': 'forwardEps'}

    def __init__(self, logger:Callable=print):
        super().__init__(logger)
        self.logger(f'| DEPLOY MARKET MAP ON {self.log.baseline.date}')

        self._extract()
        self._stack(by='industryName')
        self._stack(by='industryName', exclude_ticker=['005930'])
        self._stack(by='sectorName')
        self._stack(by='sectorName', exclude_ticker=['005930'])
        self._paint()
        self._paint_pe_missing()
        return

    def _extract(self):
        status = self._pe_status()          # 컬럼이 지워지기 전에 계산해 둔다
        self._extract_deprecated()
        self._clean_missing()
        self._attach_pe_status(status)
        return

    def _pe_status(self) -> DataFrame:
        """PER 이 비어 있는 이유를 '적자' 와 '미제공' 으로 구분한 상태 프레임.

        `_extract_deprecated` 가 적자 종목의 PER(음수)을 NaN 으로 바꾸기 때문에
        화면에 나가는 JSON 만으로는 적자(EPS < 0)와 미제공(재무·컨센서스 없음)이
        모두 `null` 로 보인다. 두 경우를 구분할 수 있도록 `${key}Status` 컬럼에
        '적자' / '미제공' 을 남긴다(값이 정상인 종목은 null).
        """
        status = {}
        for pe, eps in self.PE_EPS.items():
            if not eps in self.columns:
                continue
            value = pd.to_numeric(self[eps], errors='coerce')
            label = pd.Series(np.where(value < 0, '적자', None), index=self.index, dtype=object)
            status[f'{pe}Status'] = label.where(value.notna(), '미제공')
        return DataFrame(status, index=self.index)

    def _attach_pe_status(self, status: DataFrame):
        for col in status.columns:
            self[col] = status[col].reindex(self.index)
        return

    def _clean_missing(self):
        """결측이 문자열 'nan' 으로 남아 JSON 에 그대로 직렬화되는 것을 막는다.

        BASELINE 의 성장률 컬럼(yoyProfit·yoyEps·estimatedProfitGrowth·
        estimatedEpsGrowth 등)은 '흑자전환'·'적자지속' 같은 표시용 문자열과 숫자가
        섞여 object dtype 이 되고, 숫자 캐스팅이 실패한 컬럼은 `astype(str)` 을 거치며
        np.nan 이 'nan' 문자열로 바뀐다. 이 상태로 `to_json` 하면 화면에 값 대신
        "nan" 이 찍힌다. 의도된 문자열(흑자전환·적자전환·적자지속·미제공)은 그대로 두고,
        결측 문자열만 np.nan 으로 되돌려 JSON 에서 null 로 나가게 한다.
        """
        missing = {'nan', 'none', 'null', 'inf', '-inf', ''}

        def __clean(value):
            if isinstance(value, str) and value.strip().lower() in missing:
                return np.nan
            return value

        for col in self.columns:
            if not col in MARKETMAP:
                continue
            self[col] = self[col].apply(__clean)
        return

    def _extract_deprecated(self):
        """기존 구현 (보존용)."""
        # SELECT ONLY KOSPI200 AND KOSDAQ150, TOTAL 350 TICKERS
        self.drop(inplace=True, index=self[self['groupByMarketCap'].isna()].index)

        # CALC AND PROCESS
        self['name'] = self[['name', 'market']].apply(lambda r: f'{r[0]}*' if r[1] == 'kosdaq' else r[0], axis=1, raw=True)
        self['size'] = (self['marketCap'] / 1e+8).astype(int)
        self['ceil'] = self['industryName']
        self['meta'] = self['name'] + '(' + self.index + ')<br>' \
                     + '시가총액: ' + self['marketCap'].apply(tools.int2krw) + '원<br>' \
                     + '종가: ' + self['close'].apply(lambda x: f'{x:,d}원')
        keys = list(MARKETMAP.keys()) + \
               ['name', 'size', 'ceil', 'meta',
                'industryName', 'industryCode', 'sectorName', 'sectorCode']
        self.drop(
            inplace=True,
            columns=[c for c in self.columns if not c in keys]
        )
        for c in self.columns:
            if c.lower().endswith('pe'):
                self[c] = self[c].apply(lambda x: np.nan if x < 0 else x)
        return

    def _paint(self):

        def __conn(x, x1, y1, x2, y2):
            return ((y2 - y1) / (x2 - x1)) * (x - x1) + y1

        def __rgb2hex(r, g, b):
            return f'#{hex(int(r))[2:]}{hex(int(g))[2:]}{hex(int(b))[2:]}'

        def __paint(_val, _scale, _color, _default_index):
            if _val <= _scale[0]:
                return __rgb2hex(*_color[0])
            if _val >= _scale[-1]:
                return __rgb2hex(*_color[-1])

            n = 0
            while n < len(_scale) - 1:
                if _scale[n] < _val <= _scale[n + 1]:
                    break
                n += 1

            if n == len(_scale) - 1:
                return __rgb2hex(*_color[_default_index])

            r1, g1, b1 = _color[n]
            r2, g2, b2 = _color[n + 1]
            return __rgb2hex(
                __conn(_val, _scale[n], r1, _scale[n + 1], r2),
                __conn(_val, _scale[n], g1, _scale[n + 1], g2),
                __conn(_val, _scale[n], b1, _scale[n + 1], b2)
            )
        objs = {}
        for key, meta in MARKETMAP.items():
            objs[f'{key}_c'] = pd.to_numeric(self[key], errors='coerce') \
                               .apply(__paint, args=(meta.scale, COLORS[meta.color], meta.index))
        colors = pd.concat(objs, axis=1)
        colors.iloc[-2:] = "#C8C8C8"

        super(Baseline, self).__init__(pd.concat([self, colors], axis=1))
        return

    def _paint_pe_missing(self):
        """PER 미제공(데이터 없음) 종목은 적자와 같은 붉은색으로 칠하지 않는다."""
        neutral = '#414554'                 # GREEN2RED 스케일의 중간(중립) 색
        for pe in self.PE_EPS:
            col = f'{pe}_c'
            if not col in self.columns or not f'{pe}Status' in self.columns:
                continue
            missing = (self.get(f'{pe}Status') == '미제공') & ~self.index.str.match(r'^[WN]')
            self.loc[missing, col] = neutral
        return

    def _stack(self, by:str, exclude_ticker:List=None):

        def __repr(_name:Hashable, df:DataFrame) -> lw.DataDict:
            obj = lw.DataDict()
            obj.ticker = df.iloc[0][by.replace("Name", "Code")].rjust(6, pfix)
            obj.name = _name
            obj.size = df['size'].sum()
            obj.ceil = '대형주' if by.startswith('sector') else df.iloc[0]['sectorName']
            obj.meta = f'{_name}<br>시가총액: {tools.int2krw(obj.size * 1e+8)}원'
            if by.startswith('sector') and exclude_ticker:
                obj.ceil += f'({self.loc[exclude_ticker[0], "name"]} 제외)'

            '''
            Default Grouping Factors: 
            Weighted Mean
            '''
            w = df['size'] / obj.size
            for col in df.columns:
                if not col in MARKETMAP.keys():
                    continue

                try:
                    data = pd.to_numeric(df[col], errors='coerce')
                    if MARKETMAP[col].method == 'weighted':
                        obj[col] = round((w * data).sum(), 2)

                    if MARKETMAP[col].method == 'arithmetic':
                        obj[col] = round(data.mean(), 2)

                except (ValueError, TypeError) as e:
                    self.logger(f'Error calculating arithmetic: {col}({df[col].dtype})@{name} / {e}')

            # 그룹(업종·섹터) 행의 PER 이 비어 있으면 구성 종목 상태로 이유를 정한다.
            for key in MARKETMAP:
                status_col = f'{key}Status'
                if not status_col in df.columns:
                    continue
                if pd.notna(obj.get(key)):
                    obj[status_col] = np.nan
                    continue
                labels = set(df[status_col].dropna().tolist())
                if labels == {'적자'}:
                    obj[status_col] = '적자'
                elif labels:
                    obj[status_col] = '미제공'
                else:
                    obj[status_col] = np.nan

            return obj

        objs = []
        pfix = 'N' if exclude_ticker else 'W'
        dup = self[self['industryName'] == self['sectorName']]['sectorName'].unique()
        for name, group in self.groupby(by=by):
            if by == 'industryName' and name in dup:
                continue
            if exclude_ticker:
                group = group[~group.index.isin(exclude_ticker)]
            objs.append(__repr(name, group))

        ceil = DataFrame(data=objs).set_index(keys='ticker')
        if by == 'sectorName':
            ceil['sectorCode'] = 'NS0000' if exclude_ticker else 'WS0000'
            cover = __repr(objs[-1].ceil, ceil)
            cover.ceil = ''
            objs.append(cover)
            ceil = DataFrame(data=objs).set_index(keys='ticker')

        super(Baseline, self).__init__(pd.concat([self, ceil]))
        return

    @property
    def metadata(self) -> Dict:
        def _rgb2hex(r, g, b):
            return f'#{hex(int(r))[2:]}{hex(int(g))[2:]}{hex(int(b))[2:]}'

        meta = {}
        for key, _meta in MARKETMAP.items():
            meta[key] = {
                'label': BASELINE[key].kor_name,
                'unit': BASELINE[key].unit,
                'scale': _meta.scale,
                'color': [_rgb2hex(*rgb) for rgb in COLORS[_meta.color]],
            }
        return meta

    @property
    def stat(self):
        def _rgb2hex(r, g, b):
            return f'#{hex(int(r))[2:]}{hex(int(g))[2:]}{hex(int(b))[2:]}'
        objs = {}
        cols = ["min", "max", "minT", "maxT", "minC", "maxC", "minI", "maxI", "label", "minTicker", "maxTicker"]
        for key, meta in MARKETMAP.items():
            if meta.method == 'arithmetic':
                continue
            data = self[key]
            _min = self[self[key] == data.min()]
            _max = self[self[key] == data.max()]
            minv = f'{data.min():,.1f}%'
            maxv = f'{data.max():,.1f}%'
            objs[key] = [
                f'{"-" if len(_min) > 1 else minv}',
                f'{"-" if len(_max) > 1 else maxv}',
                "(복수 종목)" if len(_min) > 1 else _min.iloc[0]['name'],
                "(복수 종목)" if len(_max) > 1 else _max.iloc[0]['name'],
                _rgb2hex(*COLORS[meta.color][0]),
                _rgb2hex(*COLORS[meta.color][-1]),
                meta.iconMin,
                meta.iconMax,
                BASELINE[key].kor_name,
                None if len(_min) > 1 else _min.index[0],
                None if len(_max) > 1 else _max.index[0],
            ]
        return DataFrame(data=objs, index=cols)

    @property
    def with_005930(self):
        return self[~self.index.str.startswith('N')]

    @property
    def without_005930(self):
        return self[~self.index.str.startswith('W')]

    def deploy(self):
        date = datetime.strptime(self.log.baseline.date, "%Y%m%d %H:%M")
        with open(file=PATH.HTML.MARKETMAP, mode='w', encoding='utf-8') as file:
            file.write(
                Environment(loader=FileSystemLoader(PATH.HTML.TEMPLATE)) \
                .get_template('marketmap-1.0.0.html') \
                .render({
                    "title": "LAB￦ONS: \uc2dc\uc7a5\uc9c0\ub3c4",
                    "tradingDate": date.strftime("%Y/%m/%d %H:%M"),
                    "statusValue": self.stat.to_dict(),
                    "srcTicker": self.to_json(orient='index'),
                    "srcIndicatorOpt": dumps(self.metadata),
                })
            )
        return

    def test_plot(
        self,
        exclude_ticker: List = None,
        col:str = 'returnOn1Day',
    ):
        if exclude_ticker:
            base = self[~self.index.str.startswith('W')]
        else:
            base = self[~self.index.str.startswith('N')]

        fig = go.Figure()
        fig.add_trace(go.Treemap(
            branchvalues='total',
            labels=base['name'],
            parents=base['ceil'],
            values=base['size'],
            text=base[col].astype(str) + '%',
            textposition='middle center',
            textfont={
                'color':'#ffffff'
            },
            opacity=0.85,
            pathbar={
                'visible': False,
            },
            marker={
                'colors':base[f'{col}_c']
            },
            meta=base['meta'] + '<br>' + base[col].astype(str) + '%',
            hovertemplate='%{meta}<extra></extra>',
        ))
        fig.show('browser')
        return


if __name__ == "__main__":
    mmap = MarketMap()
    # print(mmap)
    # print(mmap.metadata)
    # print(mmap.columns.tolist())
    # print(mmap.loc['0126Z0'])

    # data = mmap.with_005930
    # data = mmap.without_005930
    # print(data)

    # mmap.test_plot()
    mmap.deploy()

