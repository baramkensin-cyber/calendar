# -*- coding: utf-8 -*-
"""
SOL기술사업부 엔지니어 일정 → 우리 팀원 일정만 골라 매일 아침 메일 발송
- 그룹웨어(gwa.youngwoo.co.kr)에 로그인해 공유일정 API에서 일정을 가져옴
- 팀원만 필터 → 그룹웨어 웹메일로 발송
- 일정표 페이지용 data.json 을 매일 갱신 (index.html 이 읽음)
- 주말/한국 공휴일은 메일만 건너뜀 (수동 실행 시 FORCE_SEND=true 로 강제 발송 가능)

필요한 GitHub Secrets: GW_ID(그룹웨어 아이디), GW_PW(그룹웨어 비밀번호)
"""
import datetime as dt
import html
import json
import os
import sys
from zoneinfo import ZoneInfo

import holidays
from playwright.sync_api import sync_playwright

KST = ZoneInfo("Asia/Seoul")
BASE = "http://gwa.youngwoo.co.kr"
MCAL_SEQ = "647"  # SOL기술사업부 엔지니어 일정
TEAM = ["권민주", "이희찬", "백창렬", "이수재", "이윤재", "황현석"]
MAIL_TO = os.environ.get("MAIL_TO", "pshiphop@etechsystem.co.kr")
# 여러 명은 쉼표(,)로 구분
MAIL_TO_LIST = [a.strip() for a in MAIL_TO.replace(";", ",").split(",") if a.strip()]
DAYS_AHEAD = 7
DOW = "월화수목금토일"

FORCE = os.environ.get("FORCE_SEND", "").lower() == "true"
DRY = os.environ.get("DRY_RUN", "").lower() == "true"
SHOTS = "shots"


def log(msg):
    print(msg, flush=True)


def shot(page, name):
    try:
        os.makedirs(SHOTS, exist_ok=True)
        page.screenshot(path=f"{SHOTS}/{name}.png", full_page=True)
    except Exception:
        pass


def parse_dt(s):
    # 그룹웨어는 한국 시간을 "...Z" 형식으로 내려줌 → 표기 그대로 사용
    return dt.datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S")


def split_title(title):
    """'[상주][상주신청서] CJ ...' → ('상주', 'CJ ...')"""
    t = title.strip()
    kind = "기타"
    if t.startswith("["):
        kind = t[1:t.index("]")] if "]" in t else "기타"
    rest = t
    while rest.startswith("[") and "]" in rest:
        rest = rest[rest.index("]") + 1:].lstrip()
    return kind, (rest or t)


def day_times(ev, start_day, end_day):
    """일정을 날짜별로 펼쳐 (날짜, 시간표시) 를 돌려줌 (그룹웨어 일정목록 화면과 같은 방식)"""
    s, e = parse_dt(ev["startDate"]), parse_dt(ev["endDate"])
    d = max(s.date(), start_day)
    while d <= min(e.date(), end_day):
        if ev.get("alldayYn") == "Y":
            tm = "종일"
        else:
            st = s.time() if d == s.date() else dt.time(0, 0)
            et = e.time() if d == e.date() else dt.time(23, 59)
            tm = "종일" if (st == dt.time(0, 0) and et >= dt.time(23, 59)) else f"{st:%H:%M}-{et:%H:%M}"
        yield d, tm
        d += dt.timedelta(days=1)


