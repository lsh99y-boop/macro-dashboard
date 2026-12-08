# -*- coding: utf-8 -*-
"""데이터 수집: M2(ECOS), 선행지수 순환변동치(ECOS), 코스피 시가총액(marcap).

모든 함수는 월간 pandas.Series(index=월말 Timestamp)를 돌려준다.
marcap 연도별 parquet(약 20MB/년)은 월말 집계만 추려 data/cache 에 저장하므로
재실행 시 과거 연도는 다시 받지 않고 당해 연도만 갱신한다.
"""
from __future__ import annotations
import io
import datetime as dt
import requests
import pandas as pd

import config as C

_SESSION = requests.Session()
_SESSION.headers.update({"User-Agent": "Mozilla/5.0 (macro-indicator-tool)"})


# ─────────────────────────────────────────────────────────────────
# ECOS 공통
# ─────────────────────────────────────────────────────────────────
def _ecos_monthly(stat: str, item: str, start: str = "200501", end: str | None = None) -> pd.Series:
    """ECOS StatisticSearch 월간 조회 → Series(index=월말, value=float)."""
    if end is None:
        end = dt.date.today().strftime("%Y%m")
    url = (
        f"https://ecos.bok.or.kr/api/StatisticSearch/{C.ECOS_KEY}"
        f"/json/kr/1/1000/{stat}/M/{start}/{end}/{item}"
    )
    r = _SESSION.get(url, timeout=30).json()
    block = r.get("StatisticSearch")
    if not block:
        raise RuntimeError(f"ECOS 조회 실패 {stat}/{item}: {r.get('RESULT')}")
    df = pd.DataFrame(block["row"])
    df = df[df["DATA_VALUE"].notna()]
    idx = pd.to_datetime(df["TIME"], format="%Y%m") + pd.offsets.MonthEnd(0)
    s = pd.Series(df["DATA_VALUE"].astype(float).values, index=idx).sort_index()
    s.name = f"{stat}/{item}"
    return s


def fetch_m2() -> pd.Series:
    """M2(광의통화, 평잔, 원계열) 월간. 단위: 원."""
    s = _ecos_monthly(C.M2_STAT, C.M2_ITEM)
    return (s * C.M2_UNIT_WON).rename("M2_won")   # 십억원 → 원


def fetch_leading_cycle() -> pd.Series:
    """선행지수 순환변동치 월간. 기준 100."""
    return _ecos_monthly(C.CCI_STAT, C.CCI_ITEM).rename("선행지수순환변동치")


def fetch_coincident_cycle() -> pd.Series:
    """동행지수 순환변동치 월간. 기준 100."""
    return _ecos_monthly(C.COIN_STAT, C.COIN_ITEM).rename("동행지수순환변동치")


def _kospi_daily_ecos() -> pd.Series:
    """ECOS 일별 KOSPI지수(802Y001/0001000) 최근 120일. 보통 T-1까지 공개."""
    start = (dt.date.today() - dt.timedelta(days=120)).strftime("%Y%m%d")
    end = dt.date.today().strftime("%Y%m%d")
    url = (
        f"https://ecos.bok.or.kr/api/StatisticSearch/{C.ECOS_KEY}"
        f"/json/kr/1/400/{C.KOSPI_DAILY_STAT}/D/{start}/{end}/{C.KOSPI_DAILY_ITEM}"
    )
    block = _SESSION.get(url, timeout=30).json().get("StatisticSearch")
    if not block:
        return pd.Series(dtype=float)
    return pd.Series(
        {pd.to_datetime(r["TIME"]): float(r["DATA_VALUE"])
         for r in block["row"] if r.get("DATA_VALUE") not in (None, "")}
    ).sort_index()


def _kospi_daily_naver(days: int = 20) -> pd.Series:
    """네이버 공개 지수 API에서 코스피 일별 종가. 당일(T) 종가를 장 마감 직후 제공.

    ECOS보다 하루 빠르다. 겹치는 날짜 값은 ECOS와 동일하므로 최신 1~2점만 보강용.

    주의: 장중(09:00~15:30 KST)에 호출하면 '오늘' 행의 closePrice가 종가가 아니라
    '현재가'다. 장 마감(15:40 KST) 전이면 오늘 행을 버려 확정 종가만 쓴다.
    """
    url = f"https://m.stock.naver.com/api/index/KOSPI/price?pageSize={days}&page=1"
    rows = _SESSION.get(
        url, headers={"Referer": "https://m.stock.naver.com/"}, timeout=20
    ).json()
    now_kst = dt.datetime.now(dt.timezone(dt.timedelta(hours=9)))
    today_kst = now_kst.date()
    closed_today = now_kst.time() >= dt.time(15, 40)   # 종가 확정 여부
    out = {}
    for it in rows:
        t, v = it.get("localTradedAt"), it.get("closePrice")
        if not t or v in (None, ""):
            continue
        ts = pd.to_datetime(t)
        # 아직 장 안 끝난 '오늘' 값은 현재가라 제외 — 확정 종가만 채택
        if ts.date() == today_kst and not closed_today:
            continue
        out[ts] = float(str(v).replace(",", ""))
    return pd.Series(out).sort_index()


