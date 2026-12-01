# -*- coding: utf-8 -*-
"""산업통상부(motir.go.kr) '수출입 동향' 보도자료에서 20대 주요품목 월별 수출액·증감률 수집.

산자부가 매월 1일경 발표하는 '수출입 동향' 보도자료 **첨부 PDF**에는
「 N월 20대 주요품목별 수출액(억 달러) 및 증감률(%) 」 표가 텍스트로 들어 있고,
증감률은 전년동월대비(YoY) 공식 수치다. 이 PDF 표를 파싱해 품목별 월 시계열을 만든다.

- 제목검색(searchCondition=1)으로 월간 '수출입 동향' 글의 article_id 수집
- 각 글의 첨부 PDF 다운로드 → 「주요품목별 수출액」 표 파싱 → {품목: {'exp': 억USD, 'yoy': %}}
- 월별 JSON 캐시(data/cache/motir_YYYYMM.json) — 최근 2개월은 정정 반영 위해 매번 재조회
  (과거분은 커밋된 캐시를 재사용하므로 CI는 최신 월 PDF만 내려받는다.)

주의: 본문 HTML 표는 최근 2~3개월만 존재하지만 PDF는 전 기간 동일 포맷이라 PDF를 쓴다.
"""
from __future__ import annotations
import io
import re
import json
import datetime as dt
import requests
import pandas as pd

import config as C

_BOARD = "https://www.motir.go.kr/kor/article/ATCL3f49a5a8c"
_HOST = "https://www.motir.go.kr"
_SESSION = requests.Session()
_SESSION.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"
})

_ITEM_NAMES = list(C.EXPORT_ITEMS.keys())   # 표 라벨과 동일해야 함

# 20대 주요품목 라벨 사전(붙어서 추출된 라벨행을 재분리하는 용도). 긴 이름 우선.
_VOCAB = sorted([
    "반도체", "디스플레이", "무선통신기기", "무선통신", "컴퓨터", "자동차부품", "자동차",
    "선박", "석유제품", "석유화학", "이차전지", "일반기계", "전기기기", "철강", "비철금속",
    "농수산식품", "농수산", "화장품", "생활용품", "섬유", "가전", "바이오헬스",
], key=len, reverse=True)


def _resplit(label_text: str) -> list[str]:
    """라벨행 텍스트(공백 제거 후) → 사전 기반 그리디 매칭으로 품목 리스트 복원.
    모르는 글자(구/분/전체 등)는 건너뛴다. 붙어 추출된 라벨도 올바르게 분리."""
    s = re.sub(r"\s+", "", label_text)
    out: list[str] = []
    i = 0
    while i < len(s):
        for w in _VOCAB:
            if s.startswith(w, i):
                out.append(w); i += len(w); break
        else:
            i += 1
    return out


def _parse_rate(s: str) -> float | None:
    """'+259'→259.0, '△44'→-44.0, '-5'→-5.0. 못 읽으면 None."""
    neg = ("△" in s) or ("▲" in s) or ("-" in s) or ("감" in s)
    m = re.search(r"([\d,]+(?:\.\d+)?)", s)
    if not m:
        return None
    v = float(m.group(1).replace(",", ""))
    return -v if neg else v


def find_monthly_articles(max_pages: int = 8) -> dict[tuple[int, int], str]:
    """제목검색으로 '수출입 동향'(ICT 제외) 월간 보도자료의 (year,month)->article_id.
    최신 페이지부터 보므로 같은 달 중복 시 먼저(최신) 글을 유지한다."""
    found: dict[tuple[int, int], str] = {}
    # 띄어쓰기 변형('수출입 동향'/'수출입동향') 모두 포함되도록 검색어 2종 사용
    for keyword in ("수출입 동향", "수출입동향"):
        for pg in range(1, max_pages + 1):
            r = _SESSION.get(_BOARD, params={
                "pageIndex": pg, "searchCondition": 1, "searchKeyword": keyword,
            }, timeout=30)
            hits = re.findall(r"article\.view\('(\d+)'\)[^>]*>([\s\S]{0,180}?)</a>", r.text)
            if not hits:
                break
            for aid, raw in hits:
                title = re.sub(r"<[^>]+>", "", raw).strip()
                if "수출입" not in title or "동향" not in title:
                    continue
                if "ICT" in title or "정보통신" in title:
                    continue
                # '2025년 연간 및 12월', '2026년 상반기 및 6월' 등도 월을 뽑도록 유연화
                m = re.search(r"(20\d\d)\s*년[^\d]{0,7}(\d{1,2})\s*월", title)
                if not m:
                    continue
                found.setdefault((int(m.group(1)), int(m.group(2))), aid)
    return found


