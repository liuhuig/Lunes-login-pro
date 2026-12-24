#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import time
import subprocess
import requests
import re
from seleniumbase import SB

# 从环境变量获取账号密码和 TG 配置（保留用作兼容单账号）
EMAIL        = os.environ.get("LUNES_EMAIL") or ""     # 登录邮箱
PASSWORD     = os.environ.get("LUNES_PASSWORD") or ""  # 登录密码
TG_CHAT_ID   = os.environ.get("TG_CHAT_ID") or ""      # chat id,可选
TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN") or ""    # bot token,可选

LOGIN_URL = "https://betadash.lunes.host/login?next=/"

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


#  js注入脚本
_EXPAND_JS = """
(function() {
    var ts = document.querySelector('input[name="cf-turnstile-response"]');
    if (!ts) return 'no-turnstile';
    var el = ts;
    for (var i = 0; i < 20; i++) {
        el = el.parentElement;
        if (!el) break;
        var s = window.getComputedStyle(el);
        if (s.overflow === 'hidden' || s.overflowX === 'hidden' || s.overflowY === 'hidden')
            el.style.overflow = 'visible';
        el.style.minWidth = 'max-content';
    }
    document.querySelectorAll('iframe').forEach(function(f){
        if (f.src && f.src.includes('challenges.cloudflare.com')) {
            f.style.width = '300px'; f.style.height = '65px';
            f.style.minWidth = '300px'; f.style.visibility = 'visible';
            f.style.opacity = '1';
        }
    });
    return 'done';
})()
"""

_EXISTS_JS = """
(function(){
    return document.querySelector('input[name="cf-turnstile-response"]') !== null;
})()
"""

_SOLVED_JS = """
(function(){
    var i = document.querySelector('input[name="cf-turnstile-response"]');
    return !!(i && i.value && i.value.length > 20);
})()
"""

_COORDS_JS = """
(function(){
    var iframes = document.querySelectorAll('iframe');
    for (var i = 0; i < iframes.length; i++) {
        var src = iframes[i].src || '';
        if (src.includes('cloudflare') || src.includes('turnstile') || src.includes('challenges')) {
            var r = iframes[i].getBoundingClientRect();
            if (r.width > 0 && r.height > 0)
                return {cx: Math.round(r.x + 30), cy: Math.round(r.y + r.height / 2)};
        }
    }
    var inp = document.querySelector('input[name="cf-turnstile-response"]');
    if (inp) {
        var p = inp.parentElement;
        for (var j = 0; j < 5; j++) {
            if (!p) break;
            var r = p.getBoundingClientRect();
            if (r.width > 100 && r.height > 30)
                return {cx: Math.round(r.x + 30), cy: Math.round(r.y + r.height / 2)};
            p = p.parentElement;
        }
    }
    return null;
})()
"""

_WININFO_JS = """
(function(){
    return {
        sx: window.screenX || 0,
        sy: window.screenY || 0,
        oh: window.outerHeight,
        ih: window.innerHeight
    };
})()
"""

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

def _activate_window():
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

def _xdotool_click(x: int, y: int):
    _activate_window()
    try:
        subprocess.run(["xdotool", "mousemove", "--sync", str(x), str(y)],
                       timeout=3, stderr=subprocess.DEVNULL)
        time.sleep(0.15)
        subprocess.run(["xdotool", "click", "1"],
                       timeout=2, stderr=subprocess.DEVNULL)
    except Exception:
        os.system(f"xdotool mousemove {x} {y} click 1 2>/dev/null")

def _click_turnstile(sb):
    try:
        coords = sb.execute_script(_COORDS_JS)
    except Exception as e:
        print(f"⚠️ 获取 Turnstile 坐标失败: {e}")
        return
    if not coords:
        print("⚠️ 无法定位 Turnstile 坐标")
        return

    try:
        wi = sb.execute_script(_WININFO_JS)
    except Exception:
        wi = {"sx": 0, "sy": 0, "oh": 800, "ih": 768}

    bar = wi["oh"] - wi["ih"]
    ax  = coords["cx"] + wi["sx"]
    ay  = coords["cy"] + wi["sy"] + bar

    print(f"🖱️ 尝试点击 Turnstile ({ax}, {ay})")
    _xdotool_click(ax, ay)


