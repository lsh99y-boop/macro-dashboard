# -*- coding: utf-8 -*-
"""매크로 대시보드 생성.

데이터 수집 → 지표 계산 → 차트(PNG) → 자립형 HTML 리포트(output/macro_dashboard.html).
실행:  .venv\\Scripts\\python.exe build_dashboard.py
"""
from __future__ import annotations
import base64
import datetime as dt
import io
import sys

# 콘솔(cp949)에서 이모지 출력 시 깨지지 않도록 UTF-8 고정
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:  # noqa: BLE001
    pass

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import numpy as np
import pandas as pd

import config as C
import macro_fetch as F
import macro_indicators as I
import export_motir as EM

# ─── 한글 폰트 ─────────────────────────────────────────────────────
# 실제 설치된 폰트 중에서 선택 (리눅스 CI는 나눔/Noto, 윈도우는 맑은 고딕).
import matplotlib.font_manager as _fm


def _set_korean_font():
    candidates = ["Malgun Gothic", "맑은 고딕", "NanumGothic", "NanumBarunGothic",
                  "Noto Sans CJK KR", "Noto Sans KR", "AppleGothic", "UnDotum"]
    available = {f.name for f in _fm.fontManager.ttflist}
    for name in candidates:
        if name in available:
            plt.rcParams["font.family"] = name
            return name
    return None


_kfont = _set_korean_font()
if not _kfont:
    print("[경고] 한글 폰트를 찾지 못했습니다 — 차트 한글이 깨질 수 있습니다.")
plt.rcParams["axes.unicode_minus"] = False

INK = "#1a2332"; MUTED = "#5b6b7f"; GRID = "#e3e8ef"
RED = "#e03131"; AMBER = "#f08c00"; GREEN = "#2f9e44"; BLUE = "#1971c2"
ACCENT = "#364fc7"; KOSPI_CLR = "#9775fa"


def _b64(fig) -> str:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=130, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return base64.b64encode(buf.getvalue()).decode()


# ─────────────────────────────────────────────────────────────────
# 차트
# ─────────────────────────────────────────────────────────────────
def chart_ratio(rr: I.RatioResult) -> str:
    fig, ax = plt.subplots(figsize=(9, 4.2))
    r = rr.ratio
    ax.plot(r.index, r.values, color=ACCENT, lw=1.6, zorder=5)
    m, s = rr.mean, rr.std
    ax.axhline(m, color=MUTED, lw=1, ls="--")
    ax.axhspan(m - s, m + s, color=GREEN, alpha=0.06)
    ax.axhspan(m + s, m + 2 * s, color=AMBER, alpha=0.08)
    ax.axhspan(m + 2 * s, r.max() * 1.05, color=RED, alpha=0.08)
    ax.text(r.index[0], m, f"  평균 {m:.1f}%", va="bottom", ha="left", color=MUTED, fontsize=9)
    # 최신·정점 표시
    ax.scatter([r.index[-1]], [r.iloc[-1]], color=RED, zorder=6, s=40)
    ax.annotate(f"{r.iloc[-1]:.1f}%", (r.index[-1], r.iloc[-1]),
                textcoords="offset points", xytext=(-6, 8), ha="right",
                color=RED, fontsize=10, fontweight="bold")
    pk = rr.latest["peak_date"]
    ax.annotate(f"사상최고 {rr.latest['peak_ratio']:.1f}%\n({pk:%Y-%m})",
                (pk, rr.latest["peak_ratio"]), textcoords="offset points",
                xytext=(6, -2), ha="left", color=MUTED, fontsize=8)
    # 10월 급락을 반영한 현재 추정치 (M2 이월) — 확정선과 구분해 별도 표시
    est_d = rr.latest["est_cap_date"]
    ax.scatter([est_d], [rr.latest["est_ratio"]], color=AMBER, zorder=6, s=38, marker="D")
    ax.annotate(f"급락반영 추정 {rr.latest['est_ratio']:.1f}%\n({est_d:%Y-%m})",
                (est_d, rr.latest["est_ratio"]), textcoords="offset points",
                xytext=(6, 4), ha="left", color=AMBER, fontsize=8, fontweight="bold")
    ax.set_title("① 코스피 시가총액 ÷ M2(광의통화) 비율", fontsize=12, color=INK, fontweight="bold", loc="left")
    ax.set_ylabel("%", color=MUTED)
    ax.grid(True, color=GRID, lw=0.6)
    ax.xaxis.set_major_locator(mdates.YearLocator(2))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    for sp in ax.spines.values():
        sp.set_color(GRID)
    return _b64(fig)