def expand(events, start_day, end_day):
    """팀원 일정만 날짜별로 펼침"""
    rows = []
    for ev in events:
        if ev.get("delYn") == "Y":
            continue
        names = {ev.get("createName", ""), *[n.strip() for n in str(ev.get("partName", "")).split(",")]}
        title = ev.get("schTitle", "")
        members = [m for m in TEAM if m in names or f"[{m}]" in title]
        if not members:
            continue
        kind, name = split_title(title)
        for d, tm in day_times(ev, start_day, end_day):
            for m in members:
                rows.append({"date": d, "who": m, "time": tm, "kind": kind, "title": name})
    rows.sort(key=lambda r: (r["date"], TEAM.index(r["who"]), r["time"] != "종일", r["time"]))
    # 중복 제거
    seen, out = set(), []
    for r in rows:
        k = (r["date"], r["who"], r["time"], r["title"])
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def write_page_data(events, start_day, end_day, path="data.json"):
    """일정표 페이지(index.html)용 전체 일정 데이터 저장"""
    out = []
    for ev in events:
        if ev.get("delYn") == "Y":
            continue
        owner = ev.get("createName") or str(ev.get("partName", "")).split(",")[0].strip()
        title = ev.get("schTitle", "")
        kind, _ = split_title(title)
        for d, tm in day_times(ev, start_day, end_day):
            out.append({"date": f"{d:%Y-%m-%d}", "time": tm, "type": kind, "title": f"[{owner}] {title}", "owner": owner})
    out.sort(key=lambda r: (r["date"], r["time"] != "종일", r["time"], r["owner"]))
    data = {"updated": dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
            "range": [f"{start_day:%Y-%m-%d}", f"{end_day:%Y-%m-%d}"], "events": out}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=0)
    log(f"일정표 데이터 {len(out)}건 저장 ({start_day} ~ {end_day})")


def dlabel(d):
    return f"{d:%m/%d}({DOW[d.weekday()]})"


def build_mail(today, rows):
    end = today + dt.timedelta(days=DAYS_AHEAD)
    subject = f"[SOL 팀 일정] {today:%Y-%m-%d}({DOW[today.weekday()]})"
    td = 'style="border:1px solid #ddd;padding:6px 8px;font-size:13px"'
    th = 'style="border:1px solid #ddd;padding:6px 8px;background:#f0f2f5;font-size:13px;text-align:left"'
    colors = {"상주": "#cfe3ff", "직출": "#d6f5d6", "국내출장": "#ffe2c2", "연차": "#ffd1dc"}

    def table(items, with_date):
        head = (f"<th {th}>날짜</th>" if with_date else "") + f"<th {th}>이름</th><th {th}>시간</th><th {th}>구분</th><th {th}>일정</th>"
        body = ""
        for r in items:
            c = colors.get(r["kind"], "#eee")
            body += "<tr>" + (f"<td {td}>{dlabel(r['date'])}</td>" if with_date else "") + \
                f"<td {td}><b>{html.escape(r['who'])}</b></td><td {td}>{r['time']}</td>" \
                f"<td {td}><span style=\"background:{c};padding:1px 6px;border-radius:8px\">{html.escape(r['kind'])}</span></td>" \
                f"<td {td}>{html.escape(r['title'])}</td></tr>"
        return f'<table style="border-collapse:collapse;margin:6px 0 14px">{head and "<tr>"+head+"</tr>"}{body}</table>'

    today_rows = [r for r in rows if r["date"] == today]
    later_rows = [r for r in rows if r["date"] > today]
    busy = {r["who"] for r in today_rows}
    free = [m for m in TEAM if m not in busy]

    h = f'<div style="font-family:Malgun Gothic,sans-serif;font-size:13px">'
    h += f"<h3 style=\"margin:0 0 6px\">■ 오늘 일정 · {dlabel(today)}</h3>"
    h += table(today_rows, False) if today_rows else "<p>오늘 팀원 등록 일정이 없습니다.</p>"
    if free:
        h += f"<p>일정 없음(사무실): {', '.join(free)}</p>"
    h += f"<h3 style=\"margin:14px 0 6px\">■ 앞으로 {DAYS_AHEAD}일 · {dlabel(today + dt.timedelta(days=1))} ~ {dlabel(end)}</h3>"
    h += table(later_rows, True) if later_rows else "<p>팀원 등록 일정이 없습니다.</p>"
    h += f"<p style=\"color:#888;font-size:12px\">팀원: {', '.join(TEAM)}<br>출처: 그룹웨어 공유일정 › SOL기술사업부 엔지니어 일정 (GitHub Actions 자동 발송)<br>전체 일정표: <a href=\"https://baramkensin-cyber.github.io/calendar/\">https://baramkensin-cyber.github.io/calendar/</a></p></div><br>"
    return subject, h


