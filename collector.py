#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
뉴스레이더 - 1단계 수집기 (collector.py)
------------------------------------------------------------
하는 일:
  1) 관심 키워드마다 뉴스를 수집
       - 국내: 네이버 검색 API (news)  +  구글 뉴스 RSS(한국어)
       - 외신: 구글 뉴스 RSS(영어, 투자/경제/정치)
  2) 각 기사 원문 페이지에서 '본문 전체'를 추출 (전문 추출)
  3) 같은 뉴스는 1건으로 중복 제거 (제목 유사도)
  4) 중요도(red/orange/gray)를 '키워드 매칭'으로 즉시 표시  ※ AI 미사용
  5) 결과 저장:  news.json (표/리더뷰용)  +  glossary.json (용어집, 누적)

★ 비용 안내(중요):
  - 이 수집기는 더 이상 Claude(AI)를 호출하지 않습니다 → 자동수집을 켜둬도 결제가 발생하지 않습니다.
  - 요약 / 번역 / 질문은 사이트(news.html)에서 사용자가 버튼을 누를 때만 실행됩니다(=본 것만 소량 과금).

주의:
  - 개인용(나만 보기) 전제입니다. 추출한 본문을 외부에 공개 배포하지 마세요.
"""

import os
import re
import json
import time
import html
import difflib
import datetime as dt

import requests
import feedparser
import trafilatura

# ──────────────────────────────────────────────────────────────
# 설정 (환경변수로 키를 넣습니다. README 참고)
# ──────────────────────────────────────────────────────────────
NAVER_ID      = os.getenv("NAVER_ID", "")
NAVER_SECRET  = os.getenv("NAVER_SECRET", "")
# ※ AI(요약·번역) 제거됨 — 수집기는 Claude를 호출하지 않습니다(수집 비용 0).
#    요약/번역/질문은 사이트(news.html)에서 필요할 때만 사용자가 실행합니다.
NTFY_TOPIC    = os.getenv("NTFY_TOPIC", "")   # ntfy 채널명(폰 알림). 비면 알림 건너뜀
NTFY_SERVER   = os.getenv("NTFY_SERVER", "https://ntfy.sh")
SITE_URL      = os.getenv("SITE_URL", "https://20251014peru-gif.github.io/news.html")  # 알림 누르면 열릴 사이트

# 관심 키워드 (사이트의 '관심 키워드'와 연동될 값. 우선 파일에서 읽고, 없으면 기본값)
# 항상 수집하는 핵심 고정 키워드 (달님 관심축: 반도체AI·2차전지·국내미국지수·거시)
CORE_KEYWORDS = [
    "금리", "연준", "환율", "CPI", "관세", "한국은행",
    "HBM", "AI반도체", "온디바이스AI", "2차전지", "전고체", "전력설비",
    "코스피", "코스닥", "나스닥", "외국인수급",
]
DEFAULT_KEYWORDS = CORE_KEYWORDS

# 급상승(트렌드) 키워드를 매 실행마다 자동으로 몇 개 섞을지
TREND_ADD_COUNT = 5
# 트렌드에서 제외할 잡음(연예·스포츠 등 투자 무관 흔한 단어)
TREND_STOP = ["드라마","야구","축구","날씨","로또","연예","아이돌","예능","영화","웹툰","게임",
              "ai","mu","트럼프","날씨","경기","콘서트","티켓","시즌","방송","출연","배우","가수",
              "월드컵","올림픽","드라이브","맛집","여행","레시피","건강","다이어트"]
# 트렌드 키워드 최소 조건(투자 무관 잡음 컷)
import re as _re
def _trend_ok(t):
    t=(t or "").strip()
    if len(t)<2: return False
    if _re.fullmatch(r"[a-zA-Z]{1,3}", t): return False  # mu, ai 등 짧은 영문
    if any(s==t or s in t for s in TREND_STOP): return False
    return True

# 키워드당 가져올 개수
NAVER_PER_KW   = 8
GOOGLE_PER_KW  = 6
FOREIGN_PER_KW = 5

# ── 해외 AI 뉴스 (고정 소스) ──────────────────────────────────────
# 국내 키워드 수집과 별개로, 해외 AI 뉴스 몇 곳을 항상 함께 긁는다.
# ★ TechCrunch 직결 RSS(techcrunch.com/category/artificial-intelligence/feed/)는
#   데이터센터 IP(깃허브 Actions)에서 Cloudflare 403 으로 막혔다(2026-12-13 실측).
#   그래서 구글 뉴스 RSS 의 site: 검색을 1순위로 두고, 직결 피드는 마지막 보험으로만 둔다.
#   소스 하나가 죽어도 나머지는 계속 수집한다(fetch_ai_foreign 참고).
AI_PER_SOURCE = 8          # 소스 하나에서 가져올 최대 건수
AI_KEYWORD    = "AI"       # news.json 의 kw 로 붙는 이름(사이트에서 이 이름으로 묶인다)
AI_SOURCES = [
    # 1순위: 구글 뉴스 RSS — TechCrunch AI (데이터센터 IP에서도 열린다)
    {"name": "TechCrunch AI", "kind": "gnews", "origin": "TechCrunch",
     "url": "https://news.google.com/rss/search?q=site%3Atechcrunch.com+artificial+intelligence"
            "&hl=en-US&gl=US&ceid=US%3Aen"},
    # 해외 AI 뉴스 전반(매체는 구글 뉴스가 알려주는 source 를 쓴다) — 최근 2일
    {"name": "해외 AI 뉴스", "kind": "gnews", "origin": "",
     "url": "https://news.google.com/rss/search?q=%22artificial+intelligence%22+when%3A2d"
            "&hl=en-US&gl=US&ceid=US%3Aen"},
    # The Verge AI — 직결 Atom 피드 200 확인
    {"name": "The Verge AI", "kind": "rss", "origin": "The Verge",
     "url": "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml"},
    # TechCrunch 직결 — 403 이 날 수 있고, 위 구글 뉴스판과 기사가 겹친다.
    # 그래서 구글 뉴스판이 한 건이라도 받아왔으면 건너뛰는 보험으로만 둔다(fallback_of).
    {"name": "TechCrunch AI(직결)", "kind": "rss", "origin": "TechCrunch",
     "url": "https://techcrunch.com/category/artificial-intelligence/feed/",
     "fallback_of": "TechCrunch AI"},
]

# 본문 최소 길이(이보다 짧으면 추출 실패로 간주 → 요약만 사용)
MIN_BODY_LEN = 200
GOOGLE_FIX_MAX = 80        # 한 번 수집에서 네이버로 다시 찾아볼 구글 기사 최대 건수

# ── 예약 시각 대비 지연 (알림에 한 줄 남기기) ─────────────────────────
# 깃허브 예약 실행은 바쁘면 통째로 건너뛰고 몇 시간씩 밀린다(2026-12 실측: 20분 간격인데 8~16시간 퉁김).
# 로그에만 남으면 사용자가 모르므로, 앞선 수집과 간격이 크면 수집 완료 푸시 본문 맨 앞에 한 줄 붙인다.
# 직전 실행 시각은 lite/run.json 에 남긴다 — news.yml 이 lite/ 를 통째로 커밋하므로 워크플로는 손대지 않는다.
RUN_STATE_PATH  = os.path.join("lite", "run.json")
DELAY_NOTICE_MIN = 60      # 앞선 수집에서 이만큼(분) 비었으면 알린다 = 20분 간격 3칸 이상

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"),
    "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
}


# ──────────────────────────────────────────────────────────────
# 유틸
# ──────────────────────────────────────────────────────────────
def strip_tags(s: str) -> str:
    s = re.sub(r"<[^>]+>", "", s or "")
    return html.unescape(s).strip()

def norm_title(t: str) -> str:
    """중복 판단용 제목 정규화"""
    t = strip_tags(t).lower()
    t = re.sub(r"\[[^\]]*\]", " ", t)          # [속보] 등 제거
    t = re.sub(r"[^0-9a-z가-힣]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


# ── 예약 실행 지연 표시 ────────────────────────────────────────────
def fmt_minutes(m) -> str:
    """95 -> '1시간 35분'"""
    h, m = divmod(int(m), 60)
    return f"{h}시간 {m}분" if h else f"{m}분"


def read_prev_run():
    """직전 실행 기록(lite/run.json)에서 last_run(UTC ISO)을 읽는다. 없으면 None."""
    try:
        with open(RUN_STATE_PATH, encoding="utf-8") as f:
            return json.load(f).get("last_run")
    except Exception:
        return None


def run_gap_minutes(prev_iso, now_utc):
    """직전 실행과 이번 실행 사이 간격(분). 계산할 수 없으면 None."""
    if not prev_iso:
        return None
    try:
        prev = dt.datetime.fromisoformat(prev_iso)
        if prev.tzinfo is None:
            prev = prev.replace(tzinfo=dt.timezone.utc)
        return int((now_utc - prev).total_seconds() // 60)
    except Exception:
        return None


def save_run_state(now_utc, gap, extra=None):
    """이번 실행 시각을 남긴다. 다음 실행이 '얼마나 밀렸는지'를 알 수 있게."""
    try:
        os.makedirs(os.path.dirname(RUN_STATE_PATH), exist_ok=True)
        state = {"last_run": now_utc.replace(microsecond=0).isoformat(), "gap_min": gap}
        if extra:
            state.update(extra)
        with open(RUN_STATE_PATH, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=1)
    except Exception as e:
        print("  ! lite/run.json 저장 실패(무시하고 계속):", e)


# ── 급상승어 투자 관련 판정 (v2, 2026-09-23) ──
# 예전: 관련 기사 제목에 투자 단어가 '하나라도' 있으면 통과 → '두류공원(5천억 투입 돔구장)' 같은 오판.
# 지금: 세 가지 근거를 점수로 합쳐 3점 이상만 투자 관련으로 본다. 근거(why)는 기록에 남겨 화면에서 확인.
#   ① 네이버 뉴스 분류: 검색 상위 기사 중 경제면(sid=101) 비율 — 네이버의 기사 분류라 단어 목록보다 객관적
#   ② 상장 종목명 일치: listed_names.json (KRX 상장사 + 주요 해외 종목)
#   ③ 단어 가중치: 강한 투자 단어 +2, 약한 단어 +1, 투자 무관 맥락 -2 (단어별 1회, 합계 -4~+4)
INVEST_STRONG = ["특징주", "상한가", "하한가", "주가", "증시", "공시", "실적", "영업이익", "순이익", "목표가",
                 "시가총액", "시총", "상장", "유상증자", "무상증자", "코스피", "코스닥", "나스닥", "뉴욕증시",
                 "기준금리", "환율", "매출", "IPO", "공모주", "자사주", "ETF", "증권가", "애널리스트"]
INVEST_WEAK = ["투자", "수출", "관세", "금리", "반도체", "배터리", "2차전지", "인수", "합병", "M&A", "수주",
               "지분", "배당", "유가", "물가", "인플레", "부동산", "비트코인", "가상자산", "코인", "경제",
               "연준", "Fed", "채권", "달러", "무역", "원자재", "기업", "주주"]
INVEST_NEG = ["출마", "공천", "선거", "의원", "결혼", "이혼", "열애", "드라마", "예능", "시즌", "감독", "선수",
              "홈런", "우승", "득점", "콘서트", "앨범", "배우", "가수", "아이돌", "사망", "숨져", "태풍", "날씨",
              "고백", "신혼", "경찰", "검찰", "재판"]
INVEST_SCORE_MIN = 3
LISTED_PATH = "listed_names.json"
TREND_LOG_PATH = "trending_log.json"
TREND_LOG_DAYS = 14
_listed_cache = None

def load_listed_names():
    """상장사 이름 집합. 7일 지나면 KRX에서 새로 받아 파일 갱신(실패하면 기존 파일 그대로 사용)."""
    global _listed_cache
    if _listed_cache is not None:
        return _listed_cache
    data = {}
    try:
        with open(LISTED_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        pass
    try:
        age = (dt.date.today() - dt.date.fromisoformat(data.get("updated", "2000-01-01"))).days
    except Exception:
        age = 999
    if age >= 7:
        try:
            r = requests.get("https://kind.krx.co.kr/corpgeneral/corpList.do?method=download&searchType=13",
                             headers=HEADERS, timeout=20)
            t = r.content.decode("euc-kr", errors="replace")
            names = []
            for row in re.findall(r"<tr>(.*?)</tr>", t, re.S):
                tds = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
                if len(tds) >= 3:
                    n = html.unescape(re.sub(r"<[^>]+>", "", tds[0])).strip()
                    if n and "스팩" not in n:
                        names.append(n)
            if len(names) > 1500:          # 비정상 응답이면 덮어쓰지 않는다
                data["krx"] = sorted(set(names))
                data["updated"] = dt.date.today().isoformat()
                with open(LISTED_PATH, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
                print(f"  · 상장사 목록 갱신: {len(data['krx'])}개")
        except Exception as e:
            print("  ! 상장사 목록 갱신 실패(기존 파일 사용):", e)
    _listed_cache = set(n for n in (data.get("krx") or []) + (data.get("global") or []) if len(n) >= 2)
    return _listed_cache

def _listed_match(term):
    names = load_listed_names()
    t = term.strip()
    if t in names:
        return t
    for w in re.split(r"\s+", t):          # '삼성전자 주가' 처럼 단어 단위로
        if len(w) >= 3 and w in names:
            return w
    return ""

def naver_section_ratio(term):
    """네이버 뉴스 검색 상위 20건 중 경제면(sid=101) 비율. (경제건수, 분류확인건수, 제목들) 반환."""
    if not (NAVER_ID and NAVER_SECRET):
        return 0, 0, []
    attempts = [
        ("https://naverapihub.apigw.ntruss.com/search/v1/news",
         {"X-NCP-APIGW-API-KEY-ID": NAVER_ID, "X-NCP-APIGW-API-KEY": NAVER_SECRET}),
        ("https://openapi.naver.com/v1/search/news.json",
         {"X-Naver-Client-Id": NAVER_ID, "X-Naver-Client-Secret": NAVER_SECRET}),
    ]
    for url, h in attempts:
        try:
            r = requests.get(url, params={"query": term, "display": 20, "sort": "sim"}, headers=h, timeout=8)
            if r.status_code != 200:
                continue
            econ = known = 0
            titles = []
            for it in r.json().get("items", []):
                titles.append(strip_tags(it.get("title", "")))
                m = re.search(r"[?&]sid=(\d+)", it.get("link", ""))
                if m:
                    known += 1
                    if m.group(1) == "101":
                        econ += 1
            return econ, known, titles
        except Exception:
            continue
    return 0, 0, []

def judge_invest(term, google_titles):
    """점수·근거를 돌려준다: (투자관련 여부, 점수, 근거 목록)"""
    score, why = 0, []
    name = _listed_match(term)
    if name:
        score += 3; why.append(f"상장사 '{name}'")
    econ, known, ntitles = naver_section_ratio(term)
    if known >= 3:
        r = econ / known
        pts = 3 if r >= 0.5 else 2 if r >= 0.3 else 1 if r >= 0.15 else (-1 if econ == 0 else 0)
        score += pts; why.append(f"경제면 {econ}/{known}")
    hay = " ".join([term] + list(google_titles or []) + ntitles[:10]).lower()
    wp = 0
    hits = [w for w in INVEST_STRONG if w.lower() in hay]; wp += 2 * len(hits)
    weak = [w for w in INVEST_WEAK if w.lower() in hay]; wp += len(weak)
    neg = [w for w in INVEST_NEG if w.lower() in hay]; wp -= 2 * len(neg)
    wp = max(-4, min(4, wp))
    score += wp
    if hits or weak or neg:
        why.append("단어 " + ",".join(hits[:3] + weak[:2]) + ((" / 무관 " + ",".join(neg[:3])) if neg else "") + f" ({wp:+d})")
    ok = _trend_ok(term) and score >= INVEST_SCORE_MIN
    return ok, score, why

def fetch_signal_items():
    """시그널(signal.bz) 실시간 검색어 top10. 공식 API 아님(비공식, 문서 없음) — 네이버 실검 폐지 후
    이를 대신하는 서비스로 널리 쓰인다. 구글 트렌드(하루 1번 갱신되는 10개)와 달리 실시간으로 바뀌어서,
    수집이 하루 여러 번 도는 우리 구조에서 매번 다른 스냅샷을 잡을 수 있어 표본이 더 풍부하다."""
    try:
        r = requests.get("https://api.signal.bz/news/realtime",
                          headers={**HEADERS, "Referer": "https://www.signal.bz/"}, timeout=10)
        r.raise_for_status()
        d = r.json()
        out = []
        for x in d.get("top10") or []:
            t = strip_tags(str(x.get("keyword") or "")).strip()
            if t:
                out.append(t)
        return out
    except Exception as ex:
        print("  ! 시그널 실시간검색어 수집 실패:", ex)
        return []

def fetch_trending_items():
    """구글 트렌드 + 시그널(signal.bz) 실시간 검색어를 합쳐 [{term, traffic, news, invest, score, why, src}] 로 반환.
    두 소스 다 하루 10개 안팎이라 투자 관련은 드물지만, 소스를 늘리고 시그널은 실시간이라 표본이 늘어난다."""
    import xml.etree.ElementTree as ET
    url = "https://trends.google.com/trending/rss?geo=KR"
    ns = {"ht": "https://trends.google.com/trending/rss"}
    out, seen = [], set()
    try:
        r = requests.get(url, headers=HEADERS, timeout=12)
        r.raise_for_status()
        root = ET.fromstring(r.content)
        for it in root.iter("item"):
            t = strip_tags(it.findtext("title") or "").strip()
            if not t or t in seen:
                continue
            seen.add(t)
            news = [strip_tags(n.findtext("ht:news_item_title", default="", namespaces=ns))
                    for n in it.findall("ht:news_item", ns)]
            news = [x for x in news if x][:3]
            ok, score, why = judge_invest(t, news)
            out.append({"term": t,
                        "traffic": (it.findtext("ht:approx_traffic", default="", namespaces=ns) or "").strip(),
                        "news": news, "invest": ok, "score": score, "why": why, "src": "google"})
    except Exception as ex:
        print("  ! 구글 트렌드 수집 실패:", ex)
    for t in fetch_signal_items():
        if not t or t in seen:
            continue
        seen.add(t)
        ok, score, why = judge_invest(t, [])   # 시그널은 관련 기사 제목을 안 줘서 검색어 자체+단어 판정만
        out.append({"term": t, "traffic": "", "news": [], "invest": ok, "score": score, "why": why, "src": "signal"})
    return out

def fetch_trending(limit=5, items=None):
    """급상승어 중 '투자 관련'만 수집 키워드로 쓴다."""
    items = fetch_trending_items() if items is None else items
    return [x["term"] for x in items if x["invest"]][:limit]

def save_trending_log(items, now_kst):
    """급상승어를 매 수집마다 누적 기록(최근 14일). 화면의 '최근 급상승어'가 이 파일을 읽는다."""
    stamp = now_kst.strftime("%Y-%m-%d %H:%M")
    try:
        with open(TREND_LOG_PATH, "r", encoding="utf-8") as f:
            log = json.load(f)
        if not isinstance(log, dict) or not isinstance(log.get("terms"), dict):
            raise ValueError
    except Exception:
        log = {"terms": {}}
    terms = log["terms"]
    for x in items:
        e = terms.get(x["term"]) or {"first": stamp, "seen": 0, "hits": []}
        e["last"] = stamp
        e["seen"] = int(e.get("seen", 0)) + 1
        e["hits"] = (list(e.get("hits") or []) + [stamp])[-30:]
        e["traffic"] = x.get("traffic", "")
        e["invest"] = bool(x.get("invest"))      # 최신 판정(점수·근거와 함께)
        e["score"] = x.get("score", 0)
        e["why"] = x.get("why", [])
        e["src"] = x.get("src", e.get("src", ""))
        if x.get("news"):
            e["news"] = x["news"][:2]
        terms[x["term"]] = e
    cutoff = (now_kst - dt.timedelta(days=TREND_LOG_DAYS)).strftime("%Y-%m-%d %H:%M")
    log["terms"] = {k: v for k, v in terms.items() if (v.get("last") or "") >= cutoff}
    log["updated"] = stamp
    with open(TREND_LOG_PATH, "w", encoding="utf-8") as f:
        json.dump(log, f, ensure_ascii=False, indent=1)
    inv = sum(1 for v in log["terms"].values() if v.get("invest"))
    print(f"→ {TREND_LOG_PATH} 저장됨 (이번 {len(items)}개 · 누적 {len(log['terms'])}개, 투자 관련 {inv}개)")

def fetch_datalab(terms, days=14):
    """네이버 데이터랩 검색어 트렌드(일자별 상대지수 0~100)를 종목별로 조회해 dict 반환.
    terms: ["삼성전자","SK하이닉스",...]  →  {term: {"dates":[...], "ratios":[...]}}"""
    if not (NAVER_ID and NAVER_SECRET) or not terms:
        return {}
    import datetime as _dt
    end = _dt.date.today()
    start = end - _dt.timedelta(days=days)
    # 데이터랩은 그룹 최대 5개 → 5개씩 끊어서 호출
    # HUB 방식만 사용(뉴스 검색과 동일 인증). 구형 폴백은 헷갈리는 401을 유발해 제거.
    urls = [
        ("https://naverapihub.apigw.ntruss.com/search-trend/v1/search",
         {"X-NCP-APIGW-API-KEY-ID": NAVER_ID, "X-NCP-APIGW-API-KEY": NAVER_SECRET,
          "Content-Type": "application/json"}),
    ]
    out = {}
    for i in range(0, len(terms), 5):
        chunk = terms[i:i+5]
        body = {
            "startDate": start.strftime("%Y-%m-%d"),
            "endDate": end.strftime("%Y-%m-%d"),
            "timeUnit": "date",
            "keywordGroups": [{"groupName": t, "keywords": [t]} for t in chunk],
        }
        ok = False
        for url, h in urls:
            try:
                r = requests.post(url, headers=h, data=json.dumps(body, ensure_ascii=False).encode("utf-8"), timeout=12)
                if r.status_code == 200:
                    for res in r.json().get("results", []):
                        name = res.get("title", "")
                        data = res.get("data", [])
                        out[name] = {
                            "dates": [d.get("period") for d in data],
                            "ratios": [d.get("ratio") for d in data],
                        }
                    ok = True
                    break
                else:
                    last = (url, r.status_code, r.text[:160])
            except Exception as e:
                last = (url, "예외", str(e))
        if not ok:
            print("  ! 데이터랩 실패:", chunk, "| 상태:", last[1])
            print("    응답:", last[2])
            print("    >> 해결: console.ncloud.com → NAVER API HUB → Application [수정] → '검색어 트렌드(Search Trend)' 체크")
            print("    (뉴스 검색은 되는데 트렌드만 401/429면, 이 API 선택이 누락된 것입니다)")
    return out

# ──────────────────────────────────────────────────────────────
# 거래대금·거래량 급증 (2026-09-23 추가)
# 네이버가 2026-09 사이트를 새로 만들면서 예전 '인기 검색 종목' 페이지(lastsearch2)는 없어지고
# 자바스크립트로 그리는 새 화면이 됐다(단순 크롤링 불가). 대신 그 화면이 쓰는 공개 JSON API를
# 찾았다: 인증·가입 없이 국내 전 종목(코스피+코스닥, 2026-09-23 확인 2,872종목)의 실시간
# 가격·거래량·거래대금·"전일 대비 거래량 증가율(quantDiffRate)"을 한 번의 요청으로 준다.
# 이건 '검색으로 뜬 것'이 아니라 '실제 돈이 몰린 것'이라 투자 신호로 더 직접적이다(달님 시스템
# 원칙: 말/뉴스와 돈의 행동을 항상 비교). 비공식 API라 언제든 바뀔 수 있음 — 실패해도 전체 수집은
# 계속되게(try/except) 해뒀다.
NAVER_STOCK_API = "https://stock.naver.com/api/domestic/market/stock/default"
VOLUME_SURGE_MIN_AMOUNT = 3_000_000_000   # 거래대금 30억 미만은 잡주 잡음으로 보고 제외
VOLUME_SURGE_TOP_N = 12

def fetch_volume_surge():
    """전 종목 실시간 시세에서 거래대금 상위·거래량 급증 상위를 뽑아 반환.
    반환: {"updated":..., "byAmount":[...], "bySurge":[...]}  (실패 시 None)"""
    try:
        r = requests.get(NAVER_STOCK_API, params={"page": 1, "pageSize": 3000},
                          headers={**HEADERS, "Referer": "https://stock.naver.com/"}, timeout=20)
        r.raise_for_status()
        rows = r.json()
        if not isinstance(rows, list) or len(rows) < 500:   # 비정상 응답(개편 등) 방어
            raise ValueError(f"응답 종목 수 이상함: {len(rows) if isinstance(rows,list) else type(rows)}")
    except Exception as ex:
        print("  ! 거래대금/거래량 급증 수집 실패:", ex)
        return None

    def f(x, k):
        try:
            return float(x.get(k) or 0)
        except (TypeError, ValueError):
            return 0.0

    def item(x):
        return {"name": x.get("itemname", ""), "code": x.get("itemcode", ""),
                "price": int(f(x, "nowPrice")), "changeRate": round(f(x, "prevChangeRate"), 2),
                "amount": int(f(x, "tradeAmount")), "surgeRate": round(f(x, "quantDiffRate"), 1),
                "turnoverRate": round(f(x, "tradeAmount") / f(x, "marketSum") * 100, 1) if f(x, "marketSum") > 0 else None}

    stocks = [x for x in rows if x.get("type") == "ST" and f(x, "tradeAmount") >= VOLUME_SURGE_MIN_AMOUNT]
    by_amount = sorted(stocks, key=lambda x: f(x, "tradeAmount"), reverse=True)[:VOLUME_SURGE_TOP_N]
    by_surge = sorted(stocks, key=lambda x: f(x, "quantDiffRate"), reverse=True)[:VOLUME_SURGE_TOP_N]
    # 거래대금 기준: 순수 거래대금 액수는 삼성전자·SK하이닉스 등 대형주가 매번 상위를 차지해 '급증'을
    # 못 보여준다. 그래서 거래대금을 시가총액으로 나눈 회전율(오늘 하루 시총 대비 얼마나 거래됐는지)로
    # 줄을 세운다 — 몸집 대비 이례적으로 돈이 몰린 종목을 찾는 지표(거래량 대신 '금액' 기준 급증).
    turnover_pool = [x for x in stocks if f(x, "marketSum") > 0]
    by_turnover = sorted(turnover_pool, key=lambda x: f(x, "tradeAmount") / f(x, "marketSum"), reverse=True)[:VOLUME_SURGE_TOP_N]
    return {"updated": dt.datetime.utcnow().strftime("%Y-%m-%d %H:%M"),
            "byAmount": [item(x) for x in by_amount], "bySurge": [item(x) for x in by_surge],
            "byTurnover": [item(x) for x in by_turnover]}

def load_keywords() -> list:
    try:
        with open("keywords.json", "r", encoding="utf-8") as f:
            kw = json.load(f)
            if isinstance(kw, list) and kw:
                return kw
    except Exception:
        pass
    return DEFAULT_KEYWORDS


# ──────────────────────────────────────────────────────────────
# 수집기
# ──────────────────────────────────────────────────────────────
def fetch_naver(keyword: str) -> list:
    """네이버 검색 API - 뉴스"""
    if not (NAVER_ID and NAVER_SECRET):
        return []
    params = {"query": keyword, "display": NAVER_PER_KW, "sort": "date"}
    # 두 가지 인증 방식을 순서대로 시도 (구형 오픈API / 신형 API HUB)
    attempts = [
        # 신형 NAVER API HUB (2026 이관, 지금 발급 키는 대부분 이것)
        ("https://naverapihub.apigw.ntruss.com/search/v1/news",
         {"X-NCP-APIGW-API-KEY-ID": NAVER_ID, "X-NCP-APIGW-API-KEY": NAVER_SECRET}),
        # 구형 개발자센터 (예전 키를 위한 폴백)
        ("https://openapi.naver.com/v1/search/news.json",
         {"X-Naver-Client-Id": NAVER_ID, "X-Naver-Client-Secret": NAVER_SECRET}),
    ]
    last = None
    for url, h in attempts:
        try:
            r = requests.get(url, params=params, headers=h, timeout=10)
            if r.status_code == 200:
                items = r.json().get("items", [])
                out = []
                for it in items:
                    out.append({
                        "src": "naver", "kw": keyword, "trans": False,
                        "title": strip_tags(it.get("title", "")),
                        "raw_summary": strip_tags(it.get("description", "")),
                        "url": it.get("originallink") or it.get("link", ""),
                        "pub": it.get("pubDate", ""),
                    })
                return out
            last = (url, r.status_code, r.text[:180])
        except Exception as e:
            last = (url, "예외", str(e))
    if last:
        print("  ! naver 실패:", keyword, "| 상태:", last[1], "| 응답:", last[2])
        print("    (키 이름이 Client ID/Secret 인지, API HUB에서 '뉴스' 검색이 활성인지 확인하세요. 구글 RSS 수집은 계속됩니다)")
    return []



def fetch_google_rss(keyword: str, lang="ko", region="KR", foreign=False) -> list:
    """구글 뉴스 RSS. 한국어/영어 로케일 지원."""
    if lang == "ko":
        ceid, hl, gl, q = "KR:ko", "ko", "KR", keyword
    else:
        ceid, hl, gl, q = "US:en", "en-US", "US", keyword
    q_enc = requests.utils.quote(q)
    url = f"https://news.google.com/rss/search?q={q_enc}&hl={hl}&gl={gl}&ceid={ceid}"
    limit = FOREIGN_PER_KW if foreign else GOOGLE_PER_KW
    try:
        feed = feedparser.parse(url)
    except Exception as e:
        print("  ! google rss 실패:", keyword, e)
        return []
    out = []
    for e in feed.entries[:limit]:
        out.append({
            "src": "foreign" if foreign else "google",
            "kw": keyword, "trans": bool(foreign),
            "title": strip_tags(getattr(e, "title", "")),
            "raw_summary": strip_tags(getattr(e, "summary", "")),
            "url": getattr(e, "link", ""),
            "pub": getattr(e, "published", ""),
            "origin": (getattr(e, "source", {}) or {}).get("title", "외신") if foreign else "",
        })
    return out


def fetch_ai_foreign() -> list:
    """해외 AI 뉴스 고정 소스 수집.

    구조 원칙은 기존 수집과 같다 — 한 소스가 403/타임아웃으로 죽어도 나머지는 계속 긁는다.
    결과는 기존 foreign 기사와 똑같은 모양(src='foreign', trans=True)으로 돌려주므로
    중복 제거(dedupe)·중요도 태깅·본문 추출을 그대로 거친다(새 규칙을 만들지 않는다).
    """
    out = []
    got_by_source = {}
    for s in AI_SOURCES:
        if s.get("fallback_of") and got_by_source.get(s["fallback_of"]):
            print(f"  · 해외 AI [{s['name']}] 건너뜀 — {s['fallback_of']} 가 이미 수집됨")
            continue
        try:
            feed = feedparser.parse(s["url"], agent=HEADERS["User-Agent"])
            got = 0
            for e in feed.entries[:AI_PER_SOURCE]:
                title = strip_tags(getattr(e, "title", ""))
                link = getattr(e, "link", "")
                if not title or not link:
                    continue
                # 구글 뉴스는 feed '안에' 원래 매체명을 넣어 준다 → origin 으로 쓴다.
                src_name = strip_tags((getattr(e, "source", {}) or {}).get("title", ""))
                out.append({
                    "src": "foreign", "kw": AI_KEYWORD, "trans": True,
                    "title": title,
                    "raw_summary": strip_tags(getattr(e, "summary", "")),
                    "url": link,
                    "pub": getattr(e, "published", "") or getattr(e, "updated", ""),
                    "origin": s["origin"] or src_name or "해외",
                    "ai": True,
                })
                got += 1
            got_by_source[s["name"]] = got
            print(f"  · 해외 AI [{s['name']}] {got}건")
        except Exception as e:
            # 한 소스의 실패로 수집 전체가 멈추지 않게 (TechCrunch 403 등)
            print(f"  ! 해외 AI [{s['name']}] 실패: {type(e).__name__}: {e}")
    return out


def naver_search_one(title: str):
    """제목으로 네이버 뉴스를 찾아 (언론사 원문주소, 네이버가 준 제목) 을 돌려준다.

    구글 뉴스 RSS 링크(news.google.com/rss/articles/...)는 본문이 없는 안내 페이지다.
    2026-08-30 에 구글의 주소 해석 방식(batchexecute)을 세 가지로 시험했으나 모두
    거부당했다(응답 코드 3). 그래서 '같은 기사를 네이버에서 찾는' 방식으로 바꿨다.
    네이버는 본문 추출 성공률이 92% 라 찾기만 하면 본문이 확보된다.
    """
    if not (NAVER_ID and NAVER_SECRET) or not title:
        return None, None
    q = re.sub(r"\s+-\s+[^-]{1,24}$", "", title)       # 끝의 ' - 언론사' 떼기
    q = re.sub(r"\[[^\]]*\]", " ", q).strip()          # [속보] 같은 머리표 떼기
    if len(q) < 6:
        return None, None
    params = {"query": q[:100], "display": 5, "sort": "sim"}
    attempts = [
        ("https://naverapihub.apigw.ntruss.com/search/v1/news",
         {"X-NCP-APIGW-API-KEY-ID": NAVER_ID, "X-NCP-APIGW-API-KEY": NAVER_SECRET}),
        ("https://openapi.naver.com/v1/search/news.json",
         {"X-Naver-Client-Id": NAVER_ID, "X-Naver-Client-Secret": NAVER_SECRET}),
    ]
    want = norm_title(q)
    for url, h in attempts:
        try:
            r = requests.get(url, params=params, headers=h, timeout=8)
            if r.status_code != 200:
                continue
            for it in r.json().get("items", []):
                cand = strip_tags(it.get("title", ""))
                # 제목이 충분히 같아야 같은 기사로 본다 (엉뚱한 기사 붙는 것 방지)
                if difflib.SequenceMatcher(None, want, norm_title(cand)).ratio() >= 0.78:
                    link = it.get("originallink") or it.get("link", "")
                    if link and "news.google.com" not in link:
                        return link, cand
            return None, None
        except Exception:
            continue
    return None, None


def extract_body(url: str):
    """원문 페이지에서 본문 추출. (본문, 실제주소) 를 돌려준다.
    requests 타임아웃(8초)만 사용 → 무한대기 방지."""
    if not url:
        return "", url
    try:
        r = requests.get(url, headers=HEADERS, timeout=8)
        body = trafilatura.extract(
            r.text or "", include_comments=False, include_tables=False, favor_recall=True
        )
        if body and len(body) >= MIN_BODY_LEN:
            return body.strip(), url
    except Exception:
        pass
    return "", url


def dedupe(items: list) -> list:
    """제목 유사도로 같은 뉴스 묶기. dupes = 묶인 언론사 수."""
    kept = []
    for it in items:
        nt = norm_title(it["title"])
        matched = None
        for k in kept:
            if difflib.SequenceMatcher(None, nt, k["_nt"]).ratio() >= 0.72:
                matched = k
                break
        if matched:
            matched["dupes"] += 1
            # 같은 기사가 네이버에도 있으면 네이버 쪽으로 갈아탄다.
            # 구글 링크는 본문 추출이 거의 안 되므로(실측 1.3%), 먼저 들어왔다는
            # 이유만으로 구글판을 남기면 본문 있는 네이버판을 통째로 버리게 된다.
            if it.get("src") == "naver" and matched.get("src") != "naver":
                keep_dupes, keep_nt = matched["dupes"], matched["_nt"]
                matched.clear()
                matched.update(it)
                matched["dupes"] = keep_dupes
                matched["_nt"] = keep_nt
            continue
        it["_nt"] = nt
        it["dupes"] = 1
        kept.append(it)
    for k in kept:
        k.pop("_nt", None)
    return kept


# ──────────────────────────────────────────────────────────────
# 중요도 태깅 (AI 없이 키워드 매칭 — 무료·즉시)
#   red   : 속보/긴급/단독  또는  제목에 '핵심 고정 키워드'가 있음
#   orange: 제목에 '관심 키워드(핵심+급상승)'가 있음
#   gray  : 그 외
#   ※ 요약·번역은 하지 않습니다. 사이트에서 [요약]/[번역] 버튼으로 필요할 때만.
# ──────────────────────────────────────────────────────────────
_BREAK_PAT = re.compile(r"\[속보\]|\[긴급\]|\[단독\]|속보:|긴급:")

def tag_importance(item, watch, core):
    """제목의 키워드 포함 여부로 중요도(sig)·이유(reason)·대표키워드(matched)를 즉시 계산."""
    title = item.get("title", "") or ""
    breaking   = bool(_BREAK_PAT.search(title))
    core_hits  = [k for k in (core  or []) if k and k in title]
    watch_hits = [k for k in (watch or []) if k and k in title]
    if breaking or core_hits:
        sig = "red"
        reason = ("핵심 키워드: " + ", ".join(core_hits[:2])) if core_hits else "속보/긴급"
    elif watch_hits:
        sig, reason = "orange", "관심 키워드: " + watch_hits[0]
    else:
        sig, reason = "gray", ""
    matched = core_hits[0] if core_hits else (watch_hits[0] if watch_hits else item.get("kw", ""))
    return sig, reason, matched


# ──────────────────────────────────────────────────────────────

# 용어집 품질 필터: 일반어/시사어는 버리고 전문용어만 통과
GLOSS_BLOCK = set("""
단독 동맹 세수 압박 회동 급등 급락 기대 협력 논의 추진 전략 개발 계약 실적 목표 확대 축소
반등 하락 상승 강세 약세 전망 성장 투자 지원 정책 규제 발표 예정 계획 검토 우려 호재 악재
현안 이슈 관련 최대 최고 최저 신설 조성 유치 수혜 부담 완화 강화 도입 시행 결정 방침 입장
""".split())

def is_specialized(term: str) -> bool:
    t = (term or "").strip()
    if not t:
        return False
    if t in GLOSS_BLOCK:
        return False
    # 한 글자/두 글자 한글 일반어는 대개 전문용어 아님 (약어 영문은 허용)
    if re.fullmatch(r"[가-힣]{1,2}", t):
        return False
    # 순수 숫자/조사 섞인 잡토큰 제외
    if re.fullmatch(r"[0-9%\s]+", t):
        return False
    # 통과: 영문/숫자 포함 약어(HBM, EUV, CXL), 또는 3글자 이상 한글 전문어
    return True


# 용어집 누적 병합
# ──────────────────────────────────────────────────────────────
def load_glossary():
    try:
        with open("glossary.json", "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def ntfy_push(title, message, url="", tags="", priority="default", actions=""):
    """ntfy로 폰 푸시. NTFY_TOPIC 없으면 조용히 건너뜀.
    ※ 제목·버튼을 HTTP 헤더가 아니라 JSON 본문(UTF-8)으로 전송 → 한글 제목/버튼도 정상(latin-1 오류 해결)."""
    if not NTFY_TOPIC:
        return False
    # ntfy JSON은 우선순위를 정수(1~5)로 받음
    pmap = {"max": 5, "urgent": 5, "high": 4, "default": 3, "low": 2, "min": 1}
    payload = {
        "topic": NTFY_TOPIC,
        "title": title,
        "message": message,
        "priority": pmap.get(str(priority).lower(), 3),
    }
    if tags:
        payload["tags"] = [t.strip() for t in str(tags).split(",") if t.strip()]
    if url:
        payload["click"] = url                     # 알림 본문 탭 = 이 URL
    if actions:                                    # "view, 라벨, URL; view, 라벨2, URL2" → JSON 배열
        acts = []
        for part in str(actions).split(";"):
            bits = [b.strip() for b in part.split(",", 2)]
            if len(bits) >= 3 and bits[2]:
                acts.append({"action": bits[0], "label": bits[1], "url": bits[2]})
        if acts:
            payload["actions"] = acts
    try:
        r = requests.post(
            NTFY_SERVER,                            # JSON 발행은 토픽 없는 루트 URL로 POST
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8"},
            timeout=10,
        )
        return r.status_code < 300
    except Exception as e:
        print("  ! ntfy 푸시 실패:", e)
        return False

def save_glossary(gl):
    with open("glossary.json", "w", encoding="utf-8") as f:
        json.dump(gl, f, ensure_ascii=False, indent=2)


# ──────────────────────────────────────────────────────────────
# 메인
# ──────────────────────────────────────────────────────────────
def main():
    at_utc = dt.datetime.now(dt.timezone.utc)      # 이번 실행 시작 시각(지연 계산 기준)
    prev_run = read_prev_run()
    gap_min = run_gap_minutes(prev_run, at_utc)
    if gap_min is not None and gap_min >= DELAY_NOTICE_MIN:
        print(f"::notice::앞선 수집이 {fmt_minutes(gap_min)} 전 — 예약 실행이 그만큼 밀렸습니다")
    elif gap_min is not None:
        print(f"· 앞선 수집 {fmt_minutes(gap_min)} 전")
    core = load_keywords()
    trend_items = fetch_trending_items()
    trending = fetch_trending(TREND_ADD_COUNT, trend_items)
    # 핵심 고정 + 급상승 자동 추가 (중복 제거, 순서 유지)
    keywords = list(dict.fromkeys(core + trending))
    print("핵심 키워드:", core)
    if trend_items:
        print("급상승어 판정(구글+시그널, 3점 이상 = 투자 관련):")
        for x in trend_items:
            print(f"   {'✔' if x['invest'] else '·'} [{x.get('src','?')}] {x['term']} {x['score']:+d}점  {' | '.join(x['why'])}")
    if trending:
        print("🔥 급상승(투자 관련) 자동 추가:", trending)
    else:
        print("(투자 관련 급상승 키워드 없음 — 핵심만 수집)")
    try:
        if trend_items:
            save_trending_log(trend_items, dt.datetime.utcnow() + dt.timedelta(hours=9))
    except Exception as e:
        print("  ! trending_log 저장 건너뜀:", e)
    print("이번 수집 키워드:", keywords)

    # 해외 AI 뉴스 (고정 소스) — 국내 키워드와 별개로 항상 함께 긁는다
    print("· 해외 AI 뉴스(고정 소스) 수집")
    ai_raw = fetch_ai_foreign()
    print(f"해외 AI 원본 {len(ai_raw)}건")

    raw = []
    for kw in keywords:
        print("· 수집:", kw)
        raw += fetch_naver(kw)
        raw += fetch_google_rss(kw, lang="ko")
        raw += fetch_google_rss(kw, lang="en", foreign=True)
        time.sleep(0.3)

    print(f"수집 원본 {len(raw)}건 + 해외 AI {len(ai_raw)}건 → 중복 제거 중")
    # 중복 제거는 두 묶음을 한 번에 한다 — 같은 사건이 국내 기사와 겹치면 기존 규칙대로 한 건으로 묶인다.
    merged = dedupe(raw + ai_raw)
    ai_kept = [it for it in merged if it.get("ai")]
    # 순서는 기존과 같게(국내 먼저) 두고, 폭주 방지 상한(250)도 국내 뉴스에만 건다.
    # 해외 AI 는 뒤에 붙여 상한에 잘리지 않게 한다 → 알림·화면의 앞자리는 그대로 국내 뉴스가 지킨다.
    items = [it for it in merged if not it.get("ai")][:250]
    if ai_raw:
        print(f"  · 해외 AI {len(ai_kept)}건이 중복 제거 후 남음")
    items += ai_kept
    print(f"고유 뉴스 {len(items)}건 → 본문 추출 + 중요도 태깅(AI 미사용)")

    glossary = load_glossary()
    now = dt.datetime.utcnow() + dt.timedelta(hours=9)  # KST 고정(Actions는 UTC)
    out_news = []

    # 본문 추출: 병렬(타임아웃 8초) → 느린 URL이 전체를 막지 않음
    from concurrent.futures import ThreadPoolExecutor
    total = len(items)
    print(f"[1/2] 본문 추출(병렬) 0/{total} …", flush=True)
    bodies = [""]*total
    reals = [""]*total
    done = 0
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(extract_body, it["url"]): idx for idx, it in enumerate(items)}
        from concurrent.futures import as_completed
        for fut in as_completed(futs):
            idx = futs[fut]
            try:
                bodies[idx], reals[idx] = fut.result()
            except Exception:
                bodies[idx], reals[idx] = "", ""
            done += 1
            if done % 10 == 0 or done == total:
                print(f"[1/2] 본문 추출 {done}/{total} ({round(done/total*100)}%)", flush=True)
    for it, b, real in zip(items, bodies, reals):
        it["body"] = b
        if real and real != it.get("url"):
            it["url"] = real

    # ── 2차: 구글 링크라 본문을 못 얻은 기사는 네이버에서 같은 기사를 찾아 채운다 ──
    _g = [x for x in items if x.get("src") == "google"]
    before = len([x for x in _g if len(x.get("body") or "") >= MIN_BODY_LEN])
    need = [x for x in _g
            if len(x.get("body") or "") < MIN_BODY_LEN
            and "news.google.com" in (x.get("url") or "")][:GOOGLE_FIX_MAX]

    def _refill(it):
        try:
            link, _t = naver_search_one(it.get("title", ""))
            if not link:
                return
            body, _r = extract_body(link)
            if len(body) >= MIN_BODY_LEN:
                it["body"] = body
                it["url"] = link          # '원문 열기' 도 구글 안내페이지 대신 진짜 기사로
        except Exception:
            pass

    if need:
        print(f"[1.5/2] 구글 기사 {len(need)}건을 네이버에서 다시 찾는 중…", flush=True)
        with ThreadPoolExecutor(max_workers=4) as ex2:
            list(ex2.map(_refill, need))

    after = len([x for x in _g if len(x.get("body") or "") >= MIN_BODY_LEN])
    print(f"  · 구글 본문 확보 {after}/{len(_g)}건 (네이버 재검색으로 +{after-before}건)", flush=True)

    # 중요도 태깅: AI 없이 키워드 매칭으로 즉시 판정 (요약·번역은 앱에서 수동)
    print(f"[2/2] 중요도 태깅(키워드 매칭) · 총 {len(items)}건 — AI 미사용(무료)", flush=True)

    for i, it in enumerate(items, 1):
        sig, reason, matched = tag_importance(it, keywords, CORE_KEYWORDS)
        out_news.append({
            "id": i,
            "date": (it.get("pub") or ""),   # 발행시각 원문 보존(파싱은 프론트에서)
            "src": it["src"],
            "origin": it.get("origin", ""),
            "kw": matched or it.get("kw", ""),
            "trans": it.get("trans", False),
            "title": it["title"],            # 번역 안 함(외신 원문 유지) → 앱에서 [번역] 버튼으로
            "orig_title": it["title"],
            "summary": "",                   # 자동요약 제거 → 앱에서 [요약] 버튼으로 필요할 때만
            "body": it["body"] or it.get("raw_summary", ""),
            "sig": sig,
            "reason": reason,
            "dupes": it.get("dupes", 1),
            "url": it["url"],
            "read": False, "scrap": False, "breaking": "속보" in it["title"],
            "collected_at": now.strftime("%Y-%m-%d %H:%M"),
        })

    # ── 날짜별 저장 + 중복(같은 url) skip ──
    today = now.strftime("%Y-%m-%d")
    os.makedirs("archive", exist_ok=True)
    arch_path = os.path.join("archive", today + ".json")
    try:
        with open(arch_path, "r", encoding="utf-8") as f:
            existing = json.load(f)
    except Exception:
        existing = []
    seen = set(x.get("url") for x in existing if x.get("url"))
    added = 0
    new_added = []
    for n in out_news:
        if n.get("url") and n["url"] in seen:
            continue
        existing.append(n); seen.add(n.get("url")); added += 1; new_added.append(n)
    # id 재부여
    for i, x in enumerate(existing, 1):
        x["id"] = i

    with open(arch_path, "w", encoding="utf-8") as f:
        json.dump(existing, f, ensure_ascii=False, indent=2)
    # 메인(news.json) = 오늘 것 전체
    with open("news.json", "w", encoding="utf-8") as f:
        json.dump(existing, f, ensure_ascii=False, indent=2)

    # ── 앱이 빨리 켜지도록 '가벼운 목록' 과 '본문' 을 따로 저장 ──
    #    news.json 은 2.3MB 인데 그중 71% 가 본문이다. 목록 화면에는 본문이 필요 없다.
    #    lite/날짜.json  : 본문 뺀 목록 (앱이 켤 때 받는다)
    #    bodies/날짜.json: {원문주소: 본문} (기사를 열 때만 받는다)
    #    news.json / archive 는 그대로 둔다 → 예전 버전 앱도 계속 돌아간다.
    try:
        os.makedirs("lite", exist_ok=True)
        os.makedirs("bodies", exist_ok=True)
        lite = [{k: v for k, v in x.items() if k != "body"} for x in existing]
        with open(os.path.join("lite", today + ".json"), "w", encoding="utf-8") as f:
            json.dump(lite, f, ensure_ascii=False, separators=(",", ":"))
        bodies = {}
        for x in existing:
            u, b = x.get("url"), x.get("body")
            if u and b:
                bodies[u] = b
        with open(os.path.join("bodies", today + ".json"), "w", encoding="utf-8") as f:
            json.dump(bodies, f, ensure_ascii=False, separators=(",", ":"))
        _full = os.path.getsize("news.json")
        _lt = os.path.getsize(os.path.join("lite", today + ".json"))
        print(f"  · 가벼운 목록 저장: {_lt/1048576:.2f}MB (원본 {_full/1048576:.2f}MB) · 본문 {len(bodies)}건 분리", flush=True)
    except Exception as e:
        print("  ! lite/bodies 저장 실패(무시하고 계속):", e, flush=True)

    # 이번 실행 시각을 남긴다 → 다음 실행이 "얼마나 밀렸는지" 알 수 있게 (지연 표시용)
    save_run_state(at_utc, gap_min, {"new_items": added, "ai_items": len(ai_kept)})
    # ── 네이버 데이터랩: 종목 검색어 트렌드 → trends.json ──
    try:
        # 검색 관심(데이터랩): 대중이 많이 찾는 경제·투자 키워드 (별도 파일)
        trend_terms = []
        try:
            with open("datalab_terms.json","r",encoding="utf-8") as f:
                dj=json.load(f)
                if isinstance(dj,list): trend_terms=dj
        except Exception:
            trend_terms = ["삼성전자","SK하이닉스","엔비디아","반도체","2차전지","전기차","코스피","환율","금리","비트코인","테슬라","AI"]
        trend_terms = trend_terms[:20]  # 데이터랩 쿼터 배려
        dl = fetch_datalab(trend_terms, days=14)
        if dl:
            # 최근 검색량(마지막 며칠 평균) 기준으로 순위 매기기
            def recent_score(v):
                r = [x for x in (v.get("ratios") or []) if isinstance(x,(int,float))]
                return sum(r[-3:])/max(1,len(r[-3:])) if r else 0
            ranked = sorted(dl.items(), key=lambda kv: recent_score(kv[1]), reverse=True)
            ordered = {}
            for rank,(name,v) in enumerate(ranked, 1):
                v["rank"] = rank
                v["score"] = round(recent_score(v),1)
                ordered[name] = v
            with open("trends.json", "w", encoding="utf-8") as f:
                json.dump({"updated": now.strftime("%Y-%m-%d %H:%M"), "data": ordered,
                           "order": [n for n,_ in ranked]}, f, ensure_ascii=False, indent=2)
            top5 = ", ".join(n for n,_ in ranked[:5])
            print(f"→ trends.json 저장됨 (대중 관심 {len(dl)}개, 인기순: {top5} …)")
    except Exception as e:
        print("  ! trends.json 저장 건너뜀:", e)

    # ── 거래대금 상위·거래량 급증 종목 → volume_surge.json ──
    try:
        vs = fetch_volume_surge()
        if vs:
            with open("volume_surge.json", "w", encoding="utf-8") as f:
                json.dump(vs, f, ensure_ascii=False, indent=1)
            top_amt = ", ".join(x["name"] for x in vs["byAmount"][:3])
            top_srg = ", ".join(x["name"] for x in vs["bySurge"][:3])
            top_to = ", ".join(x["name"] for x in vs["byTurnover"][:3])
            print(f"→ volume_surge.json 저장됨 (거래대금 상위: {top_amt} … / 거래량 급증: {top_srg} … / 거래대금 급증: {top_to} …)")
    except Exception as e:
        print("  ! volume_surge.json 저장 건너뜀:", e)

    save_glossary(glossary)

    reds = sum(1 for n in existing if n["sig"] == "red")
    print(f"\n완료 · 새로 {added}건 추가 · 오늘 누적 {len(existing)}건 (중요 {reds}건) · 용어집 {len(glossary)}개")
    print(f"→ news.json / {arch_path} / glossary.json 저장됨")

    # ── 폰 푸시(ntfy) ──
    if NTFY_TOPIC and new_added:
        reds_new = [n for n in new_added if n.get("sig") == "red"]
        # (1) 진짜 속보만 개별 푸시: 제목에 속보/긴급 표시가 있는 red만 (도배 방지)
        import re as _re2
        _pat = _re2.compile(r"\[속보\]|\[긴급\]|\[단독\]|속보:|긴급:")
        breaking_new = [n for n in new_added
                        if n.get("breaking") or _pat.search((n.get("orig_title","")+n.get("title","")))]
        for n in breaking_new[:5]:
            body = n.get("summary") or n.get("title","")
            art_url = n.get("url","")
            # 알림 버튼: [원문 기사] [뉴스레이더]
            acts = []
            if art_url:
                acts.append("view, 원문 기사, %s" % art_url)
            acts.append("view, 뉴스레이더, %s" % SITE_URL)
            ntfy_push("🚨 속보 · " + (n.get("kw") or "뉴스레이더"),
                      n.get("title","") + "\n" + body,
                      url=art_url or SITE_URL, tags="rotating_light", priority="high",
                      actions="; ".join(acts))
        # (2) 수집 완료 알림: 새 뉴스 있을 때만, 매 회차 1건 (확실히 도착)
        hhmm = now.strftime("%H:%M")
        titles = [("🔴 " if n.get("sig")=="red" else "· ") + n.get("title","") + (("\n" + n["url"]) if n.get("url") else "") for n in new_added[:6]]
        more = ("\n…외 %d건" % (len(new_added)-6)) if len(new_added) > 6 else ""
        title = f"✅ 수집 완료 {hhmm} · 새 뉴스 {len(new_added)}건"
        if reds_new:
            title += f" (🔴 중요 {len(reds_new)})"
        body = "\n".join(titles) + more
        if gap_min is not None and gap_min >= DELAY_NOTICE_MIN:
            # 예약이 밀려 늦게 돈 사실을 알림에서 바로 보이게 (예전엔 로그에만 남았다)
            body = f"⏱ 앞선 수집 {fmt_minutes(gap_min)} 전 — 그동안 예약 실행이 밀렸습니다\n" + body
        ntfy_push(title, body, url=SITE_URL, tags="white_check_mark", priority="default")
        print(f"→ ntfy 푸시: 속보 {min(len(breaking_new),5)}건 + 완료알림 1건 (채널 {NTFY_TOPIC})")
    elif not NTFY_TOPIC:
        print("  · ntfy 푸시 건너뜀 (NTFY_TOPIC 미설정)")


if __name__ == "__main__":
    main()