def _cycle_projection(s: pd.Series, H: int = 12, w: int = 5):
    """과거 정점 이후 '평균 경로'를 현재값에 붙여 미래 H개월 전망(평균·범위)."""
    v = s.values
    peaks = [i for i in range(w, len(v) - w) if v[i] == v[i - w:i + w + 1].max() and i + H < len(v)]
    ded = []                                   # 인접 정점 중복 제거(더 높은 쪽)
    for p in peaks:
        if ded and p - ded[-1] <= w:
            if v[p] >= v[ded[-1]]:
                ded[-1] = p
        else:
            ded.append(p)
    if len(ded) < 3:
        return None
    paths = np.array([[v[p + h] - v[p] for h in range(H + 1)] for p in ded])
    avg, lo, hi = paths.mean(0), paths.min(0), paths.max(0)
    fut = pd.date_range(s.index[-1], periods=H + 1, freq="ME")   # h=0 = 현재
    last = float(s.iloc[-1])
    return fut, last + avg, last + lo, last + hi


def chart_cycle(cr: I.CycleResult, kospi=None) -> str:
    fig, ax = plt.subplots(figsize=(9, 4.2))
    s = cr.series
    # 코스피 종합지수 오버레이(보조축) — 순환변동치선 뒤에 깔리게 zorder 낮춤
    ax2 = None
    if kospi is not None and len(kospi.dropna()):
        ax2 = ax.twinx()
        ks = kospi.loc[(kospi.index >= s.index[0]) & (kospi.index <= s.index[-1])].dropna()
        ax2.plot(ks.index, ks.values, color=KOSPI_CLR, lw=1.3, alpha=0.85, zorder=2,
                 label="코스피 종합지수(우축)")
        ax2.scatter([ks.index[-1]], [ks.iloc[-1]], color=KOSPI_CLR, s=28, zorder=3)
        ax2.annotate(f"{ks.iloc[-1]:,.0f}", (ks.index[-1], ks.iloc[-1]),
                     textcoords="offset points", xytext=(5, 2), ha="left",
                     color=KOSPI_CLR, fontsize=8.5, fontweight="bold")
        ax2.set_ylabel("코스피 종합지수", color=KOSPI_CLR, fontsize=9)
        ax2.tick_params(axis="y", colors=KOSPI_CLR, labelsize=8)
        for sp in ax2.spines.values():
            sp.set_color(GRID)
        # 순환변동치(ax)를 코스피(ax2) 위로 — 배경 투명 처리
        ax.set_zorder(ax2.get_zorder() + 1)
        ax.patch.set_visible(False)
    ax.plot(s.index, s.values, color=GREEN, lw=1.6, zorder=5, label="선행지수 순환변동치(좌축)")
    m, sd = float(s.mean()), float(s.std())        # 역대 평균·표준편차
    ax.axhline(100, color=MUTED, lw=1, ls="--")
    for k, cc in ((1, AMBER), (2, RED)):           # +1σ·+2σ 밴드
        ax.axhline(m + k * sd, color=cc, lw=0.8, ls=":")
        ax.text(s.index[0], m + k * sd, f" +{k}σ {m + k * sd:.1f}", va="bottom", ha="left", color=cc, fontsize=7)
    ax.axhline(m - sd, color=MUTED, lw=0.7, ls=":")
    ax.text(s.index[0], m, f" 평균 {m:.1f}", va="bottom", ha="left", color=MUTED, fontsize=7)
    ax.fill_between(s.index, 100, s.values, where=(s.values >= 100), color=GREEN, alpha=0.08)
    ax.fill_between(s.index, 100, s.values, where=(s.values < 100), color=RED, alpha=0.08)
    ax.scatter([s.index[-1]], [s.iloc[-1]], color=BLUE, zorder=6, s=40)
    ax.annotate(f"{s.iloc[-1]:.1f} ({s.index[-1]:%Y-%m})", (s.index[-1], s.iloc[-1]),
                textcoords="offset points", xytext=(-6, 8), ha="right",
                color=BLUE, fontsize=10, fontweight="bold")
    ax.annotate(f"평균 대비 {(s.iloc[-1] - m) / sd:+.1f}σ", (s.index[-1], s.iloc[-1]),
                textcoords="offset points", xytext=(-6, -13), ha="right", color=MUTED, fontsize=8)
    # 미래 전망: 과거 정점 이후 '평균 경로'를 현재값에 투영 (점선 + 범위 밴드)
    proj = _cycle_projection(s)
    if proj:
        fx, pm, plo, phi = proj
        ax.fill_between(fx, plo, phi, color=ACCENT, alpha=0.10, zorder=1)
        ax.plot(fx, pm, color=ACCENT, lw=1.5, ls="--", zorder=6)
        ax.axvline(s.index[-1], color=MUTED, lw=0.7, ls=":")
        ax.annotate(f"전망 {pm[-1]:.1f}\n(정점 후 평균경로)", (fx[-1], pm[-1]),
                    textcoords="offset points", xytext=(4, -4), ha="left",
                    color=ACCENT, fontsize=7.5, fontweight="bold")
    if cr.latest["peak_flag"] and cr.latest["recent_peak_date"] is not None:
        pk = cr.latest["recent_peak_date"]
        ax.scatter([pk], [s.loc[pk]], color=RED, zorder=7, s=45, marker="v")
        ax.annotate(f"정점 유력\n({pk:%Y-%m})", (pk, s.loc[pk]),
                    textcoords="offset points", xytext=(6, 6), ha="left",
                    color=RED, fontsize=8, fontweight="bold")
    ax.set_title("② 선행지수 순환변동치 × 코스피 종합지수", fontsize=12, color=INK, fontweight="bold", loc="left")
    ax.grid(True, color=GRID, lw=0.6)
    ax.xaxis.set_major_locator(mdates.YearLocator(2))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    for sp in ax.spines.values():
        sp.set_color(GRID)
    if ax2 is not None:
        h1, l1 = ax.get_legend_handles_labels()
        h2, l2 = ax2.get_legend_handles_labels()
        ax.legend(h1 + h2, l1 + l2, loc="upper left", fontsize=8,
                  framealpha=0.85, edgecolor=GRID)
    return _b64(fig)


