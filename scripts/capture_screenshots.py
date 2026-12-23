"""对运行中的演示版（默认 8502）与可选正式版（8501）做只读巡检并输出最终截图。

用法：先启动 `scripts/run_demo.ps1 -NoBrowser`，再运行：
  .venv\\Scripts\\python.exe scripts\\capture_screenshots.py [--with-production]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

PROJECT_ROOT = Path(__file__).resolve().parents[1]
OUT = PROJECT_ROOT / "artifacts" / "screenshots"
BASE = "http://127.0.0.1:8502"
PROD_BASE = "http://127.0.0.1:8501"
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"


def scroll_top(page: Page) -> None:
    page.evaluate(
        """() => {
          window.scrollTo(0, 0);
          for (const el of document.querySelectorAll('*')) {
            const s = getComputedStyle(el);
            if ((s.overflowY === 'auto' || s.overflowY === 'scroll') && el.scrollHeight > el.clientHeight + 20) {
              el.scrollTop = 0;
            }
          }
        }"""
    )
    page.wait_for_timeout(400)


def open_page(browser, page_key: str, height: int = 1300, base: str | None = None):
    page = browser.new_page(viewport={"width": 1500, "height": height})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{base or BASE}/?page={page_key}", wait_until="networkidle", timeout=60000)
    page.wait_for_timeout(3800)
    return page, errors


def goto_nav(page: Page, label: str) -> None:
    page.locator('label[data-testid="stRadioOption"]').filter(has_text=label).click()
    page.wait_for_timeout(2800)
    scroll_top(page)


def save(page: Page, name: str, checks: list[str] | None = None) -> dict:
    body = page.locator("body").inner_text()
    compact = "".join(body.split())
    missing = [s for s in (checks or []) if "".join(s.split()) not in compact]
    leaks = [token for token in ("</div>", "<div class=", "</span>") if token in body]
    path = OUT / name
    page.screenshot(path=str(path), full_page=False)
    print(f"  saved {name} ({path.stat().st_size // 1024} KB) missing={missing} leaks={leaks}")
    return {"file": name, "checks": checks or [], "missing": missing, "leaks": leaks}


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    report: list[dict] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROME, headless=True, args=["--no-sandbox"])

        # 1. 工作台
        page, errors = open_page(browser, "home", height=2200)
        report.append(save(page, "01_dashboard.png", ["已归档材料", "22", "2026 年度可申报", "待人工复核", "十二类底库", "最近入档", "继续整理"]))
        assert not errors, errors
        page.close()

        # 2. 智能归档
        page, errors = open_page(browser, "intake", height=1260)
        report.append(save(page, "02_intake.png", ["上传材料", "开始识别并进入复核台", "选择或拖入材料"]))
        assert not errors, errors
        page.close()

        # 3. 人工复核（待复核队列、缩略图与表单位于首屏）
        page, errors = open_page(browser, "review", height=1420)
        report.append(save(page, "03_review.png", ["AI 只提建议，最后一步由您确认", "指导学生技能大赛获奖证书", "人工核对与修订"]))
        assert not errors, errors
        page.close()

        # 4. 年度业绩（导出前：可申报 10 项，1 项跨年封存）
        page, errors = open_page(browser, "annual", height=1900)
        report.append(save(page, "04_annual.png", ["年度业绩", "可申报成果", "10", "年度已封存", "选择纳入本次申报包的成果"]))
        assert not errors, errors
        page.close()

        # 5. 职称评聘（硬性条件 11/11 已达标；参考条件单列；示例规则显式声明）
        page, errors = open_page(browser, "title", height=1500)
        report.append(save(page, "05_title.png", ["职称评聘", "当前为示例规则 / 非官方政策", "硬性条件已达标", "硬性条件 11/11 已全部达标 · 可申报", "参考条件（可选加分）"]))
        assert not errors, errors
        # 5b. 全周期材料与 23 项对照视图
        page.locator('label[data-testid="stRadioOption"]').filter(has_text="23 项评聘表对照").click()
        page.wait_for_timeout(2200)
        scroll_top(page)
        report.append(save(page, "05b_title_23_matrix.png", ["23 项评聘表对照", "依据《专业技术职务评聘表》23 项栏目"]))
        page.close()

        # 6. 材料底库
        page, errors = open_page(browser, "library", height=1320)
        report.append(save(page, "06_library.png", ["材料底库", "共 22 份材料", "材料详情"]))
        assert not errors, errors
        page.close()

        # 7. 历史盘漏斗（启用真实运行时后，后台心跳在线）
        page, errors = open_page(browser, "funnel", height=1400)
        report.append(save(page, "07_funnel.png", ["历史盘漏斗", "原盘只读 · 只复制不移动 · 白名单外不访问", "三层漏斗与安全边界", "扫描设置", "最近一次扫描", "已完成"]))
        assert not errors, errors
        page.close()

        # 8. 收件箱与企微
        page, errors = open_page(browser, "inbox", height=1350)
        report.append(save(page, "08_inbox.png", ["收件箱与微信", "本地收件箱", "收件箱目录与监听状态", "监听进程", "运行中"]))
        assert not errors, errors
        page.get_by_role("tab").nth(1).click()
        page.wait_for_timeout(2000)
        scroll_top(page)
        report.append(save(page, "08b_inbox_wecom.png", ["企业微信自动回调", "企业微信配置", "四步接入企业微信"]))
        page.close()

        # 9. 画像与规则（通过职称页“编辑/查看规则”进入自动定位规则）
        page, errors = open_page(browser, "settings", height=1400)
        report.append(save(page, "09_settings.png", ["画像与规则", "目标申报人画像", "完整度 5/5"]))
        assert not errors, errors
        page.get_by_role("tab", name="评审规则").click()
        page.wait_for_timeout(1800)
        scroll_top(page)
        report.append(save(page, "09b_settings_rules.png", ["评审规则", "示例模板 / 非官方政策", "规则类型与字段约定", "规则 YAML 内容"]))
        page.get_by_role("tab", name="存储与备份").click()
        page.wait_for_timeout(1500)
        scroll_top(page)
        report.append(save(page, "09c_settings_storage.png", ["存储与备份", "材料库根目录", "百度网盘"]))
        page.close()

        # 10. AI 与系统
        page, errors = open_page(browser, "system", height=1400)
        report.append(save(page, "10_system.png", ["AI 增强与系统运行状态", "AI 增强配置", "当前生效状态（已保存）"]))
        assert not errors, errors
        page.get_by_role("tab", name="系统诊断").click()
        page.wait_for_timeout(1800)
        scroll_top(page)
        report.append(save(page, "10b_system_diagnostics.png", ["系统诊断", "本地库", "调度器", "收件箱监听"]))
        page.close()

        # 11. 430px 移动端：书脊自动收起，展开按钮可见，封面与总账条按单列重排
        page = browser.new_page(viewport={"width": 430, "height": 1050})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(f"{BASE}/?page=home", wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(3800)
        report.append(save(page, "13_mobile_home.png", ["把多年的材料，", "已归档材料", "待人工复核"]))
        report[-1]["expand_button"] = page.locator('button[data-testid="stExpandSidebarButton"]').count()
        report[-1]["mobile_overflow"] = page.evaluate("() => document.documentElement.scrollWidth > window.innerWidth")
        assert not errors, errors
        page.close()

        # 12. 可选：默认正式库首次启动（需 8501 已启动、仍是空库）
        if "--with-production" in sys.argv:
            page, errors = open_page(browser, "home", height=1600, base=PROD_BASE)
            report.append(save(page, "00_production_first_run.png", ["晚上好，欢迎使用师材", "待立卷", "还差一个立卷人姓名", "从第一份材料开始"]))
            assert not errors, errors
            page.close()

        browser.close()
    (OUT / "capture_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    bad = [r for r in report if r["missing"] or r.get("leaks") or r.get("expand_button") == 0 or r.get("mobile_overflow")]
    print("DONE", len(report), "screenshots; missing checks:", bad)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