def _pdf_url(aid: str) -> str | None:
    """보도자료 글의 첨부 중 .pdf 다운로드 URL(전체경로)."""
    t = _SESSION.get(f"{_BOARD}/{aid}/view", timeout=30).text
    for m in re.finditer(
        r"<a[^>]+href=[\"']((?:/attach/down|https?://[^\"']*attach[^\"']*)/[^\"']+)[\"'][^>]*>([\s\S]*?)</a>", t):
        name = re.sub(r"<[^>]+>", "", m.group(2))
        if ".pdf" in name.lower():
            href = m.group(1)
            return href if href.startswith("http") else _HOST + href
    return None


def _parse_pdf(url: str) -> dict[str, dict[str, float]]:
    """PDF의 「주요품목별 수출액」 표 → {품목: {'exp': 억USD, 'yoy': %}} (EXPORT_ITEMS 품목만).

    PDF 텍스트는 월마다 줄바꿈이 달라, 줄이 아니라 '토큰 스트림'(라벨 단어 / '숫자 (증감)' 쌍)을
    순서대로 읽어 라벨행 다음의 값행을 인덱스로 짝짓는다. 표는 보통 라벨7·값7 × 3행."""
    from pypdf import PdfReader
    raw = _SESSION.get(url, timeout=90).content
    reader = PdfReader(io.BytesIO(raw))
    text = "\n".join((p.extract_text() or "") for p in reader.pages)
    # 표 첫 행 '반도체 디스플레이 …'를 앵커로(제목 단어가 라벨행에 섞여 밀리는 것 방지).
    # 요약문의 '반도체 수출은 …'은 뒤에 라벨이 아니라 '수출'이 와서 제외됨.
    #  (신) '반도체 … 선박\n410 (+179) 16 (+2) …'  — 라벨행 + '값(증감)'행
    #  (구) '반도체 … 선박\n수출액 251.6 …\n증감률 +160.8 …' — 값·증감 별도 행
    # 연말 '연간 및 N월' 보도자료는 연간 누계표(값 ~12배)와 월간표가 공존 →
    # 후보 표를 모두 파싱해 '반도체 수출액이 가장 작은' 표(=월간)를 고른다.
    results: list[dict] = []
    for a in re.finditer(r"반도체\s*디스플", text):
        region = text[a.start(): a.start() + 900]
        d = _parse_old(region) if "수출액" in region[:160] else _parse_new(region)
        if d and "반도체" in d:
            results.append(d)
    if not results:
        return {}
    return min(results, key=lambda d: d["반도체"]["exp"])


def _parse_new(region: str) -> dict[str, dict[str, float]]:
    """신 포맷: 라벨행 + '값 (증감)'행. 라벨은 사전으로 재분리해 인덱스 정렬."""
    toks: list[tuple[str, object]] = []
    for m in re.finditer(r"([\d,]+(?:\.\d+)?)\s*\(\s*([^)]*?)\s*\)|([가-힣]+)", region):
        if m.group(3) is not None:
            toks.append(("L", m.group(3)))
        else:
            toks.append(("V", (m.group(1), m.group(2))))
    groups: list[list] = []
    for typ, val in toks:
        if groups and groups[-1][0] == typ:
            groups[-1][1].append(val)
        else:
            groups.append([typ, [val]])
    out: dict[str, dict[str, float]] = {}
    blocks = 0
    for gi in range(len(groups) - 1):
        if groups[gi][0] != "L" or groups[gi + 1][0] != "V":
            continue
        labels = [x for tok in groups[gi][1] for x in _resplit(tok)]
        vals = groups[gi + 1][1]
        if not any(l in _ITEM_NAMES for l in labels):
            continue
        for k, label in enumerate(labels):
            if label in _ITEM_NAMES and label not in out and k < len(vals):
                out[label] = {"exp": float(vals[k][0].replace(",", "")),
                              "yoy": _parse_rate(vals[k][1])}
        blocks += 1
        if len(out) >= len(_ITEM_NAMES) or blocks >= 5:
            break
    return out