def chart_matrix(mx: I.MatrixResult) -> str:
    fig, ax = plt.subplots(figsize=(6.4, 6.0))
    h = mx.history.tail(24)
    # 사분면 배경
    ax.axhline(0, color=MUTED, lw=1)
    ax.axvline(C.Z_ELEVATED, color=MUTED, lw=1, ls="--")
    xlim = (min(-1.5, h["z"].min() - 0.5), max(3.0, h["z"].max() + 0.5))
    ylim_abs = max(5.0, abs(h["slope"]).max() * 1.2)
    ax.set_xlim(*xlim); ax.set_ylim(-ylim_abs, ylim_abs)
    # 정점권/저점권 중립밴드(경기 모멘텀 횡보 구간)
    ax.axhspan(-C.CYCLE_FLAT_BAND, C.CYCLE_FLAT_BAND, color=MUTED, alpha=0.08, zorder=0)
    ax.text(xlim[0] + 0.1, 0, " 정점권/저점권(횡보)", ha="left", va="center",
            color=MUTED, fontsize=7.5, style="italic")
    # 분면 라벨
    ax.text(xlim[1] - 0.1, ylim_abs * 0.9, "과열·확장\n[위험]", ha="right", va="top", color=RED, fontsize=9, fontweight="bold")
    ax.text(xlim[1] - 0.1, -ylim_abs * 0.9, "과열해소·둔화\n[경계]", ha="right", va="bottom", color=AMBER, fontsize=9, fontweight="bold")
    ax.text(xlim[0] + 0.1, -ylim_abs * 0.9, "정상·수축\n[침체]", ha="left", va="bottom", color=BLUE, fontsize=9, fontweight="bold")
    ax.text(xlim[0] + 0.1, ylim_abs * 0.9, "정상·회복\n[우호]", ha="left", va="top", color=GREEN, fontsize=9, fontweight="bold")
    # 궤적
    ax.plot(h["z"], h["slope"], color=MUTED, lw=1, alpha=0.5, zorder=3)
    ax.scatter(h["z"], h["slope"], c=range(len(h)), cmap="viridis", s=18, zorder=4)
    ax.scatter([mx.x_z], [mx.y_slope], color=RED, s=120, zorder=6, edgecolor="white", linewidth=1.5)
    ax.annotate("현재", (mx.x_z, mx.y_slope), textcoords="offset points",
                xytext=(10, 6), color=RED, fontsize=11, fontweight="bold")
    ax.set_xlabel("밸류에이션 과열 (시총/M2 추세보정 Z) →", color=MUTED, fontsize=9)
    ax.set_ylabel("경기 모멘텀 (순환변동치 3개월변화) →", color=MUTED, fontsize=9)
    ax.set_title("③ 과열 × 사이클 2축 매트릭스 (최근 24개월)", fontsize=12, color=INK, fontweight="bold", loc="left")
    ax.grid(True, color=GRID, lw=0.5)
    for sp in ax.spines.values():
        sp.set_color(GRID)
    return _b64(fig)