def login(page):
    gw_id, gw_pw = os.environ.get("GW_ID"), os.environ.get("GW_PW")
    if not gw_id or not gw_pw:
        sys.exit("GW_ID / GW_PW Secret이 설정되지 않았습니다.")
    page.goto(f"{BASE}/gw/uat/uia/egovLoginUsr.do", wait_until="domcontentloaded")
    page.fill("#userId", gw_id)
    page.fill("#userPw", gw_pw)
    page.press("#userPw", "Enter")
    try:
        page.wait_for_url(lambda u: "egovLoginUsr" not in u and "actionLogin" not in u, timeout=30000)
    except Exception:
        shot(page, "login_failed")
        sys.exit("로그인 실패 (아이디/비밀번호 또는 2차 인증 확인 필요)")
    page.wait_for_load_state("networkidle")
    log("로그인 성공")


def fetch_events(page, start_day, end_day):
    page.goto(f"{BASE}/schedule/Views/Common/mCalendar/allShareCalendar.do?mcalSeq={MCAL_SEQ}&checkView=1&monthType=0&mcalType=M",
              wait_until="domcontentloaded")
    payload = {"startDate": f"{start_day:%Y%m%d}", "endDate": f"{end_day:%Y%m%d}",
               "mcalSeq": MCAL_SEQ, "mySchYn": "N", "calType": "M"}
    res = page.evaluate(
        """async (p) => {
            const r = await fetch('/schedule/WebMtSchedule/SearchMtScheduleList', {
                method: 'POST', credentials: 'include',
                headers: {'Content-Type': 'application/json; charset=utf-8', 'Accept': 'application/json', 'X-Requested-With': 'XMLHttpRequest'},
                body: JSON.stringify(p)});
            return await r.json();
        }""", payload)
    if str(res.get("resultCode")) != "0":
        sys.exit(f"일정 조회 실패: {res.get('resultMessage')}")
    events = res["result"]["schList"]
    log(f"공유일정 {len(events)}건 조회")
    return events