def _parse_old(region: str) -> dict[str, dict[str, float]]:
    """구 포맷: 라벨행 / '수출액 …'행 / '증감률 …'행. 라벨↔값↔증감을 인덱스로 정렬.
    라벨에서 '전체'(총계)는 사전에 없어 자동 제외되고 맨 끝 값만 남으므로 앞쪽 정렬엔 무해."""
    out: dict[str, dict[str, float]] = {}
    labels: list[str] = []
    amts: list[str] = []
    for ln in region.splitlines():
        ln = ln.strip()
        if not ln:
            continue
        if ln.startswith("역대순위") or ln.startswith("순위"):
            continue
        if ln.startswith("수출액"):
            amts = re.findall(r"[\d,]+\.?\d*", ln[3:])
            continue
        if ln.startswith("증감률"):
            rates = re.findall(r"[△▲+\-]?\s?\d+\.?\d*", ln[3:])
            for k, label in enumerate(labels):
                if label in _ITEM_NAMES and label not in out and k < len(amts):
                    yoy = _parse_rate(rates[k]) if k < len(rates) else None
                    out[label] = {"exp": float(amts[k].replace(",", "")), "yoy": yoy}
            labels, amts = [], []
            if len(out) >= len(_ITEM_NAMES):
                break
            continue
        cand = _resplit(ln)
        if len(cand) >= 2:          # 라벨행
            labels = cand
    return out


def fetch_exports(months: int | None = None) -> dict[str, dict[str, pd.Series]]:
    """품목별 월 수출액(억USD)·YoY(%) 시계열. {품목: {'exp': Series, 'yoy': Series}}."""
    months = months or C.EXPORT_MONTHS
    # 보도자료 목록(네트워크). 실패해도 커밋된 캐시로 섹션을 유지한다.
    try:
        articles = find_monthly_articles()
    except Exception as e:  # noqa: BLE001
        print(f"  [산자부] 보도자료 목록 조회 실패 — 캐시만 사용: {e}")
        articles = {}
    # 캐시에 있는 월도 후보에 포함(목록 조회가 비어도 과거분 표시)
    cached_keys = set()
    for p in C.CACHE_DIR.glob("motir_*.json"):
        m = re.search(r"motir_(\d{4})(\d{2})", p.name)
        if m:
            cached_keys.add((int(m.group(1)), int(m.group(2))))
    keys = sorted(set(articles) | cached_keys, reverse=True)[: months + 2]
    cur_ord = dt.date.today().year * 12 + dt.date.today().month
    records: dict[tuple[int, int], dict] = {}
    for (y, mo) in keys:
        cpath = C.CACHE_DIR / f"motir_{y}{mo:02d}.json"
        recent = (y * 12 + mo) >= cur_ord - 2        # 최근 2개월은 정정 반영 재조회
        data: dict = {}
        if cpath.exists() and not recent:
            data = json.loads(cpath.read_text(encoding="utf-8"))
        elif (y, mo) in articles:
            try:
                url = _pdf_url(articles[(y, mo)])
                if url:
                    data = _parse_pdf(url)
            except Exception as e:  # noqa: BLE001
                print(f"  [산자부] {y}-{mo:02d} PDF 파싱 실패: {e}")
            if data:
                cpath.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            elif cpath.exists():
                data = json.loads(cpath.read_text(encoding="utf-8"))
        elif cpath.exists():          # 목록엔 없지만 캐시가 있으면 사용
            data = json.loads(cpath.read_text(encoding="utf-8"))
        if data:
            records[(y, mo)] = data
    out: dict[str, dict[str, pd.Series]] = {}
    ordered = sorted(records.keys())
    for name in _ITEM_NAMES:
        exp, yoy = {}, {}
        for (y, mo) in ordered:
            d = pd.Timestamp(y, mo, 1) + pd.offsets.MonthEnd(0)
            rec = records[(y, mo)].get(name)
            if not rec:
                continue
            if rec.get("exp") is not None:
                exp[d] = rec["exp"]
            if rec.get("yoy") is not None:
                yoy[d] = rec["yoy"]
        out[name] = {"exp": pd.Series(exp, dtype=float).sort_index(),
                     "yoy": pd.Series(yoy, dtype=float).sort_index()}
    return out


if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    data = fetch_exports()
    print("품목별 월 수출(산자부 보도자료 PDF) — 최신/전월/전년:")
    for name, d in data.items():
        s, yoy = d["exp"], d["yoy"]
        if s.empty:
            print(f"  {name}: 데이터 없음"); continue
        mom = (s.iloc[-1] / s.iloc[-2] - 1) * 100 if len(s) >= 2 else float("nan")
        yv = yoy.iloc[-1] if not yoy.empty else float("nan")
        print(f"  {name:5s} {s.index[-1]:%Y-%m}  {s.iloc[-1]:6.0f}억$  "
              f"전월 {mom:+6.1f}%  전년(공식) {yv:+6.1f}%  n={len(s)}  범위 {s.index[0]:%Y-%m}~{s.index[-1]:%Y-%m}")
