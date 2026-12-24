#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import sys
import time
import random
import shutil
import ctypes
import subprocess
import requests
import re
from seleniumbase import SB

# Windows 控制台默认 cp1252/GBK, 输出中文/emoji 会 UnicodeEncodeError; 强制 UTF-8
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# 从环境变量获取账号密码和 TG 配置（保留用作兼容单账号）
EMAIL        = os.environ.get("LUNES_EMAIL") or ""     # 登录邮箱
PASSWORD     = os.environ.get("LUNES_PASSWORD") or ""  # 登录密码
TG_CHAT_ID   = os.environ.get("TG_CHAT_ID") or ""      # chat id,可选
TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN") or ""    # bot token,可选

LOGIN_URL = "https://betadash.lunes.host/login?next=/"

# 出口 IP 对应时区（启动前自动探测, 用于浏览器时区对齐）
_EXIT_TIMEZONE = None


#  Telegram 推送
def send_tg_message(status_icon, status_text, extra_text=""):
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        print("ℹ️ 未配置 TG_BOT_TOKEN 或 TG_CHAT_ID，跳过 Telegram 推送。")
        return

    local_time = time.gmtime(time.time() + 8 * 3600)
    current_time_str = time.strftime("%Y-%m-%d %H:%M:%S", local_time)

    if '@' in EMAIL:
        name, domain = EMAIL.split('@', 1)
        if len(name) > 4:
            masked_email = f"{name[:2]}****{name[-2:]}@{domain}"
        else:
            masked_email = f"{name}@{domain}"
    else:
        masked_email = EMAIL[:2] + '****'

    text = (f"🇺🇸 Lunes 保活通知\n\n"
            f"{status_icon} {status_text}\n"
            f"👤 登录账户: {masked_email}\n"
            f"⏱️ 登录时间: {current_time_str}"
            )
    if extra_text:
        text += f"\n\n{extra_text}"

    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    payload = {"chat_id": TG_CHAT_ID, "text": text}
    try:
        r = requests.post(url, json=payload, timeout=10)
        if r.status_code == 200:
            print("📩 Telegram 通知发送成功！")
        else:
            print(f"  ⚠️ Telegram 通知发送失败: {r.text}")
    except Exception as e:
        print(f"  ⚠️ Telegram 通知发送异常: {e}")


# ---------- 基础工具 ----------
def js(sb, script, default=None, errors=None):
    """执行注入 JS; execute_script 失败时退回 sb.cdp.evaluate。"""
    try:
        result = sb.execute_script(script)
        return default if result is None else result
    except Exception as e:
        if errors is not None:
            errors.append(f"execute_script: {type(e).__name__}: {e}")
        try:
            result = sb.cdp.evaluate("(function(){ " + script + " })()")
            return default if result is None else result
        except Exception as e2:
            if errors is not None:
                errors.append(f"cdp.evaluate: {type(e2).__name__}: {e2}")
            return default


def detect_exit_timezone(proxy_server: str = "") -> str:
    """探测当前出口 IP 对应的 IANA 时区, 优先使用环境变量 TIMEZONE/TZ。"""
    env_tz = (os.environ.get("TIMEZONE") or os.environ.get("TZ") or "").strip()
    if env_tz:
        return env_tz
    proxies = {"http": proxy_server, "https": proxy_server} if proxy_server else None
    checks = [
        ("https://ipapi.co/timezone", False),
        ("http://ip-api.com/json/?fields=timezone", True),
    ]
    for url, is_json in checks:
        try:
            resp = requests.get(url, proxies=proxies, timeout=8)
            if resp.status_code != 200:
                continue
            tz = resp.json().get("timezone", "").strip() if is_json else resp.text.strip()
            if tz and "/" in tz and len(tz) < 64:
                return tz
        except Exception:
            continue
    return ""


def apply_timezone(sb, tz: str = None) -> None:
    """把浏览器时区对齐出口 IP, 避免 Turnstile 时区不一致判定。"""
    target_tz = tz if tz is not None else _EXIT_TIMEZONE
    if not target_tz:
        return
    try:
        sb.driver.execute_cdp_cmd("Emulation.setTimezoneOverride", {"timezoneId": target_tz})
    except Exception:
        pass