def handle_turnstile(sb) -> bool:
    print("🔍 处理 Cloudflare Turnstile 验证...")
    time.sleep(2)
    if sb.execute_script(_SOLVED_JS):
        print("✅ 已静默通过")
        return True

    for _ in range(3):
        try:
            sb.execute_script(_EXPAND_JS)
        except Exception:
            pass
        time.sleep(0.5)

    for attempt in range(6):
        if sb.execute_script(_SOLVED_JS):
            print(f"✅ Turnstile 通过（第 {attempt + 1} 次尝试）")
            return True
        try:
            sb.execute_script(_EXPAND_JS)
        except Exception:
            pass
        time.sleep(0.3)
        _click_turnstile(sb)

        for _ in range(8):
            time.sleep(0.5)
            if sb.execute_script(_SOLVED_JS):
                print(f"✅ Turnstile 通过（第 {attempt + 1} 次尝试）")
                return True

        print(f"  ⚠️ 第 {attempt + 1} 次未通过，重试...")

    print("  ❌ Turnstile 6 次均失败")
    return False


def login(sb) -> bool:
    print(f"🌐 打开登录页面: {LOGIN_URL}")
    sb.uc_open_with_reconnect(LOGIN_URL, reconnect_time=5)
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

    print(f"📧 填写邮箱...")
    js_fill_input(sb, 'input[name="email"]', EMAIL)
    time.sleep(0.3)

    print("🔑 填写密码...")
    js_fill_input(sb, 'input[name="password"]', PASSWORD)
    time.sleep(1)

    if sb.execute_script(_EXISTS_JS):
        if not handle_turnstile(sb):
            print("❌ 登录界面的 Turnstile 验证失败")
            sb.save_screenshot("login_turnstile_fail.png")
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


def _js_safe(sb, script, default=None):
    try:
        res = sb.execute_script(script)
        return default if res is None else res
    except Exception:
        return default


def _dismiss_announcement_popup(sb) -> bool:
    """关闭 Lunes 控制面板登录后的公告弹窗 (<dialog class="announcement-dialog">)。"""
    closed = False
    for _ in range(5):
        clicked = _js_safe(sb, """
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
    if _js_safe(sb, _AD_VIGNETTE_DETECT_JS, False):
        return True
    if _js_safe(sb, _AD_VIGNETTE_BIG_IFRAME_JS, False):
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
    if _js_safe(sb, _AD_VIGNETTE_CLOSE_JS, False):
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
            except Exception:
                pass
            time.sleep(3)
            _dismiss_announcement_popup(sb)
            try:
                sb.open(expected_url)
                sb.wait_for_ready_state_complete()
            except Exception as e:
                print(f"⚠️ 打开服务器页异常: {e}")
            time.sleep(3)
        else:
            # 尚未跳转完成，等待或直接打开目标服务器 URL
            time.sleep(2)
            if attempt >= 1 and _normalize_url(sb.get_current_url()) != expected_url:
                print(f"🔄 页面未自动跳转, 直接访问目标服务器页: {expected_url}")
                try:
                    sb.open(expected_url)
                    sb.wait_for_ready_state_complete()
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

    global EMAIL, PASSWORD
    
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
    sb_kwargs = {"uc": True, "headless": False}
    
    if is_proxy:
        # ✅ 正确读取代理环节，修复之前的断网问题
        proxy_str = os.environ.get("PROXY_SERVER", "socks5://127.0.0.1:1080")
        print(f"🔗 挂载代理: {proxy_str}")
        sb_kwargs["proxy"] = proxy_str
    else:
        print("🌐 未使用代理，直连访问")

    # 遍历账号依次执行
    for index, acc in enumerate(accounts):
        EMAIL = acc.get("email", "")
        PASSWORD = acc.get("password", "")

        print(f"\n" + "="*45)
        print(f"🚀 开始处理账号 [{index+1}/{len(accounts)}]: {EMAIL}")
        print("="*45)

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