def fetch_kospi_index() -> pd.Series:
    """코스피 종합주가지수(월말 종가) 월간. ECOS 901Y014/1070000.

    월별 표는 1~2개월 시차가 있어, 일별 지수로 최신 월을 보강한다. 일별은
    ECOS(802Y001, 보통 T-1) + 네이버(당일 종가)를 합쳐 쓰며, 겹치는 날짜는
    값이 동일하므로 네이버의 최신 날짜(당일)가 더해지는 효과만 있다.
    """
    s = _ecos_monthly(C.KOSPI_STAT, C.KOSPI_ITEM)
    daily_parts = []
    for fn in (_kospi_daily_ecos, _kospi_daily_naver):
        try:
            x = fn()
            if len(x):
                daily_parts.append(x)
        except Exception as e:  # noqa: BLE001
            print(f"  [코스피] 일별 소스 실패({fn.__name__}): {e}")
    if daily_parts:
        d = pd.concat(daily_parts)            # 네이버가 뒤 → 겹치면 네이버값 채택
        d = d[~d.index.duplicated(keep="last")].sort_index()
        me = d.resample("ME").last()
        # 진행 중인 달은 월말(예: 12/31)이 아니라 실제 최신 거래일 날짜로 표기
        if me.index[-1] != d.index[-1]:
            me.index = list(me.index[:-1]) + [d.index[-1]]
        # 이미 월말 라벨로 들어간 같은 달 값은 제거 후 보강
        s = s[~s.index.to_period("M").isin(me.index.to_period("M"))]
        s = pd.concat([s, me]).sort_index()
    return s.rename("코스피종합지수")


# ─────────────────────────────────────────────────────────────────
# marcap: 코스피 월말 시가총액
# ─────────────────────────────────────────────────────────────────
def _marcap_year_monthly(year: int) -> pd.Series:
    """한 해 parquet를 받아 KOSPI 월말 시가총액(원) Series로 집계."""
    url = C.MARCAP_YEAR_URL.format(year=year)
    r = _SESSION.get(url, timeout=120)
    r.raise_for_status()
    df = pd.read_parquet(io.BytesIO(r.content), columns=["Date", "Market", "Marcap"])
    k = df[df["Market"] == "KOSPI"]
    daily = k.groupby("Date")["Marcap"].sum()
    daily.index = pd.to_datetime(daily.index)
    monthly = daily.resample("ME").last()          # 각 월 마지막 거래일
    monthly.name = "KOSPI_marcap_won"
    return monthly


def _marcap_from_cache() -> pd.Series:
    """커밋된 연도별 marcap 캐시 csv를 이어붙인다(ECOS 실패 시 폴백)."""
    parts = []
    for year in range(C.START_YEAR, dt.date.today().year + 1):
        cache = C.CACHE_DIR / f"marcap_kospi_{year}.csv"
        if cache.exists():
            parts.append(pd.read_csv(cache, index_col=0, parse_dates=True).iloc[:, 0])
    if not parts:
        raise RuntimeError("marcap 캐시 없음")
    out = pd.concat(parts).sort_index()
    return out[~out.index.duplicated(keep="last")].rename("KOSPI_marcap_won")


def fetch_kospi_marketcap(force_refresh_current: bool = True) -> pd.Series:
    """코스피 월말 시가총액(원) 월간. ECOS 901Y014/1040000(KOSPI_시가총액, 천원).

    과거엔 FinanceData/marcap 연도별 parquet로 받았으나 2026년 파일이 404라
    ECOS로 교체했다(겹치는 달 값 동일, 자동 월갱신, 404 없음). ECOS 조회가
    실패할 때만 커밋된 marcap 캐시 csv로 폴백한다.
    force_refresh_current 인자는 기존 호출부 호환용(미사용).
    """
    try:
        s = _ecos_monthly(C.KOSPI_STAT, C.KOSPI_CAP_ITEM)
        return (s * C.KOSPI_CAP_UNIT_WON).rename("KOSPI_marcap_won")
    except Exception as e:  # noqa: BLE001
        print(f"  [시총] ECOS 조회 실패 — marcap 캐시 폴백: {e}")
        return _marcap_from_cache()


if __name__ == "__main__":
    m2 = fetch_m2()
    cci = fetch_leading_cycle()
    cap = fetch_kospi_marketcap()
    print("M2  :", m2.index.min().date(), "~", m2.index.max().date(), "| 최신", round(m2.iloc[-1] / 1e12, 1), "조원")
    print("순환:", cci.index.min().date(), "~", cci.index.max().date(), "| 최신", cci.iloc[-1])
    print("시총:", cap.index.min().date(), "~", cap.index.max().date(), "| 최신", round(cap.iloc[-1] / 1e12, 1), "조원")