def diag_turnstile_dom(sb, errors=None):
    """Turnstile 定位/验证失败时的现场诊断快照。"""
    snap = js(sb, """
        var out = [];
        var ifr = document.querySelectorAll('iframe');
        out.push('top-doc iframes: ' + ifr.length);
        for (var i = 0; i < ifr.length; i++) {
            var r = ifr[i].getBoundingClientRect();
            out.push('iframe w=' + Math.round(r.width) + ' h=' + Math.round(r.height) + ' src=' + (ifr[i].src || '').slice(0, 90));
        }
        var ts = document.querySelectorAll('[class*="turnstile"], [id*="turnstile"], .g-recaptcha, input[name="cf-turnstile-response"], [name="g-recaptcha-response"]');
        out.push('turnstile-ish elements: ' + ts.length);
        for (var j = 0; j < ts.length; j++) {
            var rr = ts[j].getBoundingClientRect();
            var cls = (typeof ts[j].className === 'string') ? ts[j].className : (ts[j].getAttribute('class') || '');
            out.push(' - ' + ts[j].tagName + ' class=' + cls + ' w=' + Math.round(rr.width) + ' h=' + Math.round(rr.height));
        }
        out.push('window.turnstile=' + (typeof window.turnstile) + ' window.grecaptcha=' + (typeof window.grecaptcha) + ' readyState=' + document.readyState);
        return out.join('\\n');
    """, "")
    for line in str(snap).splitlines():
        print("   [diag] " + line)
    if errors:
        for err in errors:
            print("   [diag][exec-error] " + str(err)[:200])


# ---------- Turnstile 逻辑 (兼容 Lunes 的 compat=recaptcha 模式) ----------
# 四级轮换点击: uc_gui_click_captcha > cdp.solve_captcha > OS级真实点击 > cdp.click_captcha
FIRST_WAIT = 8.0        # 首次点击前的等待秒数
CLICK_RETRY = 10.0      # 两次点击的基础间隔
CLICK_JITTER = 3.0      # 随机抖动, 避免点击节奏过于规律
XPAD = 30               # 组件左缘到复选框中心的像素偏移

TURNSTILE_TOKEN_JS = """
try {
    if (window.turnstile && window.turnstile.getResponse) {
        var t = window.turnstile.getResponse();
        if (t && t.length > 20) return t;
    }
} catch (e) {}
try {
    if (window.grecaptcha && window.grecaptcha.getResponse) {
        var g = window.grecaptcha.getResponse();
        if (g && g.length > 20) return g;
    }
} catch (e) {}
var sels = ['input[name="cf-turnstile-response"]', 'textarea[name="g-recaptcha-response"]', 'input[name="g-recaptcha-response"]'];
for (var i = 0; i < sels.length; i++) {
    var el = document.querySelector(sels[i]);
    if (el && el.value && el.value.length > 20) return el.value;
}
return '';
"""

TURNSTILE_EXISTS_JS = """
return document.querySelector(
    'input[name="cf-turnstile-response"], [name="g-recaptcha-response"], iframe[src*="challenges.cloudflare.com"], .cf-turnstile, .g-recaptcha'
) !== null;
"""

TS_COORDS_JS = """
function findWidget(root) {
    var els = root.querySelectorAll(
        'iframe[src*="challenges.cloudflare.com"], .cf-turnstile, .g-recaptcha, [id*="cf-chl"]');
    for (var i = 0; i < els.length; i++) {
        var r = els[i].getBoundingClientRect();
        if (r.width > 50 && r.height > 20) return els[i];
    }
    var all = root.querySelectorAll('*');
    for (var j = 0; j < all.length; j++) {
        if (all[j].shadowRoot) {
            var f = findWidget(all[j].shadowRoot);
            if (f) return f;
        }
    }
    return null;
}
function boxFromTokenInput() {
    var el = document.querySelector('input[name="cf-turnstile-response"], [name="g-recaptcha-response"]');
    var cur = el ? el.parentElement : null;
    for (var k = 0; k < 6 && cur; k++) {
        var r = cur.getBoundingClientRect();
        if (r.width > 100 && r.width < 600 && r.height > 30 && r.height < 140) return cur;
        cur = cur.parentElement;
    }
    return null;
}
var hit = findWidget(document) || boxFromTokenInput();
if (!hit) return null;
var hr = hit.getBoundingClientRect();
if (hr.y < 0 || hr.y + hr.height > window.innerHeight) {
    try { hit.scrollIntoView({block: "center"}); } catch (e) {}
    hr = hit.getBoundingClientRect();
}
return {cx: Math.round(hr.x + %d), cy: Math.round(hr.y + hr.height / 2)};
"""