def chart_exports(exports: dict) -> str:
    """6개 품목 월별 수출액(억$) 소형 다중 차트(3행×2열). 최근 EXPORT_MONTHS개월."""
    names = [n for n in C.EXPORT_ITEMS if not exports[n]["exp"].empty]
    rows = (len(names) + 1) // 2
    fig, axes = plt.subplots(rows, 2, figsize=(9.2, 2.45 * rows))
    axes = np.array(axes).flatten()
    N = C.EXPORT_MONTHS
    for ax, name in zip(axes, names):
        s = exports[name]["exp"].iloc[-N:]
        yoy = exports[name]["yoy"]
        color = C.EXPORT_ITEMS[name]["color"]
        x = range(len(s))
        bars = ax.bar(x, s.values, color=color, alpha=0.45, width=0.82)
        bars[-1].set_alpha(1.0)
        last = s.iloc[-1]
        mom = (s.iloc[-1] / s.iloc[-2] - 1) * 100 if len(s) >= 2 else float("nan")
        yv = float(yoy.iloc[-1]) if not yoy.empty else float("nan")
        ax.set_title(f"{name}  {s.index[-1]:%y.%m}  {last:,.0f}억$",
                     fontsize=11, color=INK, fontweight="bold", loc="left")
        def _c(v):
            return GREEN if (v == v and v >= 0) else RED
        txt = f"전월 {mom:+.1f}%\n전년 {yv:+.0f}%"
        ax.text(0.03, 0.95, txt, transform=ax.transAxes, fontsize=9, va="top", linespacing=1.4,
                color=INK, bbox=dict(boxstyle="round,pad=0.3", fc="white", ec=GRID, alpha=0.85))
        ticks = sorted({0, len(s) // 2, len(s) - 1})
        ax.set_xticks(list(ticks))
        ax.set_xticklabels([s.index[t].strftime("%y.%m") for t in ticks], fontsize=8, color=MUTED)
        ax.tick_params(length=0)
        ax.grid(True, axis="y", color=GRID, lw=0.5)
        for sp in ax.spines.values():
            sp.set_color(GRID)
        ax.margins(x=0.02)
    for ax in axes[len(names):]:
        ax.axis("off")
    fig.tight_layout(pad=1.0)
    return _b64(fig)


def _export_table_html(exports: dict) -> str:
    """품목별 최신월 수출액·전월대비·전년동월대비 요약표."""
    latest = None
    body = ""
    for name in C.EXPORT_ITEMS:
        s = exports[name]["exp"]
        yoy = exports[name]["yoy"]
        if s.empty:
            continue
        latest = s.index[-1]
        last = s.iloc[-1]
        mom = (s.iloc[-1] / s.iloc[-2] - 1) * 100 if len(s) >= 2 else float("nan")
        yv = float(yoy.iloc[-1]) if not yoy.empty else float("nan")
        cm = GREEN if (mom == mom and mom >= 0) else RED
        cy = GREEN if (yv == yv and yv >= 0) else RED
        dot = C.EXPORT_ITEMS[name]["color"]
        body += (
            f"<tr><td><span class='dot' style='background:{dot}'></span>{name}</td>"
            f"<td class='num'>{last:,.0f}</td>"
            f"<td class='num' style='color:{cm}'>{mom:+.1f}%</td>"
            f"<td class='num' style='color:{cy}'>{yv:+.0f}%</td></tr>"
        )
    cap = f"{latest:%Y-%m}" if latest is not None else "—"
    return (
        f"<table class='xt'><thead><tr><th>품목</th><th class='num'>수출(억$)</th>"
        f"<th class='num'>전월대비</th><th class='num'>전년동월</th></tr></thead>"
        f"<tbody>{body}</tbody></table>"
        f"<div class='xtcap'>기준월 {cap} · 산업통상부 '수출입 동향' 발표치(전년동월=공식 증감률)</div>"
    )


# ─────────────────────────────────────────────────────────────────
# HTML
# ─────────────────────────────────────────────────────────────────
def _cycle_tail(cr) -> str:
    """국면별 안내 문구 꼬리말. 최근 1년 고점/저점을 동적으로 참조."""
    CY = cr.latest
    if CY["peak_flag"]:
        return f"이며 <b>{CY['consec_down']}개월 연속 하락 → 정점(peak) 통과 유력</b>입니다."
    if CY["trough_flag"]:
        return f"이며 {CY['consec_up']}개월 연속 상승으로 바닥 탈출이 진행 중입니다."
    sr = cr.series.tail(13)                       # 최근 약 1년
    hi_i, hi_v = sr.idxmax(), float(sr.max())
    lo_i, lo_v = sr.idxmin(), float(sr.min())
    ph = CY["phase"]
    if ph == "정점권":
        return f"으로, {hi_i:%Y-%m} 고점({hi_v:.1f}) 부근에서 횡보 중입니다(둔화 초기)."
    if ph == "저점권":
        return f"으로, {lo_i:%Y-%m} 저점({lo_v:.1f}) 부근에서 횡보 중입니다(회복 초기)."
    if ph == "둔화":
        return f"로, {hi_i:%Y-%m} 고점({hi_v:.1f}) 대비 모멘텀이 꺾이고 있습니다."
    if ph == "수축":
        return "으로, 기준선 아래에서 하락이 이어집니다."
    # 확장·회복 등
    return f"으로, {CY['phase_desc']}."


def build_html(rr, cr, mx, imgs: dict, m2_latest_date, exports: dict | None = None,
               kospi=None) -> str:
    L = rr.latest
    CY = cr.latest
    zd = L["z_detrended"]
    zd_txt = f"{zd:+.2f}σ" if zd == zd else "—"
    zcolor = RED if (zd == zd and zd >= C.Z_ELEVATED) else (GREEN if (zd == zd and zd <= -C.Z_ELEVATED) else MUTED)
    verdict = (
        f"현재 시장은 <b>{mx.quadrant}</b> 국면입니다. "
        f"밸류에이션(시총/M2)은 확정 최신 <b>{L['ratio']:.1f}%</b>({L['date']:%Y-%m}), "
        f"10월 급락을 반영한 추정은 <b>{L['est_ratio']:.1f}%</b> — "
        f"장기평균({rr.mean:.1f}%) 대비 추세보정 <b>{zd_txt}</b> "
        f"(역사적 상위 {100 - L['percentile']:.0f}%)로 {L['emoji']} <b>{L['label']}</b>. "
        f"경기 선행 사이클은 <b>{CY['phase']}</b> 국면" + _cycle_tail(cr)
    )
    today = dt.date.today().strftime("%Y-%m-%d")
    kospi_cap = ""
    if kospi is not None and len(kospi.dropna()):
        kk = kospi.dropna()
        kospi_cap = (f'<div class="xtcap">② 코스피 종합지수 최신 '
                     f'<b>{kk.iloc[-1]:,.0f}</b> ({kk.index[-1]:%Y-%m-%d} 종가)</div>')

    def card(emoji, label, big, sub, color):
        return f"""<div class="card"><div class="ce" style="color:{color}">{emoji}</div>
<div class="cl">{label}</div><div class="cb" style="color:{color}">{big}</div>
<div class="cs">{sub}</div></div>"""

    cards = (
        card(L["emoji"], "밸류에이션(확정)", f"{L['ratio']:.1f}%",
             f"장기평균 {rr.mean:.1f}% 대비 · {L['date']:%Y-%m}", RED if zd == zd and zd >= 1 else GREEN)
        + card("📉", "현재 추정(급락반영)", f"{L['est_ratio']:.1f}%",
               f"시총 {L['est_cap_date']:%Y-%m}÷M2 {L['est_m2_date']:%Y-%m}", AMBER)
        + card("📏", "추세보정 Z", zd_txt,
               f"{L['label']} · 원시 {L['z']:+.1f}σ", zcolor)
        + card("🔻" if CY["peak_flag"] else "➡️", "경기 사이클", CY["phase"],
               f"순환변동치 {CY['value']:.1f} · 종합 {mx.quadrant}", BLUE)
    )

    # 산자부 품목별 수출 섹션 (데이터 있을 때만)
    export_section = ""
    if exports and imgs.get("exports"):
        export_section = (
            "<h2 class=\"sec\">🚢 품목별 수출 동향 <span>· 산업통상부 수출입동향</span></h2>"
            f"<div class=\"chart\"><img src=\"data:image/png;base64,{imgs['exports']}\"></div>"
            + _export_table_html(exports)
            + "<div class=\"note\">"
            "<b>데이터 출처</b> · 산업통상부(산자부) 월간 '수출입 동향' 보도자료의 "
            "「20대 주요품목별 수출액(억 달러)·증감률(%)」 표(첨부 PDF)를 수집. "
            "<b>전년동월대비(%)는 산자부 공식 발표치</b>, 전월대비(%)는 월 수출액으로 계산. "
            "수출액은 억달러(FOB) 반올림값입니다.<br>"
            "<b>유의</b> · 산자부 잠정치는 매월 1일경 발표되며 이후 관세청 확정치로 소폭 정정될 수 있습니다. "
            "이차전지·선박 등 소규모 품목은 반올림으로 전월대비가 거칠게 보일 수 있습니다."
            "</div>"
        )

    return f"""<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>매크로 밸류·사이클 대시보드</title>
<style>
:root{{--ink:{INK};--muted:{MUTED};--grid:{GRID};}}
*{{box-sizing:border-box}} body{{margin:0;background:#f5f7fa;color:var(--ink);
font-family:'Malgun Gothic','맑은 고딕',system-ui,sans-serif;line-height:1.6}}
.wrap{{max-width:980px;margin:0 auto;padding:28px 18px 60px}}
h1{{font-size:24px;margin:0 0 2px}} .sub{{color:var(--muted);font-size:13px;margin-bottom:20px}}
.verdict{{background:#fff;border:1px solid var(--grid);border-left:4px solid {ACCENT};
border-radius:10px;padding:16px 18px;margin-bottom:22px;font-size:15px}}
.cards{{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:26px}}
.card{{background:#fff;border:1px solid var(--grid);border-radius:12px;padding:14px;text-align:center}}
.ce{{font-size:22px}} .cl{{color:var(--muted);font-size:12px;margin:2px 0}}
.cb{{font-size:20px;font-weight:800}} .cs{{color:var(--muted);font-size:11px;margin-top:4px}}
.chart{{background:#fff;border:1px solid var(--grid);border-radius:12px;padding:12px;margin-bottom:18px}}
.chart img{{width:100%;display:block}}
.two{{display:grid;grid-template-columns:1fr 1fr;gap:18px}}
.note{{font-size:12px;color:var(--muted);background:#fff;border:1px dashed var(--grid);
border-radius:10px;padding:14px 16px;margin-top:8px}}
.note b{{color:var(--ink)}}
h2.sec{{font-size:18px;margin:30px 0 12px}} h2.sec span{{color:var(--muted);font-size:13px;font-weight:400}}
.xt{{width:100%;border-collapse:collapse;background:#fff;border:1px solid var(--grid);
border-radius:12px;overflow:hidden;font-size:14px;margin-bottom:8px}}
.xt th,.xt td{{padding:10px 12px;border-bottom:1px solid var(--grid);text-align:left}}
.xt thead th{{background:#f1f3f8;color:var(--muted);font-size:12px;font-weight:600}}
.xt tbody tr:last-child td{{border-bottom:none}}
.xt .num{{text-align:right;font-variant-numeric:tabular-nums;font-weight:700}}
.xt thead .num{{font-weight:600}}
.dot{{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:7px;vertical-align:middle}}
.xtcap{{font-size:11px;color:var(--muted);margin:2px 2px 18px}}
@media(max-width:760px){{.cards{{grid-template-columns:repeat(2,1fr)}}.two{{grid-template-columns:1fr}}}}
</style></head><body><div class="wrap">
<h1>📊 매크로 밸류 · 사이클 대시보드</h1>
<div class="sub">코스피 시총/M2 과열도 × 경기 선행지수 순환변동치 · 생성일 {today}</div>
<div class="verdict">🧭 {verdict}</div>
<div class="cards">{cards}</div>
<div class="chart"><img src="data:image/png;base64,{imgs['ratio']}"></div>
<div class="chart"><img src="data:image/png;base64,{imgs['cycle']}"></div>
{kospi_cap}
<div class="chart"><img src="data:image/png;base64,{imgs['matrix']}"></div>
{export_section}
<div class="note">
<b>데이터 출처</b> · M2(광의통화 평잔·원계열): 한국은행 ECOS 161Y006 — 최신 {m2_latest_date:%Y-%m}.
코스피 시가총액: KRX/marcap(일별 전종목 합산, 월말) — 최신 {L['est_cap_date']:%Y-%m-%d}.
선행지수 순환변동치: 한국은행 ECOS 901Y067 — 최신 {CY['date']:%Y-%m}.
코스피 종합지수(월말 종가): 한국은행 ECOS 901Y014.<br>
<b>유의</b> · ① M2·순환변동치는 월간이며 1~2개월 시차·사후개정이 있습니다(확정값 아님).
② M2 분모가 꾸준히 커져 비율의 장기평균선 자체가 우상향하므로, 단순 "평균회귀" 단정은 위험합니다 →
'추세보정 Z'(5년 롤링 기준)를 함께 보세요. ③ 정점/저점은 사후에만 확정됩니다
('{CY['consec_down']}개월 연속 하락=정점 유력'은 규칙 기반 잠정 판정).
④ ②번 차트의 <b>우측 점선 '전망'은 과거 정점 이후 평균 경로를 현재값에 붙인 시나리오</b>일 뿐,
예측이 아닙니다(밴드=과거 정점들의 최소~최대 범위). ⑤ 이 지표는 <b>중장기 국면 배경 필터</b>이지
단타 신호가 아닙니다 — 타이밍은 파동/피보나치 레이어가 담당.
</div>
</div></body></html>"""


def generate_html() -> str:
    """데이터 수집→계산→차트→HTML 문자열 생성 (파일 미기록)."""
    print("데이터 수집 중…")
    m2 = F.fetch_m2()
    cci = F.fetch_leading_cycle()
    cap = F.fetch_kospi_marketcap()
    try:
        kospi = F.fetch_kospi_index()
    except Exception as e:  # noqa: BLE001
        print(f"  [경고] 코스피 종합지수 수집 실패 — 오버레이 생략: {e}")
        kospi = None
    print("지표 계산 중…")
    rr = I.compute_ratio_zscore(cap, m2)
    cr = I.compute_cycle_phase(cci)
    mx = I.compute_matrix(rr, cr)
    print("산자부 수출 동향 수집 중…")
    try:
        exports = EM.fetch_exports()
    except Exception as e:  # noqa: BLE001
        print(f"  [경고] 수출 동향 수집 실패 — 섹션 생략: {e}")
        exports = {n: {"exp": pd.Series(dtype=float), "yoy": pd.Series(dtype=float)}
                   for n in C.EXPORT_ITEMS}
    print("차트 생성 중…")
    imgs = {"ratio": chart_ratio(rr), "cycle": chart_cycle(cr, kospi), "matrix": chart_matrix(mx)}
    if any(not exports[n]["exp"].empty for n in exports):
        imgs["exports"] = chart_exports(exports)
    html = build_html(rr, cr, mx, imgs, m2.index[-1], exports, kospi)
    # 콘솔 요약
    print(f"\n[밸류] 시총/M2 {rr.latest['ratio']:.1f}%  Z {rr.latest['z']:+.2f}σ  {rr.latest['emoji']} {rr.latest['label']}")
    print(f"[사이클] 순환변동치 {cr.latest['value']:.1f}  국면 {cr.latest['phase']}  (연속하락 {cr.latest['consec_down']}개월)")
    print(f"[종합] {mx.quadrant} — {mx.desc}")
    return html


def main():
    if not C.ECOS_KEY:
        raise SystemExit("ECOS_KEY가 없습니다. 환경변수 ECOS_KEY 또는 .ecos_key 파일을 설정하세요.")
    html = generate_html()
    out = C.OUT_DIR / "macro_dashboard.html"
    out.write_text(html, encoding="utf-8")
    print(f"완료 → {out}")  # 상세 요약은 generate_html() 내부에서 이미 출력됨
    return out


if __name__ == "__main__":
    main()
