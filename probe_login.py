#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Host-Ship 登录页 Turnstile 探针 —— 只诊断，不改业务。

背景：`/auth/login` 固定回 400 `Failed to validate the captcha`，纯 requests 无解。
今天 orihost 用「系统级鼠标点 Turnstile」通了（run 44894132904），本探针验证
同一套办法在 host-ship 面板上是否可行。

三种结局，决定下一步：
  · 有 ts_iframe + token 非空   → 可以搬进主流程，cookie 由脚本自维护
  · 有 ts_iframe + token 恒 0   → 点击无效，再想别的（换坐标/换加载方式）
  · ts_iframe = 0              → CF 不下发挑战，代码层无解，回退手动换 cookie

依赖：seleniumbase + Xvfb（workflow 用 xvfb-run 提供 DISPLAY）。
"""
from __future__ import annotations

import os
import sys
import time
from datetime import datetime

PANEL = (os.getenv("PANEL_URL") or "https://panel.host-ship.com").rstrip("/")
USER = os.getenv("PANEL_USER", "")
PASSWORD = os.getenv("PANEL_PASS", "")
DRY = os.getenv("PROBE_DRY", "") == "1"

TS_IFRAME = 'iframe[src*="challenges.cloudflare.com"]'
X_SUBMIT = "//button[@type='submit' or contains(normalize-space(),'Sign In')]"


def log(*a):
    print(f"[{datetime.now():%H:%M:%S}]", *a, flush=True)


# ────────────────────────────── Turnstile 工具（搬自 orihost）


def ts_token(sb) -> str:
    try:
        return sb.execute_script(
            "var e=document.querySelector('input[name=\"cf-turnstile-response\"]');"
            "return e?e.value:'';") or ""
    except Exception:
        return ""


def btn_enabled(sb, xpath) -> bool:
    try:
        el = sb.find_element(xpath, by="xpath", timeout=1)
        return el.is_enabled() and el.get_attribute("disabled") is None
    except Exception:
        return False


RESET_TS_JS = """
try { if (window.turnstile) { document.querySelectorAll('.cf-turnstile, [data-sitekey]').forEach(function(w){ try{turnstile.reset(w);}catch(e){} }); try{turnstile.reset();}catch(e){} return 1; } } catch(e) {}
return 0;
"""


def rerender_detached(sb, secs=8):
    """重置 widget 后断开 webdriver，让它在「干净」状态下重新渲染。"""
    try:
        n = sb.execute_script(RESET_TS_JS)
    except Exception:
        n = 0
    try:
        sb.reconnect(secs)
    except Exception:
        sb.sleep(secs)
    return n


MARK_TS_JS = """
var inp=document.querySelector('input[name="cf-turnstile-response"]');
var el=inp?inp.parentElement:null;
while(el && el!==document.body && (el.offsetWidth<250 || el.offsetHeight<50)) el=el.parentElement;
if(!el || el===document.body){
  var f=document.querySelector('iframe[src*="challenges.cloudflare.com"]');
  el=f||null;
}
if(!el) return null;
el.scrollIntoView({block:'center'});
el.setAttribute('data-hark-ts','1');
var r=el.getBoundingClientRect();
return [r.left, r.top, r.width, r.height];
"""


def click_turnstile_box(sb):
    """自己算复选框屏幕坐标，用系统鼠标点（uc_gui_click_captcha 在 SPA 里会选错元素）。"""
    rect = sb.execute_script(MARK_TS_JS)
    if not rect:
        log("没找到 Turnstile 容器，退回 uc_gui_click_captcha")
        sb.uc_gui_click_captcha()
        return
    sb.sleep(1)
    rect = sb.execute_script(
        "var r=document.querySelector('[data-hark-ts]').getBoundingClientRect();"
        "return [r.left,r.top,r.width,r.height];")
    w = sb.driver.get_window_rect()
    inner_h = sb.execute_script("return window.innerHeight;")
    x = w["x"] + rect[0] + 30
    y = w["y"] + w["height"] - inner_h + rect[1] + rect[3] / 2.0
    log(f"Turnstile 容器 {[int(v) for v in rect]}，点击屏幕坐标 ({int(x)}, {int(y)})")
    sb.uc_gui_click_x_y(x, y)


def pass_turnstile(sb, wait_btn_xpath, timeout=90, detach=False, require_token=False):
    """系统级鼠标点 Turnstile，直到目标按钮可点或拿到 token。"""
    end = time.time() + 20
    while time.time() < end and not sb.is_element_present(TS_IFRAME):
        sb.sleep(1)
    sb.sleep(3)
    start, clicks = time.time(), 0
    while time.time() - start < timeout:
        if ts_token(sb) or (not require_token and btn_enabled(sb, wait_btn_xpath)):
            log(f"Turnstile 已通过（点击 {clicks} 次）")
            return True
        if clicks < 4 and (clicks == 0 or time.time() - start > clicks * 20):
            if detach and clicks >= 2:
                rerender_detached(sb)
            try:
                if detach:
                    click_turnstile_box(sb)
                else:
                    sb.uc_gui_click_captcha()
            except Exception as e:
                log("点击异常：", str(e).splitlines()[0][:200])
            clicks += 1
            if detach and clicks == 1:
                sb.sleep(4)
        sb.sleep(2)
    return False


# ────────────────────────────── 诊断


DIAG_JS = """
var w = document.querySelector('.cf-turnstile, [data-sitekey]');
var inp = document.querySelector('input[name="cf-turnstile-response"]');
return {
  url: location.href,
  iframes: document.querySelectorAll('iframe').length,
  ts_iframes: document.querySelectorAll('iframe[src*="challenges.cloudflare.com"]').length,
  ts_api: typeof window.turnstile,
  sitekey: w ? (w.getAttribute('data-sitekey') || '') : '',
  token_len: inp ? inp.value.length : -1,
  forms: document.querySelectorAll('form').length,
  inputs: Array.prototype.map.call(document.querySelectorAll('input'),
            function(i){ return (i.type || '?') + ':' + (i.name || i.id || ''); }),
  cf_scripts: Array.prototype.map.call(
      document.querySelectorAll('script[src*="turnstile"],script[src*="challenges.cloudflare"]'),
      function(s){ return s.src; }),
  body_hint: (document.body ? (document.body.innerText || '').replace(/\\s+/g, ' ').slice(0, 160) : '')
};
"""


def diag(sb, tag):
    try:
        info = sb.execute_script(DIAG_JS)
    except Exception as e:
        info = {"error": str(e).splitlines()[0][:200]}
    log(f"[diag:{tag}] {info}")
    return info or {}


# ────────────────────────────── 主流程


def main():
    if not USER or not PASSWORD:
        log("❌ 缺 PANEL_USER / PANEL_PASS，探针无法进行（只需要这两个，不需要 cookie）")
        return 2

    from seleniumbase import SB

    log(f"面板: {PANEL}")
    log(f"平台={sys.platform} DISPLAY={os.environ.get('DISPLAY') or '（空）'}")
    kw = dict(uc=True, test=True, headless=False, locale_code="en",
              page_load_strategy="eager")

    verdict = "未定性"
    with SB(**kw) as sb:
        try:
            sb.set_default_timeout(20)
        except Exception:
            pass

        # driver 健康检查（orihost #73 的教训：SB 起来不等于浏览器起来）
        try:
            sb.driver.window_handles
            log("✅ driver 健康检查通过")
        except Exception as e:
            log("❌ driver 起不来：", str(e).splitlines()[0][:200])
            return 3

        # 不走 uc_open_with_reconnect：它内部 driver.reconnect() 在 GHA 上会弄死 chromedriver
        sb.uc_open(PANEL + "/auth/login")
        sb.sleep(3)
        sb.sleep(3)

        d0 = diag(sb, "初始")

        # 填账密（不打印值）
        try:
            sb.wait_for_element('input[type="password"]', timeout=40)
            user_sel = ('form input:not([type="password"]):not([type="hidden"])'
                        ':not([type="checkbox"]):not([type="submit"])')
            sb.type(user_sel, USER)
            sb.type('input[type="password"]', PASSWORD)
            log("已填入账号密码（值不打印）")
        except Exception as e:
            log("⚠️ 填账密失败：", str(e).splitlines()[0][:200])

        d1 = diag(sb, "填表后")

        if d1.get("ts_iframes", 0) == 0:
            log("⚠️ 页面上没有 Turnstile iframe —— 可能在填表/交互后才出现，继续试点击")
        else:
            log(f"✅ Turnstile iframe 出现（{d1['ts_iframes']} 个），sitekey={d1.get('sitekey','')}")

        # 过盾：先试普通点击，不行再试 detach 重渲染
        ok = pass_turnstile(sb, X_SUBMIT, timeout=60, detach=False)
        if not ok:
            log("普通点击未通过，改用 detach 重渲染再点")
            ok = pass_turnstile(sb, X_SUBMIT, timeout=90, detach=True)

        d2 = diag(sb, "过盾后")
        token = ts_token(sb)
        log(f"token_len={len(token)}")

        if not DRY and ok and token:
            log("▶ 提交登录表单")
            try:
                sb.click(X_SUBMIT, by="xpath")
            except Exception as e:
                log("点击提交异常：", str(e).splitlines()[0][:200])
            end = time.time() + 40
            while time.time() < end and "/auth/login" in (sb.get_current_url() or ""):
                sb.sleep(1)
            url = sb.get_current_url() or ""
            log(f"提交后 URL: {url}")
            if "/auth/login" not in url:
                log("✅ 登录成功，导出 cookie：")
                for c in sb.driver.get_cookies():
                    log(f"   cookie: {c['name']} (len={len(c['value'])})")
                verdict = "登录成功"
            else:
                verdict = "提交后仍停在登录页"
        else:
            if d2.get("ts_iframes", 0) == 0:
                verdict = "CF 不下发挑战 iframe（代码层无解）"
            elif len(token) == 0:
                verdict = "有 iframe 但 token 恒 0（点击无效）"
            else:
                verdict = "已拿到 token"

        log(f"=== 判定：{verdict} ===")
        log(f"=== 初始 diag: {d0} ===")
        log(f"=== 过盾后 diag: {d2} ===")

        if verdict in ("CF 不下发挑战 iframe（代码层无解）", "有 iframe 但 token 恒 0（点击无效）"):
            try:
                sb.save_screenshot("probe_fail.png")
                log("已保存截图 probe_fail.png")
            except Exception:
                pass
            return 1
        return 0


if __name__ == "__main__":
    sys.exit(main())