TURNSTILE_STATE_JS = """
function findWidget(root) {
    var els = root.querySelectorAll(
        'iframe[src*="challenges.cloudflare.com"], .cf-turnstile, .g-recaptcha, [id*="cf-chl"]');
    for (var i = 0; i < els.length; i++) {
        var r = els[i].getBoundingClientRect();
        if (r.width > 50 && r.height > 20) return els[i];
    }
    var all = root.querySelectorAll('*');
    for (var j = 0; j < all.length; j++) {
        if (all[j].shadowRoot) {
            var f = findWidget(all[j].shadowRoot);
            if (f) return f;
        }
    }
    return null;
}
var w = findWidget(document);
var ifr = null, ifrSrc = '';
if (w) {
    var wr = w.getBoundingClientRect();
    ifr = {tag: w.tagName, x: Math.round(wr.x), y: Math.round(wr.y), w: Math.round(wr.width), h: Math.round(wr.height)};
    ifrSrc = (w.src || '').slice(0, 90);
}
var inp = document.querySelector('input[name="cf-turnstile-response"], [name="g-recaptcha-response"]');
var allIfr = document.querySelectorAll('iframe').length;
var tok = '';
try { if (window.turnstile && window.turnstile.getResponse) tok = window.turnstile.getResponse() || ''; } catch (e) {}
if (!tok) { try { if (window.grecaptcha && window.grecaptcha.getResponse) tok = window.grecaptcha.getResponse() || ''; } catch (e) {} }
if (!tok && inp) tok = inp.value || '';
var wrapRect = null;
if (inp && inp.parentElement) {
    var pr = inp.parentElement.getBoundingClientRect();
    wrapRect = {x: Math.round(pr.x), y: Math.round(pr.y), w: Math.round(pr.width), h: Math.round(pr.height)};
}
var env = {};
try {
    env.tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
    env.wd = navigator.webdriver;
    env.lang = navigator.language;
    env.focus = document.hasFocus();
    env.vis = document.visibilityState;
    var c = document.createElement('canvas');
    var g = c.getContext('webgl') || c.getContext('experimental-webgl');
    if (g) {
        var d = g.getExtension('WEBGL_debug_renderer_info');
        env.gl = d ? g.getParameter(d.UNMASKED_RENDERER_WEBGL) : 'webgl';
    } else { env.gl = 'none'; }
} catch (e) { env.err = String(e); }
return {widget: ifr, iframeSrc: ifrSrc, iframes: allIfr,
        present: !!(inp || w), wrapRect: wrapRect,
        token: tok.length, ts: typeof window.turnstile,
        env: env,
        win: [window.screenX, window.screenY, window.outerHeight, window.innerHeight, window.devicePixelRatio]};
"""


def _cdp_turnstile_iframes(sb):
    """用 CDP 穿透 closed shadow root 找 Turnstile iframe。"""
    try:
        doc = sb.driver.execute_cdp_cmd("DOM.getDocument", {"depth": -1, "pierce": True})
    except Exception:
        return None
    out = []

    def walk(n):
        if n.get("nodeName") == "IFRAME":
            attrs = n.get("attributes") or []
            src = ""
            for i in range(0, len(attrs) - 1, 2):
                if attrs[i] == "src":
                    src = attrs[i + 1]
            if "cloudflare" in src or "challenge" in src:
                box = None
                try:
                    m = sb.driver.execute_cdp_cmd(
                        "DOM.getBoxModel", {"nodeId": n.get("nodeId")})["model"]["border"]
                    box = [round(m[0]), round(m[1]), round(m[2] - m[0]), round(m[5] - m[1])]
                except Exception:
                    pass
                out.append({"src": src[:110], "box": box,
                            "hasDoc": bool(n.get("contentDocument"))})
        for c in (n.get("children") or []):
            walk(c)
        for c in (n.get("shadowRoots") or []):
            walk(c)

    walk(doc.get("root", {}))
    return out


def js_fill_input(sb, selector: str, text: str):
    safe_text = text.replace('\\', '\\\\').replace('"', '\\"')
    sb.execute_script(f"""
    (function(){{
        var el = document.querySelector('{selector}');
        if (!el) return;
        var nativeInputValueSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value").set;
        if (nativeInputValueSetter) {{
            nativeInputValueSetter.call(el, "{safe_text}");
        }} else {{
            el.value = "{safe_text}";
        }}
        el.dispatchEvent(new Event('input', {{ bubbles: true }}));
        el.dispatchEvent(new Event('change', {{ bubbles: true }}));
    }})()
    """)


