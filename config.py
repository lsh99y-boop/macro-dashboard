# -*- coding: utf-8 -*-
"""프로젝트 설정 및 상수.

ECOS(한국은행) 오픈API 키는 코드에 넣지 않습니다(공개 저장소 대비).
우선순위: 환경변수 ECOS_KEY  →  로컬 파일 .ecos_key(.gitignore됨).
- GitHub Actions: 저장소 Secret ECOS_KEY 로 주입.
- 로컬 실행: 프로젝트 폴더에 .ecos_key 파일로 키 한 줄 저장.
"""
import os
from pathlib import Path


def _load_ecos_key() -> str:
    key = os.environ.get("ECOS_KEY", "").strip()
    if key:
        return key
    f = Path(__file__).resolve().parent / ".ecos_key"
    if f.exists():
        return f.read_text(encoding="utf-8").strip()
    return ""


# 한국은행 ECOS 오픈API 인증키 (환경변수 또는 .ecos_key)
ECOS_KEY = _load_ecos_key()


# ─── 산자부 수출입동향(품목별 수출) ───────────────────────────────
# 산업통상부(motir.go.kr) 월간 '수출입 동향' 보도자료 PDF의
# 「N월 20대 주요품목별 수출액(억 달러) 및 증감률(%)」 표를 파싱해 사용한다.
#   → export_motir.py. 증감률은 전년동월대비(YoY) 공식 수치.
# 품목 키는 보도자료 표 라벨과 '정확히' 일치해야 한다(반도체/자동차/석유화학/철강/이차전지/선박).
EXPORT_ITEMS = {
    "반도체":   {"color": "#1971c2"},
    "자동차":   {"color": "#e8590c"},
    "석유화학": {"color": "#2f9e44"},
    "철강":     {"color": "#868e96"},
    "이차전지": {"color": "#9c36b5"},
    "선박":     {"color": "#0c8599"},
}

# 차트에 표시할 최근 개월 수
EXPORT_MONTHS = 18

# ─── ECOS 통계 코드 ────────────────────────────────────────────────
# M2(광의통화, 평잔, 원계열), 단위 십억원, 월간
M2_STAT, M2_ITEM, M2_UNIT_WON = "161Y006", "BBHA00", 1e9   # 십억원 → 원 환산계수
# 경기종합지수 중 선행지수 순환변동치, 2020=100, 월간
CCI_STAT, CCI_ITEM = "901Y067", "I16E"
# (참고) 동행지수 순환변동치
COIN_STAT, COIN_ITEM = "901Y067", "I16D"
# 코스피 종합주가지수 월말 종가 (901Y014 '주식시장(월,년)', 항목 1070000=KOSPI_종가)
# 월별 표는 1~2개월 시차가 있어, 일별 지수(802Y001/0001000=KOSPI지수)를 월말로
# 리샘플해 최신 월을 보강한다(두 값은 동일 단위·동일 기준으로 겹치는 달은 일치).
KOSPI_STAT, KOSPI_ITEM = "901Y014", "1070000"
KOSPI_DAILY_STAT, KOSPI_DAILY_ITEM = "802Y001", "0001000"
# 코스피 시가총액: 901Y014 항목 1040000=KOSPI_시가총액(월말, 단위 천원).
# marcap parquet(연도별)과 값이 동일하나 ECOS라 404·누락 위험이 없고 자동 갱신.
KOSPI_CAP_ITEM, KOSPI_CAP_UNIT_WON = "1040000", 1e3   # 천원 → 원

# 순환변동치 '정점권/저점권' 중립밴드: 3개월 변화 절대값이 이 값 미만이면
# 고점/바닥 '횡보'로 보고 성급한 '둔화/회복' 라벨을 보류한다(2020=100 지수 포인트).
CYCLE_FLAT_BAND = 1.0

# ─── marcap (코스피 시가총액) ──────────────────────────────────────
# FinanceData/marcap GitHub 저장소의 연도별 parquet (일별·전종목 시가총액)
MARCAP_YEAR_URL = (
    "https://raw.githubusercontent.com/FinanceData/marcap/master/data/marcap-{year}.parquet"
)

# ─── 분석 기간 ────────────────────────────────────────────────────
START_YEAR = 2005                 # 분석 시작 연도 (김영익 소장 기준과 동일)
BASELINE_START = "2005-01"        # Z스코어 기준선 시작
BASELINE_END = "2025-12"          # Z스코어 기준선 끝 (장기평균 산정 구간)

# ─── 경로 ─────────────────────────────────────────────────────────
ROOT = Path(__file__).resolve().parent
CACHE_DIR = ROOT / "data" / "cache"
OUT_DIR = ROOT / "output"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
OUT_DIR.mkdir(parents=True, exist_ok=True)

# ─── 신호 임계치 (Z스코어 기준) ───────────────────────────────────
# |Z| 밴드: 과열/정상/저평가 신호등
Z_EXTREME = 2.0    # 🔴 심각한 과열(또는 극단 저평가)
Z_ELEVATED = 1.0   # 🟡 과열(또는 저평가) 진입