def send_mail(page, context, subject, body_html):
    page.goto(f"{BASE}/gw/userMain.do", wait_until="domcontentloaded")
    page.wait_for_load_state("networkidle")
    page.locator("#topMenu200000000").click()  # 상단 메일 메뉴
    page.wait_for_function("() => [...document.querySelectorAll('iframe')].some(f => (f.src||'').includes('/mail2/'))", timeout=30000)
    frame = None
    for _ in range(30):
        frame = next((f for f in page.frames if "/mail2/" in f.url), None)
        if frame:
            try:
                frame.wait_for_function("typeof writeMail === 'function'", timeout=1000)
                break
            except Exception:
                pass
        page.wait_for_timeout(1000)
    with context.expect_page(timeout=30000) as pi:
        frame.evaluate("writeMail('plain')")
    w = pi.value
    w.on("dialog", lambda d: d.accept())
    w.wait_for_selector("#mail_subject", timeout=30000)
    w.wait_for_function("typeof setContentsHtml === 'function' && typeof getContentsHtml === 'function'", timeout=30000)
    w.wait_for_timeout(2000)

    # 받는 사람 여러 명: 주소를 하나씩 입력하고 Enter
    w.click("#pudd_mail_to .selectField")
    for addr in MAIL_TO_LIST:
        # 자동완성이 뜨기 전에 Enter를 누르면 주소가 빠지므로 충분히 기다리고, 들어갔는지 확인
        for _ in range(3):
            w.keyboard.type(addr, delay=30)
            w.wait_for_timeout(1500)
            w.keyboard.press("Enter")
            w.wait_for_timeout(1000)
            chips = w.evaluate("() => [...document.querySelectorAll('#pudd_mail_to .addresObjViewText')].map(e => e.textContent)")
            if any(addr.lower() in c.lower() for c in chips):
                break
            w.evaluate("() => { const i = [...document.querySelectorAll('#pudd_mail_to input.editInput')].pop(); if (i) { i.value = ''; i.focus(); } }")
        else:
            log(f"⚠ 받는 사람 추가 실패: {addr}")
    chips = w.evaluate("() => [...document.querySelectorAll('#pudd_mail_to .addresObjViewText')].map(e => e.textContent)")
    ok = [a for a in MAIL_TO_LIST if any(a.lower() in c.lower() for c in chips)]
    log(f"받는 사람 입력 확인 {len(ok)}/{len(MAIL_TO_LIST)}명")
    w.fill("#mail_subject", subject)
    # 편집기(서명)가 다 뜬 뒤 본문을 넣고, 실제로 들어갔는지 확인 (서명이 늦게 덮어쓰는 경우 대비)
    try:
        w.wait_for_function("(getContentsHtml() || '').length > 100", timeout=20000)
    except Exception:
        pass
    w.wait_for_timeout(3000)
    has_body = "() => (getContentsHtml() || '').includes('오늘 일정')"
    for _ in range(3):
        for _ in range(10):
            if w.evaluate(has_body):
                break
            w.evaluate("(h) => setContentsHtml(h + (getContentsHtml() || ''))", body_html)
            w.wait_for_timeout(1500)
        w.wait_for_timeout(2000)
        if w.evaluate(has_body):
            break
    else:
        shot(w, "body_failed")
        sys.exit("메일 본문 입력을 확인하지 못했습니다.")
    w.wait_for_timeout(1000)
    shot(w, "compose")
    w.click("#btn_send")
    try:
        w.wait_for_selector("text=발송이 완료", timeout=30000)
    except Exception:
        shot(w, "send_failed")
        sys.exit("메일 발송 완료 화면을 확인하지 못했습니다.")
    log(f"메일 발송 완료 → {', '.join(MAIL_TO_LIST)} ({len(MAIL_TO_LIST)}명) / {subject}")


def main():
    today = dt.datetime.now(KST).date()
    kr = holidays.KR(years=[today.year, today.year + 1])
    send = True
    if not FORCE:
        if today.weekday() >= 5:
            log(f"{today} 주말 → 메일은 보내지 않고 일정표만 갱신")
            send = False
        elif today in kr:
            log(f"{today} 공휴일({kr.get(today)}) → 메일은 보내지 않고 일정표만 갱신")
            send = False
    end = today + dt.timedelta(days=DAYS_AHEAD)
    # 일정표 페이지 범위: 지난달 1일 ~ 2달 뒤 말일
    first = today.replace(day=1)
    p_start = (first - dt.timedelta(days=1)).replace(day=1)
    y, m = (first.year + (first.month + 2) // 12, (first.month + 2) % 12 + 1)
    p_end = dt.date(y, m, 1) - dt.timedelta(days=1)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(locale="ko-KR", timezone_id="Asia/Seoul", viewport={"width": 1400, "height": 900})
        page = context.new_page()
        page.on("dialog", lambda d: d.accept())
        try:
            login(page)
            events = fetch_events(page, min(p_start, today), max(p_end, end))
            write_page_data(events, p_start, p_end)
            rows = expand(events, today, end)
            log(f"팀원 일정 {len(rows)}건 (오늘 {sum(r['date'] == today for r in rows)}건)")
            if not send:
                return
            subject, body = build_mail(today, rows)
            if DRY:
                os.makedirs(SHOTS, exist_ok=True)
                open(f"{SHOTS}/mail_preview.html", "w", encoding="utf-8").write(body)
                log("DRY_RUN: 메일은 보내지 않고 shots/mail_preview.html 로 저장")
            else:
                send_mail(page, context, subject, body)
        except SystemExit:
            raise
        except Exception:
            shot(page, "error")
            raise
        finally:
            browser.close()


if __name__ == "__main__":
    main()