def wait_turnstile_present(sb, timeout=12, interval=1.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if js(sb, TURNSTILE_EXISTS_JS, False):
            return True
        time.sleep(interval)
    return False


def turnstile_token(sb) -> str:
    token = js(sb, TURNSTILE_TOKEN_JS, "")
    return token if isinstance(token, str) else ""


def _activate_window():
    """聚焦浏览器窗口, 保证合成点击落在页面里 (仅 X11 需要)。"""
    if os.name == "nt" or not shutil.which("xdotool"):
        return
    for cls in ["chrome", "chromium", "Chromium", "Chrome", "google-chrome"]:
        try:
            r = subprocess.run(["xdotool", "search", "--onlyvisible", "--class", cls],
                               capture_output=True, text=True, timeout=3)
            wids = [w for w in r.stdout.strip().split("\n") if w.strip()]
            if wids:
                subprocess.run(["xdotool", "windowactivate", "--sync", wids[0]],
                               timeout=3, stderr=subprocess.DEVNULL)
                time.sleep(0.2)
                return
        except Exception:
            pass
    try:
        subprocess.run(["xdotool", "getactivewindow", "windowactivate"],
                       timeout=3, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def _windows_mouse_click(x: int, y: int) -> bool:
    try:
        user32 = ctypes.windll.user32
        user32.SetCursorPos(int(x), int(y))
        time.sleep(0.08)
        user32.mouse_event(0x0002, 0, 0, 0, 0)
        time.sleep(0.03)
        user32.mouse_event(0x0004, 0, 0, 0, 0)
        return True
    except Exception:
        return False


def _os_click(x: int, y: int) -> bool:
    """OS 级真实鼠标点击; 返回是否真的发出点击。"""
    if os.name == "nt":
        return _windows_mouse_click(x, y)
    if not shutil.which("xdotool"):
        return False
    _activate_window()
    try:
        subprocess.run(["xdotool", "mousemove", "--sync", str(int(x)), str(int(y))],
                       timeout=3, stderr=subprocess.DEVNULL)
        time.sleep(0.15)
        r = subprocess.run(["xdotool", "click", "1"], timeout=2, stderr=subprocess.DEVNULL)
        return r.returncode == 0
    except Exception:
        try:
            return os.system(f"xdotool mousemove {int(x)} {int(y)} click 1 2>/dev/null") == 0
        except Exception:
            return False


def _click_turnstile(sb, locate_timeout=10, xpad=XPAD) -> bool:
    """视口坐标换算成屏幕坐标后 OS 级点击。"""
    coords = None
    errors = []
    deadline = time.time() + locate_timeout
    while time.time() < deadline:
        coords = js(sb, TS_COORDS_JS % xpad, None, errors)
        if coords:
            break
        time.sleep(1)
    if not coords:
        print("⚠️ 无法定位 Turnstile 坐标, 打印现场诊断:")
        diag_turnstile_dom(sb, errors)
        return False

    try:
        wi = js(
            sb,
            "return '' + (window.screenX || 0) + '|' + (window.screenY || 0) + '|' +"
            " window.outerHeight + '|' + window.innerHeight + '|' +"
            " (window.devicePixelRatio || 1);",
            ""
        )
        parts = str(wi).split("|")
        sx, sy = int(parts[0] or 0), int(parts[1] or 0)
        bar = int(parts[2] or 800) - int(parts[3] or 768)
        dpr = float(parts[4] or 1) or 1.0
        ax = int(coords["cx"]) + sx
        ay = int(coords["cy"]) + sy + bar
        print(f"🖱️ 底层点击 Turnstile ({ax}, {ay}) [dpr={dpr}]")
        clicked = _os_click(ax, ay)
        if clicked:
            time.sleep(3)
        return clicked
    except Exception as e:
        print(f"⚠️ 底层点击失败: {e}")
        return False


def click_turnstile(sb, tier=0, locate_timeout=10, xpad=XPAD) -> bool:
    """单次点击尝试, 按 tier 轮换方式 (每轮只点一次, 避免打断验证):
    0: driver.uc_gui_click_captcha() —— SeleniumBase 官方 UC 方案 (pyautogui 真实点击)
    1: sb.cdp.solve_captcha()        —— CDP 可信点击
    2: OS 级坐标点击 (Linux xdotool / Windows ctypes)
    3: sb.cdp.click_captcha()        —— 兜底
    """
    drv = getattr(sb, "driver", None)
    cdp = getattr(sb, "cdp", None)

    if tier == 0:
        if drv is not None and hasattr(drv, "uc_gui_click_captcha"):
            try:
                print("🖱️ 调用 driver.uc_gui_click_captcha() ...")
                drv.uc_gui_click_captcha()
                return True
            except Exception as e:
                print(f"⚠️ uc_gui_click_captcha 出错: {e}")
        return False

    if tier == 1:
        if cdp is not None and hasattr(cdp, "solve_captcha"):
            try:
                print("🖱️ 调用 sb.cdp.solve_captcha() ...")
                cdp.solve_captcha()
                return True
            except Exception as e:
                print(f"⚠️ solve_captcha 出错: {e}")
        return False

    if tier == 2:
        return _click_turnstile(sb, locate_timeout=locate_timeout, xpad=xpad)

    if tier == 3:
        if cdp is not None and hasattr(cdp, "click_captcha"):
            try:
                print("🖱️ 调用 sb.cdp.click_captcha() ...")
                cdp.click_captcha()
                return True
            except Exception as e:
                print(f"⚠️ click_captcha 出错: {e}")
        return False
    return False


def solve_turnstile(sb, timeout=120, tag="Turnstile", first_wait=FIRST_WAIT,
                    click_retry=CLICK_RETRY, click_jitter=CLICK_JITTER, xpad=XPAD) -> bool:
    """轮询 token; 每轮最多有效点击一次, 轮换 4 种点击方式; 点击后等满一轮看 token。"""
    if turnstile_token(sb):
        print(f"✅ {tag}已静默通过(已获取 token)")
        return True

    deadline = time.time() + timeout
    next_click = time.time() + first_wait
    clicks = 0
    attempts = 0
    while time.time() < deadline:
        if turnstile_token(sb):
            print(f"✅ {tag}已通过(已获取 token)")
            return True
        if time.time() >= next_click:
            clicks += 1
            apply_timezone(sb)
            st = js(sb, TURNSTILE_STATE_JS, {}) or {}
            print(f"🔎 第 {clicks} 轮状态: present={st.get('present')} widget={st.get('widget')} "
                  f"wrap={st.get('wrapRect')} token={st.get('token')} "
                  f"ts={st.get('ts')} win={st.get('win')} env={st.get('env')}")
            cdp_ifr = _cdp_turnstile_iframes(sb)
            if cdp_ifr is not None:
                print(f"🔎 CDP 穿透 iframe: {cdp_ifr}")
            if st.get("present") or st.get("widget"):
                for _ in range(4):
                    tier = attempts % 4
                    attempts += 1
                    print(f"🖱️ 第 {clicks} 次点击 Turnstile 验证框 (方式 {tier + 1}/4)...")
                    if click_turnstile(sb, tier=tier, xpad=xpad):
                        break
                try:
                    sb.save_screenshot("turnstile_debug.png")
                    time.sleep(1.5)
                    sb.save_screenshot("turnstile_after.png")
                except Exception:
                    pass
            else:
                print(f"⏳ {tag}组件尚未渲染, 不点击, 等待 token...")
            next_click = time.time() + click_retry + random.uniform(0, click_jitter)
        time.sleep(2)

    ok = bool(turnstile_token(sb))
    print(f"{'✅' if ok else '❌'} {tag}{'已通过' if ok else '未通过'}")
    return ok


def handle_turnstile(sb, timeout=120, tag="Turnstile") -> bool:
    print("🛡️ 处理 Cloudflare Turnstile 验证...")
    return solve_turnstile(sb, timeout=timeout, tag=tag, first_wait=FIRST_WAIT)


def login(sb) -> bool:
    print(f"🌐 打开登录页面: {LOGIN_URL}")
    sb.uc_open_with_reconnect(LOGIN_URL, reconnect_time=5)
    apply_timezone(sb)
    time.sleep(6)

    print("⏳ 等待 Cloudflare 验证通过...")
    cf_passed = False
    for i in range(30):
        page_src = sb.get_page_source() or ""
        if 'input[name="email"]' in page_src.lower() or 'name="email"' in page_src.lower():
            cf_passed = True
            print(f"✅ Cloudflare 验证已通过（{i+1}s）")
            break
        time.sleep(1)

    if not cf_passed:
        print("⚠️ Cloudflare 验证可能未通过，继续尝试...")

    try:
        sb.wait_for_element('input[name="email"]', timeout=15)
    except Exception:
        try:
            sb.wait_for_element('input[name="Email"]', timeout=5)
        except Exception:
            print("❌ 页面未加载出登录表单")
            cur_url = sb.get_current_url()
            page_title = sb.get_title() or ""
            print(f"  当前 URL: {cur_url}")
            print(f"  当前标题: {page_title}")
            sb.save_screenshot("login_load_fail.png")
            return False

    print("🍪 关闭可能的 Cookie 弹窗...")
    try:
        for btn in sb.find_elements("button"):
            if "Accept" in (btn.text or ""):
                btn.click()
                time.sleep(0.5)
                break
    except Exception:
        pass

    print("📧 填写邮箱...")
    try:
        sb.input('input[name="email"]', EMAIL)
    except Exception:
        js_fill_input(sb, 'input[name="email"]', EMAIL)
    time.sleep(1)

    print("🔑 填写密码...")
    try:
        sb.input('input[name="password"]', PASSWORD)
    except Exception:
        js_fill_input(sb, 'input[name="password"]', PASSWORD)
    time.sleep(3)

    if wait_turnstile_present(sb, timeout=12):
        if not handle_turnstile(sb, timeout=120, tag="登录 Turnstile"):
            print("❌ 登录界面的 Turnstile 验证失败, 打印现场诊断:")
            try:
                diag_turnstile_dom(sb)
            except Exception:
                pass
            try:
                sb.save_screenshot("login_turnstile_fail.png")
                print("📸 已保存失败截图: login_turnstile_fail.png")
            except Exception:
                pass
            return False
    else:
        print("ℹ️ 未检测到 Turnstile")

    print("🖱️ 点击登录按钮提交登录...")
    sb.click('button[type="submit"]')
    print("⏳ 等待登录跳转...")

    for _ in range(15):
        time.sleep(1)
        cur_url = sb.get_current_url().split('#')[0].split('?')[0].lower()
        page_title = sb.get_title() or ""
        if cur_url.startswith("https://betadash.lunes.host") and "/login" not in cur_url:
            break

    cur_url = sb.get_current_url().split('#')[0].split('?')[0].lower()
    page_title = sb.get_title() or ""

    if cur_url.startswith("https://betadash.lunes.host") and "/login" not in cur_url and any(
        kw in page_title.lower() for kw in ("control panel", "account", "lunes host")
    ):
        print(f"✅ 登录成功！(URL: {sb.get_current_url()}, Title: {page_title})")
        return True

    print(f"❌ 登录失败，页面未跳转到账户页。(URL: {sb.get_current_url()}, Title: {page_title})")
    sb.save_screenshot("login_failed.png")
    return False


# ---------- 续期流程辅助: 公告弹窗与广告插页 (google_vignette) 处理 ----------
_AD_VIGNETTE_FIND_JS = """
function findCloseBtn() {
    var best = null, bestArea = 1e12;
    var els = document.querySelectorAll('div, span, button, a, [role="button"]');
    for (var i = 0; i < els.length; i++) {
        var e = els[i];
        if ((e.textContent || '').trim() === 'Close') {
            var r = e.getBoundingClientRect();
            if (r.width > 0 && r.height > 0 && r.top < 120) {
                var area = r.width * r.height;
                if (area < bestArea) { bestArea = area; best = e; }
            }
        }
    }
    return best;
}
"""

_AD_VIGNETTE_DETECT_JS = _AD_VIGNETTE_FIND_JS + """
return findCloseBtn() !== null;
"""

_AD_VIGNETTE_CLOSE_JS = _AD_VIGNETTE_FIND_JS + """
var btn = findCloseBtn();
if (btn) { btn.click(); return true; }
return false;
"""

_AD_VIGNETTE_BIG_IFRAME_JS = """
var ifr = document.querySelectorAll('iframe');
for (var i = 0; i < ifr.length; i++) {
    var s = (ifr[i].src || '');
    if (s.indexOf('challenges.cloudflare.com') >= 0) continue;
    var r = ifr[i].getBoundingClientRect();
    if (r.width >= window.innerWidth * 0.6 && r.height >= window.innerHeight * 0.6) return true;
}
return false;
"""


def _dismiss_announcement_popup(sb) -> bool:
    """关闭 Lunes 控制面板登录后的公告弹窗 (<dialog class="announcement-dialog">)。"""
    closed = False
    for _ in range(5):
        clicked = js(sb, """
            var btns = document.querySelectorAll('dialog.announcement-dialog[open] [data-announcement-close], .announcement-dialog__confirm, .announcement-dialog__close');
            for (var i = 0; i < btns.length; i++) {
                var r = btns[i].getBoundingClientRect();
                if (r.width > 0 && r.height > 0) {
                    btns[i].click();
                    return true;
                }
            }
            var dlgs = document.querySelectorAll('dialog.announcement-dialog[open]');
            if (dlgs.length > 0) {
                try { dlgs[0].close(); return true; } catch (e) {}
            }
            return false;
        """, False)
        if not clicked:
            break
        closed = True
        print("📢 已关闭公告弹窗")
        time.sleep(0.5)
    return closed


def _is_ad_vignette(sb) -> bool:
    """检测是否出现 google_vignette 全屏广告插页（以可见 Close 按钮或大尺寸广告 iframe 为准）。"""
    if js(sb, _AD_VIGNETTE_DETECT_JS, False):
        return True
    if js(sb, _AD_VIGNETTE_BIG_IFRAME_JS, False):
        return True
    return False


def _close_ad_in_iframes(sb) -> bool:
    """切进跨域广告 iframe 查找并点击 Close / Done。"""
    try:
        frames = sb.find_elements("iframe")
    except Exception:
        return False
    xpaths = [
        '//*[normalize-space(.)="Close"]',
        '//*[@aria-label="Close"]',
        '//*[normalize-space(.)="Done"]',
    ]
    for f in frames:
        try:
            sb.switch_to_frame(f)
        except Exception:
            try:
                sb.switch_to_default_content()
            except Exception:
                pass
            continue
        clicked = False
        for xp in xpaths:
            try:
                els = sb.find_elements(xp, by="xpath")
            except Exception:
                els = []
            for el in els:
                try:
                    if el.is_displayed():
                        el.click()
                        clicked = True
                        break
                except Exception:
                    pass
            if clicked:
                break
        try:
            sb.switch_to_default_content()
        except Exception:
            pass
        if clicked:
            return True
    return False


def _close_ad_vignette(sb) -> bool:
    if js(sb, _AD_VIGNETTE_CLOSE_JS, False):
        return True
    return _close_ad_in_iframes(sb)


def _normalize_url(url: str) -> str:
    return (url or "").split('#')[0].split('?')[0].rstrip('/')


# 访问服务器页面（续期核心流程）
def visit_server(sb) -> (bool, dict):
    print("🔍 正在查找服务器卡片...")

    # 先关闭可能遮挡页面的公告弹窗或广告插页
    _dismiss_announcement_popup(sb)
    if _is_ad_vignette(sb):
        print("🖼️ 检测到广告插页, 尝试关闭...")
        _close_ad_vignette(sb)
        time.sleep(1)

    # 服务器列表已改为异步加载 (Loading servers…), 等待卡片出现; 超时刷新重试一次
    card_selectors = ['a.server-card', 'a[href*="/servers/"]']
    target_selector = None
    cards = []

    for round_idx in range(2):
        deadline = time.time() + 25
        while time.time() < deadline:
            _dismiss_announcement_popup(sb)
            for sel in card_selectors:
                try:
                    found = sb.find_elements(sel)
                    valid = [el for el in found if re.search(r'/servers/(\d+)', el.get_attribute('href') or '')]
                    if valid:
                        target_selector = sel
                        cards = valid
                        break
                except Exception:
                    pass
            if cards:
                break
            time.sleep(1)

        if cards:
            break
        if round_idx == 0:
            print("⏳ 暂未加载出服务器卡片, 刷新页面重试...")
            try:
                sb.refresh()
                sb.wait_for_ready_state_complete()
                apply_timezone(sb)
            except Exception:
                pass
            time.sleep(3)

    if not cards:
        print("❌ 未找到服务器卡片（可能没有服务器或加载失败）")
        try:
            sb.save_screenshot("server_list_fail.png")
        except Exception:
            pass
        return False, {"error": "未找到服务器卡片，可能账户无服务器"}

    card = cards[0]
    href = card.get_attribute('href')
    if not href:
        return False, {"error": "卡片缺少 href 属性"}

    match = re.search(r'/servers/(\d+)', href)
    if not match:
        return False, {"error": f"无法从 href 解析服务器 ID: {href}"}

    server_id = match.group(1)
    expected_url = f"https://betadash.lunes.host/servers/{server_id}"
    print(f"🖱️ 点击服务器卡片 (ID: {server_id})")

    try:
        card.click()
    except Exception as e:
        print(f"⚠️ 直接点击卡片失败 ({e}), 尝试关闭弹窗/广告后重试...")
        _dismiss_announcement_popup(sb)
        _close_ad_vignette(sb)
        time.sleep(1)
        try:
            sb.click(target_selector)
        except Exception:
            pass
    time.sleep(3)

    # 处理点击卡片后可能弹出的 google_vignette 广告插页 (先点 Close, 关不掉则刷新重进)
    for attempt in range(3):
        cur_clean = _normalize_url(sb.get_current_url())
        if cur_clean == expected_url and not _is_ad_vignette(sb):
            break

        if _is_ad_vignette(sb) or "google_vignette" in (sb.get_current_url() or ""):
            print(f"🖼️ 检测到广告插页 (第 {attempt + 1}/3 次), 尝试点击 Close 关闭...")
            clicked_close = _close_ad_vignette(sb)
            time.sleep(2)
            if clicked_close and _normalize_url(sb.get_current_url()) == expected_url and not _is_ad_vignette(sb):
                print("✅ 广告插页已关闭并进入服务器页")
                break
            print("🔄 广告插页未完全清除, 刷新页面清除插页并重新进入服务器...")
            try:
                sb.refresh()
                sb.wait_for_ready_state_complete()
                apply_timezone(sb)
            except Exception:
                pass
            time.sleep(3)
            _dismiss_announcement_popup(sb)
            try:
                sb.open(expected_url)
                sb.wait_for_ready_state_complete()
                apply_timezone(sb)
            except Exception as e:
                print(f"⚠️ 打开服务器页异常: {e}")
            time.sleep(3)
        else:
            time.sleep(2)
            if attempt >= 1 and _normalize_url(sb.get_current_url()) != expected_url:
                print(f"🔄 页面未自动跳转, 直接访问目标服务器页: {expected_url}")
                try:
                    sb.open(expected_url)
                    sb.wait_for_ready_state_complete()
                    apply_timezone(sb)
                except Exception as e:
                    print(f"⚠️ 直接访问服务器页异常: {e}")
                time.sleep(3)

    # 最终确认是否到达目标服务器页
    reached = False
    for _ in range(10):
        _dismiss_announcement_popup(sb)
        cur_clean = _normalize_url(sb.get_current_url())
        if cur_clean == expected_url:
            reached = True
            break
        time.sleep(1)

    if not reached:
        try:
            sb.save_screenshot("visit_server_fail.png")
        except Exception:
            pass
        return False, {"server_id": server_id, "error": f"跳转后 URL 不匹配，当前: {sb.get_current_url()}"}

    # 停留片刻确保服务器详情页加载完成与活跃状态上报
    time.sleep(3)
    _dismiss_announcement_popup(sb)

    page_title = sb.get_title() or ""
    server_name = ""
    if "Server " in page_title:
        server_name = page_title.split("Server ", 1)[-1].strip()
    else:
        server_name = f"ID {server_id}"

    print(f"✅ 成功访问服务器: {server_name} (ID: {server_id})")
    return True, {"server_id": server_id, "server_name": server_name}


def main():
    print("#" * 25)
    print("   Lunes 自动登录续期 (多账号版)")
    print("#" * 25)

    global EMAIL, PASSWORD, _EXIT_TIMEZONE

    # 读取换行格式的 ACCOUNT 环境变量
    accounts_str = os.environ.get("ACCOUNT", "")
    accounts = []

    if accounts_str:
        for line in accounts_str.strip().split('\n'):
            line = line.strip()
            # 忽略空行和以 # 开头的注释行
            if not line or line.startswith('#'):
                continue
            # 以第一个 '/' 为界分割邮箱和密码
            if '/' in line:
                e, p = line.split('/', 1)
                accounts.append({"email": e.strip(), "password": p.strip()})

    # 兼容旧的单账号逻辑
    if not accounts:
        print("⚠️ 未找到多账号配置(ACCOUNT)，尝试回退到单账号模式...")
        if EMAIL and PASSWORD:
            accounts = [{"email": EMAIL, "password": PASSWORD}]
        else:
            print("❌ 未配置任何账号！请在 GitHub Secrets 中配置 ACCOUNT。")
            return

    is_proxy = os.environ.get("IS_PROXY", "false").lower() == "true"
    proxy_str = os.environ.get("PROXY_SERVER", "").strip() or "socks5://127.0.0.1:1080"
    sb_kwargs = {"uc": True, "headless": False, "locale_code": "en-US"}
    chrome_args = []

    if is_proxy:
        print(f"🔗 挂载代理: {proxy_str}")
        sb_kwargs["proxy"] = proxy_str
        # 代理场景下禁止 WebRTC 走直连 UDP, 避免真实 IP 泄露与出口 IP 不一致
        chrome_args.append("--force-webrtc-ip-handling-policy=disable_non_proxied_udp")
    else:
        print("🌐 未使用代理，直连访问")

    if os.name != "nt":
        # Linux/Xvfb 无 GPU: 默认 WebGL 为 none, 是 Turnstile 判定机器人的强信号
        sb_kwargs["swiftshader"] = True
        chrome_args.append("--enable-unsafe-swiftshader")

    if chrome_args:
        sb_kwargs["chromium_arg"] = ",".join(chrome_args)

    # 探测出口 IP 时区, 用于浏览器时区对齐
    _EXIT_TIMEZONE = detect_exit_timezone(proxy_str if is_proxy else "")
    if _EXIT_TIMEZONE:
        print(f"🕒 浏览器时区对齐出口 IP: {_EXIT_TIMEZONE}")

    # 遍历账号依次执行
    for index, acc in enumerate(accounts):
        EMAIL = acc.get("email", "")
        PASSWORD = acc.get("password", "")

        print("\n" + "=" * 45)
        print(f"🚀 开始处理账号 [{index+1}/{len(accounts)}]: {EMAIL}")
        print("=" * 45)

        with SB(**sb_kwargs) as sb:
            print("✅ 浏览器已启动")
            try:
                sb.open("https://api.ip.sb/ip")
                print(f"🌐 当前出口真实 IP: {sb.get_text('body')}")
            except Exception:
                pass

            if login(sb):
                print("\n✅ 登录成功，正在处理服务器续期...")
                success, info = visit_server(sb)
                if success:
                    extra = f"服务器: {info['server_name']}\nID: {info['server_id']}"
                    send_tg_message("✅", "续期成功", extra)
                else:
                    error_msg = info.get('error', '未知错误')
                    print(f"❌ 访问服务器失败: {error_msg}")
                    extra = f"错误: {error_msg}"
                    if 'server_id' in info:
                        extra += f"\n服务器ID: {info['server_id']}"
                    send_tg_message("❌", "续期失败", extra)
            else:
                print("\n❌ 登录失败，终止该账号的后续续期操作。")
                send_tg_message("❌", "登录失败", "")

        if index < len(accounts) - 1:
            print("⏳ 等待 10 秒后处理下一个账号...")
            time.sleep(10)


if __name__ == "__main__":
    main()
