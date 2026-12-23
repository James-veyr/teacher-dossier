"""「师材」视觉系统：案卷 / 纸面 / 印章。

设计方向：把系统做成一位高校教师的私人材料案卷。
- 书脊：墨蓝布面（#173A47），右缘一道朱砂装订线；00—09 卷目。
- 纸面：冷灰绿桌面（#E7EAE2）+ 宣白案卷纸（#FAF7EE）；卡片是纸页而不是 SaaS 气泡。
- 印章：朱砂只用于“在案 / 待核”印章与关键操作；同色只在这里有分量。
- 字体：卷首、栏题、卡题用华文中宋（官方文书气质）；正文与表单用 Noto Sans SC；
  数字用 Bahnschrift；封面立卷人签名用行楷，作为唯一的手写笔迹。
- 唯一的重视觉是首页案卷封面与印章；其余版面退后，让材料说话。
"""

from __future__ import annotations

import streamlit as st

THEME_CSS = r"""
:root {
  /* —— 核心底色 —— */
  --sc-ink: #173A47;
  --sc-ink-deep: #102B37;
  --sc-ink-soft: #2D4C57;
  --sc-ground: #E7EAE2;
  --sc-sheet: #FAF7EE;
  --sc-sheet-2: #F0EEE3;
  --sc-line: #C9C7B8;
  --sc-line-strong: #A9AB9C;
  --sc-line-soft: #DDDBCE;
  --sc-text: #2B3F42;
  --sc-muted: #50625D;
  --sc-jade: #416B5B;
  --sc-jade-deep: #2D5447;
  --sc-jade-soft: #DFEADF;
  --sc-ochre: #7D541B;
  --sc-ochre-soft: #F2E7D1;
  --sc-blue: #2D5D73;
  --sc-blue-soft: #DFE9EC;
  --sc-cinnabar: #B03B29;
  --sc-cinnabar-deep: #8D2C1F;
  --sc-cinnabar-soft: #F1DED7;

  --sc-display: "STZhongsong", "Noto Serif SC", "FangSong", "STFangsong", "SimSun", serif;
  --sc-serif: "Noto Serif SC", "STZhongsong", "FangSong", serif;
  --sc-ui: "Noto Sans SC", "Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", sans-serif;
  --sc-num: "Bahnschrift", "Noto Sans SC", "Microsoft YaHei UI", sans-serif;
  --sc-hand: "STXingkai", "KaiTi", "STKaiti", cursive;

  /* —— 兼容旧页面内联样式使用的变量名（值已换到新色板） —— */
  --sc-teal: #245B66;
  --sc-teal-2: #2D6B74;
  --sc-teal-deep: #163F4A;
  --sc-teal-ink: #173E45;
  --sc-mint: #E1EBE5;
  --sc-mint-soft: #EDF2EC;
  --sc-amber: #7D541B;
  --sc-amber-bg: #F2E7D1;
  --sc-red: #B03B29;
  --sc-red-bg: #F1DED7;
  --sc-blue-bg: #DFE9EC;
  --sc-bg: #E7EAE2;
  --sc-card: #FAF7EE;
  --sc-shadow: 4px 4px 0 rgba(23, 58, 71, .08);
  --sc-radius: 4px;
}

html { font-size: 16px; }
html, body {
  font-family: var(--sc-ui);
  color: var(--sc-text);
  -webkit-font-smoothing: antialiased;
  text-rendering: optimizeLegibility;
}
body { background: var(--sc-ground); }
::selection { background: #D6E0D7; color: var(--sc-ink); }
a { color: var(--sc-teal); text-underline-offset: 3px; }
input::placeholder, textarea::placeholder { color: var(--sc-muted) !important; opacity: 1 !important; }
button, input, textarea, select { font-family: inherit; }
:focus-visible { outline: 2px solid var(--sc-cinnabar); outline-offset: 2px; }

[data-testid="stIconMaterial"] {
  font-family: "Material Symbols Rounded", "Material Icons", sans-serif !important;
  font-style: normal;
  font-weight: normal;
  line-height: 1;
  letter-spacing: normal;
  text-transform: none;
  white-space: nowrap;
  word-wrap: normal;
  direction: ltr;
  -webkit-font-smoothing: antialiased;
}

/* ---------------- Streamlit shell ---------------- */
.stApp, [data-testid="stAppViewContainer"] {
  font-family: var(--sc-ui);
  background: var(--sc-ground);
  color: var(--sc-text);
}
.stApp {
  background-color: var(--sc-ground);
  background-image:
    linear-gradient(90deg, rgba(23, 58, 71, .028) 1px, transparent 1px),
    linear-gradient(0deg, rgba(23, 58, 71, .022) 1px, transparent 1px);
  background-size: 36px 36px;
}
[data-testid="stHeader"] { background: transparent; height: 0; min-height: 0; }
[data-testid="stToolbar"] { right: 1.1rem; top: .55rem; }
[data-testid="stAppDeployButton"], .stAppDeployButton { display: none !important; }
[data-testid="stDecoration"] { display: none; }
button[data-testid="stExpandSidebarButton"] {
  position: fixed !important;
  top: 8px !important;
  left: 8px !important;
  z-index: 9999 !important;
  width: 44px !important;
  height: 44px !important;
  padding: 0 !important;
  display: inline-flex !important;
  align-items: center;
  justify-content: center;
  background: var(--sc-sheet) !important;
  color: var(--sc-ink) !important;
  border: 1px solid var(--sc-line-strong) !important;
  border-radius: 2px !important;
  box-shadow: 2px 2px 0 rgba(23, 58, 71, .14) !important;
}
[data-testid="stMainBlockContainer"], .block-container {
  max-width: 1480px;
  padding: 2.35rem 2.7rem 3.6rem 2.75rem;
}

/* ---------------- Sidebar / cloth spine ---------------- */
section[data-testid="stSidebar"] {
  width: 254px !important;
  min-width: 254px !important;
  background-color: var(--sc-ink);
  background-image:
    repeating-linear-gradient(0deg, transparent 0, transparent 4px, rgba(250, 247, 238, .028) 4px, rgba(250, 247, 238, .028) 5px),
    linear-gradient(90deg, transparent calc(100% - 4px), var(--sc-cinnabar) calc(100% - 4px));
  border-right: 1px solid var(--sc-ink-deep);
  box-shadow: 6px 0 0 rgba(23, 58, 71, .09);
}
section[data-testid="stSidebar"] > div { width: 254px !important; padding-top: 0; }
section[data-testid="stSidebar"] [data-testid="stSidebarContent"] { padding: 1.25rem 1.2rem 1.3rem 1.15rem; }
section[data-testid="stSidebar"] [data-testid="stSidebarCollapseButton"],
section[data-testid="stSidebar"] [data-testid="stSidebarCollapseButton"] button { color: rgba(250, 247, 238, .78); }
section[data-testid="stSidebar"] hr { border-color: rgba(250, 247, 238, .13); margin: .8rem 0; }

.sc-brand { display: flex; align-items: center; gap: 12px; padding: 2px 4px 16px 3px; margin-bottom: 16px; border-bottom: 1px solid rgba(250, 247, 238, .16); }
.sc-brand-seal {
  width: 49px; height: 49px; flex: 0 0 49px;
  display: flex; flex-direction: column; align-items: center; justify-content: center;
  background: var(--sc-cinnabar); color: #FBF2E3;
  font-family: var(--sc-display); font-size: 1.1rem; font-weight: 700; line-height: 1.04;
  border: 1px solid #D58D7A; border-radius: 2px;
  box-shadow: inset 0 0 0 3px var(--sc-cinnabar), inset 0 0 0 4px rgba(251, 242, 227, .5);
  transform: rotate(-2deg);
}
.sc-brand-name { font-family: var(--sc-display); font-size: 1.72rem; font-weight: 700; letter-spacing: .15em; line-height: 1.1; color: var(--sc-sheet); }
.sc-brand-sub { color: rgba(250, 247, 238, .78); font-size: .78rem; letter-spacing: .13em; margin-top: 5px; white-space: nowrap; }

.sc-side-card {
  position: relative;
  background: var(--sc-sheet);
  color: var(--sc-ink);
  border: 1px solid #C7C1AC;
  border-radius: 2px;
  padding: 11px 12px 11px 13px;
  margin: 0 0 18px 0;
  transform: rotate(-1deg);
  box-shadow: 3px 3px 0 rgba(0, 0, 0, .28);
}
.sc-side-card::before {
  content: "";
  position: absolute; top: 0; left: 12px; width: 38px; height: 3px;
  background: var(--sc-cinnabar);
}
.sc-side-label { font-size: .78rem; font-weight: 600; letter-spacing: .15em; color: var(--sc-muted); margin-bottom: 5px; }
.sc-side-name { display: flex; justify-content: space-between; align-items: center; gap: 8px; font-size: .96rem; font-weight: 700; color: var(--sc-ink); }
.sc-side-person { display: inline-flex; align-items: center; gap: 7px; min-width: 0; }
.sc-side-meta { color: #596A64; font-size: .78rem; line-height: 1.65; margin-top: 5px; word-break: break-word; }
.sc-side-dot { width: 6px; height: 6px; border-radius: 50%; flex: 0 0 6px; display: inline-block; background: var(--sc-jade); }
.sc-side-dot.off { background: var(--sc-ochre); }
.sc-side-stamp {
  flex: 0 0 auto; display: inline-block; padding: 1px 5px;
  border: 1px solid var(--sc-cinnabar); border-radius: 1px;
  font-family: var(--sc-display); font-size: .78rem; font-weight: 700; letter-spacing: .05em;
  color: var(--sc-cinnabar); white-space: nowrap; transform: rotate(2deg);
}
.sc-side-stamp--ok { border-color: var(--sc-jade); color: var(--sc-jade-deep); }
.sc-side-stamp--todo { border-color: var(--sc-cinnabar); color: var(--sc-cinnabar); }

.sc-nav-label { font-family: var(--sc-display); font-size: .78rem; font-weight: 700; letter-spacing: .36em; color: rgba(250, 247, 238, .74); padding: 0 5px 7px 5px; }
section[data-testid="stSidebar"] div[data-testid="stRadioGroup"] { gap: 3px; display: flex; flex-direction: column; }
section[data-testid="stSidebar"] label[data-testid="stRadioOption"] {
  display: flex; align-items: center; width: 100%; margin: 0;
  min-height: 2.75rem; box-sizing: border-box;
  padding: 9px 10px 9px 10px;
  border-left: 3px solid transparent;
  border-radius: 2px 9px 9px 2px;
  transition: background-color .13s ease, color .13s ease;
  cursor: pointer;
}
section[data-testid="stSidebar"] label[data-testid="stRadioOption"]:hover { background: rgba(250, 247, 238, .075); }
section[data-testid="stSidebar"] label[data-testid="stRadioOption"] > div > div:first-child { display: none !important; }
section[data-testid="stSidebar"] label[data-testid="stRadioOption"] p {
  color: rgba(229, 238, 233, .78) !important;
  font-size: .85rem !important;
  font-weight: 500 !important;
  letter-spacing: .04em;
  line-height: 1.5;
  font-variant-numeric: tabular-nums;
}
section[data-testid="stSidebar"] label[data-testid="stRadioOption"][data-selected="true"],
section[data-testid="stSidebar"] label[data-testid="stRadioOption"]:has(input:checked) {
  background: var(--sc-sheet);
  border-left-color: var(--sc-cinnabar);
  border-radius: 1px 10px 10px 1px;
  box-shadow: 2px 2px 0 rgba(0, 0, 0, .28);
}
section[data-testid="stSidebar"] label[data-testid="stRadioOption"][data-selected="true"] p,
section[data-testid="stSidebar"] label[data-testid="stRadioOption"]:has(input:checked) p {
  color: var(--sc-ink) !important;
  font-weight: 700 !important;
}
.sc-side-engine { margin-top: 22px; padding: 14px 4px 0 4px; border-top: 1px solid rgba(250, 247, 238, .16); }
.sc-side-engine .sc-side-label { color: rgba(250, 247, 238, .74); font-family: var(--sc-ui); font-size: .78rem; letter-spacing: .16em; }
.sc-side-engine-row { display: flex; align-items: center; gap: 7px; color: #EEF0E5; font-size: .8rem; font-weight: 600; }
.sc-side-engine .sc-side-meta { color: rgba(250, 247, 238, .78); font-size: .78rem; line-height: 1.7; margin-top: 6px; }
.sc-side-foot { margin-top: 17px; padding: 11px 4px 0 4px; border-top: 1px solid rgba(250, 247, 238, .13); color: rgba(250, 247, 238, .74); font-size: .78rem; line-height: 1.8; letter-spacing: .01em; }

/* ---------------- Typography ---------------- */
h1, h2, h3, h4, h5 { color: var(--sc-ink) !important; font-family: var(--sc-display) !important; letter-spacing: .015em; }
h1 { font-size: 2rem !important; font-weight: 700 !important; }
h2 { font-size: 1.5rem !important; font-weight: 700 !important; }
h3 { font-size: 1.2rem !important; font-weight: 700 !important; }
p, li { line-height: 1.78; }
strong { font-weight: 700; }
.stApp .stMarkdown, .stApp [data-testid="stMarkdownContainer"] { font-family: var(--sc-ui); }
.stApp label, .stApp [data-testid="stWidgetLabel"] p { font-family: var(--sc-ui); }
.stApp [data-testid="stMarkdownContainer"] p, .stApp [data-testid="stMarkdownContainer"] li { font-family: var(--sc-ui); }

/* ---------------- Page masthead ---------------- */
.sc-page-head { display: flex; align-items: flex-end; justify-content: space-between; gap: 28px; margin: 0 0 13px 0; }
.sc-page-headmain { min-width: 0; }
.sc-folio { display: flex; align-items: center; gap: 9px; margin: 0 0 15px 0; }
.sc-folio-no {
  display: inline-block; padding: 4px 6px 3px 6px; border-radius: 1px;
  background: var(--sc-ink); color: var(--sc-sheet);
  font-family: var(--sc-num); font-size: .78rem; font-weight: 600; line-height: 1; letter-spacing: .08em;
}
.sc-folio-label { font-family: var(--sc-ui); font-size: .78rem; font-weight: 650; letter-spacing: .16em; color: var(--sc-ink-soft); }
.sc-title {
  font-family: var(--sc-display); font-size: clamp(2.05rem, 2.85vw, 2.85rem) !important; font-weight: 700;
  line-height: 1.24; letter-spacing: .012em; color: var(--sc-ink); margin: 0; max-width: 29ch; text-wrap: balance;
}
.sc-subtitle { margin: 12px 0 0 0; max-width: 74ch; color: #50635F; font-size: .91rem; line-height: 1.86; }
.sc-head-meta { display: flex; flex-wrap: wrap; gap: 6px; justify-content: flex-end; padding-bottom: 5px; flex: 0 0 auto; max-width: 42%; }
.sc-head-rule { height: 6px; border-top: 1px solid var(--sc-ink); border-bottom: 1px solid var(--sc-line-strong); margin: 0 0 24px 0; }

/* ---------------- Section heads ---------------- */
.sc-section-head { display: flex; align-items: flex-end; justify-content: space-between; gap: 16px; margin: 30px 0 13px 0; padding-top: 12px; border-top: 1px solid var(--sc-line); }
.sc-section-main { min-width: 0; }
.sc-section-title { font-family: var(--sc-display); font-size: 1.46rem !important; font-weight: 700; color: var(--sc-ink); margin: 0; letter-spacing: .02em; line-height: 1.35; }
.sc-section-sub { color: var(--sc-muted); font-size: .78rem; margin-top: 5px; line-height: 1.7; }
.sc-section-right { flex: 0 0 auto; display: flex; align-items: center; gap: 6px; padding-bottom: 3px; }

/* ---------------- Ledger strip (metric register) ---------------- */
.sc-metrics {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  background: var(--sc-sheet);
  border-top: 2px solid var(--sc-ink);
  border-bottom: 1px solid var(--sc-line-strong);
  border-left: 1px solid var(--sc-line);
  border-right: 1px solid var(--sc-line);
  border-radius: 2px;
  box-shadow: 3px 3px 0 rgba(23, 58, 71, .07);
  margin: 0 0 8px 0;
}
.sc-metrics--5 { grid-template-columns: repeat(5, minmax(0, 1fr)); }
.sc-metric { position: relative; min-width: 0; padding: 16px 20px 14px 20px; border-left: 1px solid var(--sc-line); }
.sc-metric:first-child { border-left: none; }
.sc-metric-label { display: flex; align-items: center; gap: 8px; font-family: var(--sc-display); font-size: .95rem; font-weight: 700; letter-spacing: .04em; color: var(--sc-ink); line-height: 1.5; }
.sc-metric-label::before { content: ""; flex: 0 0 6px; width: 6px; height: 6px; background: var(--sc-jade); }
.sc-metric[data-tone="amber"] .sc-metric-label::before { background: var(--sc-ochre); }
.sc-metric[data-tone="blue"] .sc-metric-label::before { background: var(--sc-blue); }
.sc-metric[data-tone="red"] .sc-metric-label::before { background: var(--sc-cinnabar); }
.sc-metric[data-tone="slate"] .sc-metric-label::before { background: var(--sc-line-strong); }
.sc-metric[data-tone="teal"] .sc-metric-label::before { background: var(--sc-jade); }
.sc-metric-value { font-family: var(--sc-num); font-size: 2.65rem; line-height: 1.08; font-weight: 600; color: var(--sc-ink); letter-spacing: -.01em; margin-top: 9px; }
.sc-metric-value small { font-family: var(--sc-ui); font-size: .78rem; font-weight: 500; color: var(--sc-muted); letter-spacing: 0; margin-left: 5px; }
.sc-metric-foot { font-size: .78rem; color: var(--sc-muted); margin-top: 8px; padding-top: 7px; border-top: 1px dotted var(--sc-line); line-height: 1.55; }
.sc-metrics--5 .sc-metric { padding: 14px 14px 12px 14px; }
.sc-metrics--5 .sc-metric-value { font-size: 2.15rem; }

/* ---------------- Cover (home only) ---------------- */
.sc-cover {
  position: relative; overflow: hidden;
  background: var(--sc-sheet);
  border: 1px solid var(--sc-line-strong); border-top: 5px solid var(--sc-ink);
  border-radius: 2px;
  box-shadow: 8px 8px 0 #CDD0C2;
  padding: 20px 34px 28px 40px;
  margin: 0 0 23px 0;
  color: var(--sc-ink);
}
.sc-cover::before { content: ""; position: absolute; top: 0; bottom: 0; left: 0; width: 6px; background: var(--sc-cinnabar); }
.sc-cover-top { display: flex; justify-content: space-between; align-items: center; gap: 18px; padding-bottom: 12px; border-bottom: 1px solid var(--sc-line); font-size: .78rem; color: var(--sc-muted); }
.sc-cover-greeting { color: var(--sc-ink-soft); font-weight: 600; letter-spacing: .02em; }
.sc-cover-date { font-family: var(--sc-num); font-size: .78rem; letter-spacing: .03em; color: var(--sc-muted); white-space: nowrap; }
.sc-cover-mode { display: inline-block; margin-left: 8px; padding: 2px 7px; border: 1px solid var(--sc-line-strong); border-radius: 1px; font-family: var(--sc-ui); font-size: .78rem; color: var(--sc-ink-soft); vertical-align: 1px; }
.sc-cover-body { display: grid; grid-template-columns: minmax(0, 1fr) 186px; gap: 26px; align-items: center; padding-top: 25px; }
.sc-cover-copy { min-width: 0; }
.sc-cover-type { font-family: var(--sc-ui); font-size: .78rem; font-weight: 600; letter-spacing: .24em; color: var(--sc-ink-soft); margin-bottom: 17px; }
.sc-cover-title { font-family: var(--sc-display); font-size: clamp(2.7rem, 3.85vw, 3.85rem) !important; line-height: 1.17 !important; letter-spacing: .015em; font-weight: 700; color: var(--sc-ink); margin: 0 0 16px 0; }
.sc-cover-lead { font-size: .95rem; line-height: 1.9; color: #455B58; max-width: 51ch; margin: 0 0 21px 0; }
.sc-cover-byline { display: flex; align-items: baseline; flex-wrap: wrap; gap: 10px; padding-top: 13px; border-top: 1px solid var(--sc-line); }
.sc-cover-sign-label { font-size: .78rem; color: var(--sc-muted); letter-spacing: .12em; }
.sc-cover-sign { font-family: var(--sc-hand); font-size: 2.15rem; line-height: 1; color: var(--sc-ink); padding: 0 4px; }
.sc-cover-org { font-size: .78rem; color: var(--sc-muted); margin-left: 4px; }
.sc-cover-seal { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 11px; }
.sc-stamp {
  width: 148px; height: 148px; flex: 0 0 auto;
  display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 2px;
  border: 3px double var(--sc-cinnabar); border-radius: 2px;
  color: var(--sc-cinnabar);
  background: rgba(241, 222, 215, .17);
  box-shadow: inset 0 0 0 4px var(--sc-sheet), inset 0 0 0 5px var(--sc-cinnabar);
  transform: rotate(-5deg);
  opacity: .94;
}
.sc-stamp-mark { font-family: var(--sc-ui); font-size: .78rem; font-weight: 700; letter-spacing: .24em; margin-right: -.24em; line-height: 1.5; }
.sc-stamp-big { font-family: var(--sc-display); font-size: 2.62rem; font-weight: 700; line-height: 1.02; letter-spacing: .08em; margin-right: -.08em; }
.sc-stamp-big--small { font-size: 1.82rem; letter-spacing: .05em; margin-right: -.05em; }
.sc-cover-seal-note { font-family: var(--sc-ui); font-size: .78rem; line-height: 1.75; color: var(--sc-muted); text-align: center; letter-spacing: .03em; }

/* ---------------- Cards / paper sheets ---------------- */
.sc-card {
  position: relative;
  background: var(--sc-sheet);
  border: 1px solid var(--sc-line);
  border-radius: 3px 13px 3px 3px;
  box-shadow: var(--sc-shadow);
  padding: 1.25rem 1.35rem;
  color: var(--sc-text);
}
.sc-card--flat { box-shadow: none; }
.sc-card--tint { background: var(--sc-sheet-2); }
.sc-card--teal {
  background-color: var(--sc-ink);
  background-image: repeating-linear-gradient(0deg, transparent 0, transparent 31px, rgba(250, 247, 238, .035) 31px, rgba(250, 247, 238, .035) 32px);
  border: 1px solid var(--sc-ink-deep);
  border-radius: 3px 16px 3px 3px;
  color: var(--sc-sheet);
  box-shadow: 5px 5px 0 rgba(16, 43, 55, .22);
}
.sc-card--teal .sc-kicker,
.sc-card--teal .sc-card-title,
.sc-card--teal .sc-card-text { color: var(--sc-sheet); }
.sc-card--teal .sc-card-sub { color: rgba(250, 247, 238, .67); }
.sc-card--teal .sc-pill { background: transparent; color: rgba(250, 247, 238, .8); border-color: rgba(250, 247, 238, .34); }
.sc-card--teal .sc-pill.slate { background: transparent; color: rgba(250, 247, 238, .82); border-color: rgba(250, 247, 238, .32); }
.sc-card--teal .sc-pill.amber { color: #F2D6AB; border-color: rgba(242, 214, 171, .5); background: rgba(146, 99, 33, .22); }
.sc-card-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; margin-bottom: 11px; }
.sc-card-title { font-family: var(--sc-display); font-size: 1.23rem; font-weight: 700; color: var(--sc-ink); margin: 0; line-height: 1.35; letter-spacing: .02em; }
h2.sc-card-title, h3.sc-card-title { font-size: 1.23rem !important; font-weight: 700 !important; line-height: 1.35; margin: 0; }
.sc-card-sub { color: var(--sc-muted); font-size: .78rem; margin-top: 4px; line-height: 1.65; }
.sc-card-text { color: var(--sc-text); font-size: .9rem; line-height: 1.78; }
.sc-kicker { font-family: var(--sc-display); font-size: .8rem; font-weight: 700; letter-spacing: .08em; color: var(--sc-ink-soft); margin: 0 0 7px 0; line-height: 1.4; text-transform: none; }

/* 导出结果：与首页封面呼应的深墨蓝“已归档回执” */
.sc-result {
  position: relative; overflow: hidden;
  background-color: var(--sc-ink);
  background-image: repeating-linear-gradient(0deg, transparent 0, transparent 31px, rgba(250, 247, 238, .032) 31px, rgba(250, 247, 238, .032) 32px);
  border: 1px solid var(--sc-ink-deep); border-left: 6px solid var(--sc-cinnabar);
  border-radius: 3px 18px 3px 3px;
  color: var(--sc-sheet);
  box-shadow: 6px 6px 0 rgba(16, 43, 55, .22);
  padding: 1.35rem 1.55rem 1.25rem 1.6rem;
  margin-bottom: 12px;
}
.sc-result-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; flex-wrap: wrap; }
.sc-result-copy { min-width: 0; flex: 1 1 480px; }
.sc-result-eyebrow { font-family: var(--sc-display); font-size: .8rem; font-weight: 700; letter-spacing: .1em; color: rgba(250, 247, 238, .64); margin-bottom: 7px; }
.sc-result-title { font-family: var(--sc-display); font-size: 1.66rem; font-weight: 700; color: var(--sc-sheet); line-height: 1.42; letter-spacing: .02em; }
.sc-result-meta { color: rgba(250, 247, 238, .68); font-size: .79rem; line-height: 1.82; margin-top: 5px; }
.sc-result-tags { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; padding-top: 3px; }
.sc-result .sc-pill { background: transparent; color: rgba(250, 247, 238, .8); border-color: rgba(250, 247, 238, .35); }
.sc-result .sc-pill.amber { color: #F2D6AB; border-color: rgba(242, 214, 171, .5); background: rgba(146, 99, 33, .22); }
.sc-result .sc-pill.slate { color: rgba(250, 247, 238, .84); border-color: rgba(250, 247, 238, .32); background: transparent; }
.sc-result-path { background: rgba(6, 22, 29, .28); border-left: 2px solid rgba(250, 247, 238, .18); border-radius: 2px; padding: 8px 11px; margin-top: 13px; color: rgba(250, 247, 238, .78); font-family: var(--sc-num); font-size: .78rem; line-height: 1.55; word-break: break-all; }
.sc-result-warn { margin-top: 9px; color: #F2D6AB; font-size: .78rem; line-height: 1.75; }
.sc-result-warn > div + div { margin-top: 3px; }

/* ---------------- Stamp pills ---------------- */
.sc-pill {
  display: inline-flex; align-items: center; gap: 5px;
  padding: 2px 8px 3px 8px;
  border-radius: 2px;
  border: 1px solid transparent;
  font-family: var(--sc-ui);
  font-size: .78rem; font-weight: 650; line-height: 1.45; letter-spacing: .02em;
  white-space: nowrap;
  background: var(--sc-sheet-2); color: var(--sc-muted);
}
.sc-pill.teal { background: var(--sc-jade-soft); color: var(--sc-jade-deep); border-color: rgba(65, 107, 91, .32); }
.sc-pill.amber { background: var(--sc-ochre-soft); color: #774F19; border-color: rgba(146, 99, 33, .32); }
.sc-pill.red { background: var(--sc-cinnabar-soft); color: var(--sc-cinnabar-deep); border-color: rgba(176, 59, 41, .32); }
.sc-pill.blue { background: var(--sc-blue-soft); color: #234B5D; border-color: rgba(45, 93, 115, .32); }
.sc-pill.slate { background: #ECEDE3; color: #4A5C56; border-color: rgba(94, 112, 107, .26); }
.sc-pill.dark { background: var(--sc-ink); color: var(--sc-sheet); border-color: var(--sc-ink); }
.sc-pill .dot { width: 4px; height: 4px; border-radius: 50%; background: currentColor; opacity: .8; }
.sc-sep { display: inline-block; margin: 0 5px; color: var(--sc-line-strong); font-family: var(--sc-num); }

/* ---------------- Callouts ---------------- */
.sc-callout {
  display: flex; gap: 11px; align-items: flex-start;
  padding: 12px 14px 12px 14px;
  margin: .5rem 0 1rem 0;
  border: 1px solid var(--sc-line);
  border-left: 3px solid var(--sc-jade);
  border-radius: 2px 10px 2px 2px;
  background: var(--sc-sheet);
  color: var(--sc-text);
  font-size: .85rem; line-height: 1.76;
  box-shadow: 2px 2px 0 rgba(23, 58, 71, .045);
}
.sc-callout .ico {
  flex: 0 0 24px; width: 24px; height: 24px; margin-top: 1px;
  display: inline-flex; align-items: center; justify-content: center;
  border: 1px solid currentColor; border-radius: 2px;
  font-family: var(--sc-display); font-weight: 700; font-size: .78rem;
  color: var(--sc-jade-deep); background: var(--sc-sheet-2);
}
.sc-callout strong { display: block; font-family: var(--sc-ui); font-size: .87rem; font-weight: 700; margin-bottom: 2px; color: var(--sc-ink); }
.sc-callout.warning { border-left-color: var(--sc-ochre); background: #F8F1E2; color: #5C4320; }
.sc-callout.warning .ico { color: var(--sc-ochre); background: var(--sc-sheet); }
.sc-callout.warning strong { color: #5B3C14; }
.sc-callout.error { border-left-color: var(--sc-cinnabar); background: #F8EAE3; color: #6B2A1F; }
.sc-callout.error .ico { color: var(--sc-cinnabar); background: var(--sc-sheet); }
.sc-callout.error strong { color: var(--sc-cinnabar-deep); }
.sc-callout.plain { border-left-color: var(--sc-ink-soft); background: var(--sc-sheet); color: var(--sc-text); }
.sc-callout.plain .ico { color: var(--sc-ink-soft); }
.sc-callout.plain strong { color: var(--sc-ink); }

/* ---------------- Empty states ---------------- */
.sc-empty {
  display: flex; align-items: flex-start; gap: 16px;
  text-align: left; padding: 24px 4px 24px 2px;
  border-top: 1px solid var(--sc-line); border-bottom: 1px solid var(--sc-line);
  border-radius: 0; background: transparent;
}
.sc-empty .emblem {
  width: 46px; height: 46px; flex: 0 0 46px; margin: 2px 0 0 0;
  display: flex; align-items: center; justify-content: center;
  border: 1px solid var(--sc-line-strong); border-left: 3px solid var(--sc-cinnabar);
  border-radius: 2px; background: var(--sc-sheet);
  font-family: var(--sc-display); font-size: 1.38rem; color: var(--sc-ink);
  box-shadow: 2px 2px 0 rgba(23, 58, 71, .07);
}
.sc-empty h3 { margin: 0 0 4px 0 !important; font-family: var(--sc-display); font-size: 1.32rem !important; font-weight: 700 !important; }
.sc-empty p { margin: 0; max-width: 64ch; color: var(--sc-muted); font-size: .84rem; line-height: 1.82; }

/* ---------------- Lists / ledgers ---------------- */
.sc-list { display: flex; flex-direction: column; gap: 0; }
.sc-list-row { display: flex; align-items: center; gap: 12px; padding: 11px 2px 10px 0; border-bottom: 1px solid var(--sc-line-soft); }
.sc-list-row:last-child { border-bottom: none; padding-bottom: 1px; }
.sc-list-row:first-child { padding-top: 3px; }
.sc-cat-tag {
  width: 34px; height: 30px; flex: 0 0 34px;
  display: inline-flex; align-items: center; justify-content: center;
  border: 1px solid var(--sc-line-strong); border-left: 2px solid var(--sc-ink);
  border-radius: 1px; background: var(--sc-sheet-2);
  color: var(--sc-ink); font-family: var(--sc-num); font-size: .78rem; font-weight: 600; letter-spacing: .03em;
}
.sc-list-main { min-width: 0; flex: 1; }
.sc-list-title { font-family: var(--sc-display); font-size: .93rem; font-weight: 600; letter-spacing: .01em; color: var(--sc-ink); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; line-height: 1.55; }
.sc-list-meta { color: var(--sc-muted); font-size: .78rem; margin-top: 3px; display: flex; gap: 0; flex-wrap: wrap; align-items: center; }
.sc-list-side { flex: 0 0 auto; color: var(--sc-muted); font-size: .78rem; text-align: right; line-height: 1.55; }
.sc-list-side strong { display: block; color: var(--sc-text); font-size: .78rem; font-weight: 600; margin-bottom: 2px; }
.sc-list-date { font-family: var(--sc-num); font-size: .78rem; letter-spacing: .02em; }
.sc-list-quiet { color: var(--sc-muted); font-size: .82rem; margin: 8px 0 2px 0; line-height: 1.7; }
.sc-dot { display: inline-block; font-size: 0; width: 5px; height: 5px; margin-right: 9px; background: var(--sc-cinnabar); vertical-align: 2px; }

/* ---------------- Category register bars ---------------- */
.sc-bars { display: flex; flex-direction: column; gap: 0; margin-top: 8px; }
.sc-bar-row { display: grid; grid-template-columns: 27px 94px 1fr 28px; gap: 9px; align-items: center; padding: 4px 0 3px 0; border-bottom: 1px solid var(--sc-line-soft); }
.sc-bar-row:last-child { border-bottom: none; }
.sc-bar-code { color: var(--sc-muted); font-size: .78rem; font-family: var(--sc-num); font-weight: 600; letter-spacing: .03em; }
.sc-bar-name { color: var(--sc-ink); font-family: var(--sc-display); font-size: .83rem; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.sc-bar-track { height: 14px; background: transparent; border-radius: 0; overflow: hidden; border-bottom: 1px solid var(--sc-line); display: flex; align-items: flex-end; }
.sc-bar-fill { height: 7px; border-radius: 0; background: var(--sc-jade); min-width: 0; }
.sc-bar-count { color: var(--sc-ink); font-size: .8rem; font-weight: 600; text-align: right; font-family: var(--sc-num); }

/* ---------------- Steps / quick entries / onboarding ---------------- */
.sc-steps { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 0; margin: 8px 0 22px 0; border-top: 1px solid var(--sc-line); border-bottom: 1px solid var(--sc-line); }
.sc-step { display: flex; align-items: center; gap: 8px; padding: 10px 12px; border-left: 1px solid var(--sc-line-soft); min-width: 0; }
.sc-step:first-child { border-left: none; padding-left: 2px; }
.sc-step-num { width: 22px; height: 22px; flex: 0 0 22px; display: inline-flex; align-items: center; justify-content: center; border: 1px solid var(--sc-ink); border-radius: 1px; background: var(--sc-sheet); color: var(--sc-ink); font-family: var(--sc-num); font-size: .78rem; font-weight: 600; }
.sc-step-label { font-size: .78rem; color: var(--sc-ink); font-weight: 600; line-height: 1.5; }
.sc-step-arrow { display: none; }

.sc-action-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; margin-top: 12px; }
.sc-action { display: flex; flex-direction: column; gap: 4px; text-decoration: none !important; border: 1px solid var(--sc-line); border-radius: 2px 10px 2px 2px; padding: 11px 12px; background: var(--sc-sheet); transition: background-color .13s ease; }
.sc-action:hover { background: var(--sc-sheet-2); border-color: var(--sc-line-strong); }
.sc-action-title { color: var(--sc-ink); font-size: .82rem; font-weight: 650; }
.sc-action-desc { color: var(--sc-muted); font-size: .78rem; line-height: 1.5; }

.sc-quick-card { display: flex; align-items: center; gap: 13px; padding: 13px 14px; min-height: 94px; border: 1px solid var(--sc-line); border-left: 3px solid var(--sc-ink); border-radius: 2px 10px 2px 2px; background: var(--sc-sheet); box-shadow: 2px 2px 0 rgba(23, 58, 71, .06); }
.sc-quick-mark { width: 42px; height: 48px; flex: 0 0 42px; display: flex; align-items: center; justify-content: center; border: 1px solid var(--sc-line); border-radius: 1px; background: var(--sc-sheet-2); color: var(--sc-cinnabar); font-family: var(--sc-display); font-size: 1.68rem; font-weight: 700; line-height: 1; }
.sc-quick-copy { min-width: 0; }
.sc-quick-title { font-family: var(--sc-display); font-weight: 700; font-size: 1.02rem; color: var(--sc-ink); line-height: 1.45; }
.sc-quick-desc { font-size: .78rem; color: var(--sc-muted); line-height: 1.6; margin-top: 3px; }

.sc-onboard-card { border-top: 3px solid var(--sc-ink); min-height: 152px; }
.sc-onboard-num { font-family: var(--sc-num); font-size: .78rem; font-weight: 600; color: var(--sc-cinnabar); letter-spacing: .08em; margin-bottom: 9px; }
.sc-onboard-title { font-family: var(--sc-display); font-size: 1.22rem; font-weight: 700; color: var(--sc-ink); line-height: 1.4; }
.sc-onboard-text { font-size: .82rem; line-height: 1.75; color: var(--sc-muted); margin: 9px 0 0 0; }

/* ---------------- Key-value / rule cards / audit ---------------- */
.sc-kv { display: flex; align-items: flex-start; justify-content: space-between; gap: 14px; padding: 7px 0; border-bottom: 1px dotted var(--sc-line); font-size: .82rem; }
.sc-kv:last-child { border-bottom: none; }
.sc-kv .k { color: var(--sc-muted); flex: 0 0 auto; }
.sc-kv .v { color: var(--sc-ink); font-weight: 550; text-align: right; word-break: break-word; }

.sc-rule-card {
  position: relative; background: var(--sc-sheet); border: 1px solid var(--sc-line); border-left: 3px solid var(--sc-line-strong);
  border-radius: 2px 13px 2px 2px; padding: 17px 19px 15px 19px;
  box-shadow: 3px 3px 0 rgba(23, 58, 71, .06); margin-bottom: 12px;
}
.sc-rule-card--met { border-left-color: var(--sc-jade); }
.sc-rule-card--in_progress { border-left-color: var(--sc-ochre); }
.sc-rule-card--gap { border-left-color: var(--sc-cinnabar); }
.sc-rule-card--unknown { border-left-color: var(--sc-line-strong); }
.sc-rule-top { display: flex; align-items: flex-start; gap: 12px; justify-content: space-between; }
.sc-rule-title { font-family: var(--sc-display); font-size: 1.16rem; font-weight: 700; color: var(--sc-ink); line-height: 1.5; letter-spacing: .01em; }
.sc-rule-desc { font-size: .78rem; color: var(--sc-muted); line-height: 1.72; margin-top: 4px; }
.sc-rule-value { display: flex; align-items: baseline; gap: 7px; margin-top: 12px; }
.sc-rule-value .now { font-size: 1.86rem; font-weight: 600; color: var(--sc-ink); font-family: var(--sc-num); letter-spacing: -.01em; }
.sc-rule-value .target { color: var(--sc-muted); font-size: .78rem; }
.sc-rule-progress { height: 6px; border-radius: 0; background: var(--sc-sheet-2); overflow: hidden; margin-top: 10px; }
.sc-rule-progress > span { display: block; height: 100%; border-radius: 0; background: var(--sc-jade); }
.sc-rule-progress > span.warn { background: var(--sc-ochre); }
.sc-rule-progress > span.gap { background: var(--sc-cinnabar); }
.sc-rule-foot { display: flex; justify-content: space-between; gap: 10px; margin-top: 9px; font-size: .78rem; color: var(--sc-muted); }

.sc-mini-audit { width: 100%; border-collapse: collapse; font-size: .78rem; }
.sc-mini-audit td { padding: 8px 3px; border-bottom: 1px solid var(--sc-line-soft); vertical-align: top; color: var(--sc-text); line-height: 1.65; }
.sc-mini-audit tr:last-child td { border-bottom: none; }
.sc-mini-audit td.time { color: var(--sc-muted); white-space: nowrap; text-align: right; font-size: .78rem; width: 92px; font-family: var(--sc-num); letter-spacing: .02em; }
.sc-mini-audit .sc-list-meta { margin-top: 2px; }

.sc-footnote { margin-top: 3.4rem; padding-top: 13px; border-top: 1px solid var(--sc-line); color: var(--sc-muted); font-size: .78rem; letter-spacing: .02em; line-height: 1.8; }
.sc-footnote span { font-family: var(--sc-display); font-weight: 700; color: var(--sc-ink-soft); letter-spacing: .12em; }

/* ---------------- Streamlit widget polish ---------------- */
.stButton > button, [data-testid="stFormSubmitButton"] button, .stDownloadButton > button, .stLinkButton > a {
  border-radius: 3px !important;
  font-family: var(--sc-ui) !important;
  font-weight: 600 !important;
  font-size: .84rem !important;
  letter-spacing: .015em;
  min-height: 2.75rem;
  border: 1px solid var(--sc-line-strong) !important;
  background: var(--sc-sheet) !important;
  color: var(--sc-ink) !important;
  box-shadow: none !important;
  transition: background-color .12s ease, border-color .12s ease, color .12s ease;
}
.stButton > button:hover, [data-testid="stFormSubmitButton"] button:hover, .stDownloadButton > button:hover {
  background: var(--sc-ink) !important;
  border-color: var(--sc-ink) !important;
  color: var(--sc-sheet) !important;
}
.stButton > button:active, [data-testid="stFormSubmitButton"] button:active { transform: translateY(1px); }
button[kind="primary"], [data-testid="stFormSubmitButton"] button[kind="primary"] {
  background: var(--sc-ink) !important;
  color: var(--sc-sheet) !important;
  border-color: var(--sc-ink) !important;
  box-shadow: 2px 2px 0 rgba(23, 58, 71, .16) !important;
}
button[kind="primary"]:hover, [data-testid="stFormSubmitButton"] button[kind="primary"]:hover {
  background: var(--sc-cinnabar) !important;
  border-color: var(--sc-cinnabar) !important;
  color: var(--sc-sheet) !important;
}
button:disabled, button[disabled] { opacity: .62 !important; box-shadow: none !important; }

div[data-testid="stTextInput"] input,
div[data-testid="stNumberInput"] input,
div[data-testid="stTextArea"] textarea,
div[data-testid="stDateInput"] input,
div[data-testid="stFileUploaderDropzone"] {
  border-radius: 3px !important;
}
div[data-testid="stTextInput"] input,
div[data-testid="stTextArea"] textarea,
div[data-testid="stNumberInput"] input,
div[data-testid="stDateInput"] input {
  background: var(--sc-sheet) !important;
  border-color: var(--sc-line) !important;
  color: var(--sc-ink) !important;
  font-size: .86rem !important;
  box-shadow: none !important;
}
div[data-testid="stTextInput"] input:focus,
div[data-testid="stTextArea"] textarea:focus,
div[data-testid="stNumberInput"] input:focus,
div[data-testid="stDateInput"] input:focus {
  border-color: var(--sc-ink-soft) !important;
  box-shadow: 0 0 0 2px rgba(23, 58, 71, .12) !important;
}
div[data-testid="stTextInputRootElement"],
div[data-testid="stNumberInputRootElement"],
div[data-testid="stTextAreaRootElement"],
div[data-testid="stDateInputRootElement"],
div[data-testid="stSelectbox"] .react-aria-ComboBox > div[role="group"] {
  border-radius: 3px !important;
  border-color: var(--sc-line) !important;
  background: var(--sc-sheet) !important;
}
div[data-testid="stWidgetLabel"] label, div[data-testid="stWidgetLabel"] p {
  font-size: .78rem !important;
  font-weight: 600 !important;
  color: #3F5556 !important;
}
div[data-baseweb="select"] > div {
  border-radius: 3px !important;
  border-color: var(--sc-line) !important;
  background: var(--sc-sheet) !important;
  font-size: .86rem;
  box-shadow: none !important;
}
div[data-baseweb="tag"] { border-radius: 2px !important; background: var(--sc-mint) !important; color: var(--sc-ink) !important; }
div[data-baseweb="tag"] span { color: var(--sc-ink) !important; }
[data-testid="stMultiSelect"] [data-tag] {
  border: 1px solid rgba(65, 107, 91, .32) !important;
  border-radius: 2px !important;
  background: var(--sc-mint) !important;
  color: var(--sc-ink) !important;
  padding: 3px 6px !important;
}
[data-testid="stMultiSelect"] [data-tag] span { color: var(--sc-ink) !important; }
[data-testid="stMultiSelect"] [data-tag] button { color: var(--sc-ink-soft) !important; }

div[data-testid="stExpander"] {
  border: 1px solid var(--sc-line) !important;
  border-radius: 2px 10px 2px 2px !important;
  background: var(--sc-sheet);
  box-shadow: 2px 2px 0 rgba(23, 58, 71, .05);
  overflow: hidden;
}
div[data-testid="stExpander"] summary { font-size: .84rem; font-weight: 600; color: var(--sc-ink); }
div[data-testid="stExpander"] summary { min-height: 2.75rem; box-sizing: border-box; display: flex; align-items: center; }
div[data-testid="stExpander"] details > summary:hover { color: var(--sc-teal); }

div[data-testid="stForm"] {
  border: 1px solid var(--sc-line);
  border-radius: 3px 13px 3px 3px;
  background: var(--sc-sheet);
  padding: 1.2rem 1.25rem .9rem 1.25rem;
  box-shadow: var(--sc-shadow);
}
div[data-testid="stFileUploader"] section {
  border-radius: 2px 12px 2px 2px;
  border: 1px dashed var(--sc-line-strong);
  background: var(--sc-sheet-2);
  padding: 1.1rem .9rem;
}
div[data-testid="stFileUploader"] section:hover { border-color: var(--sc-ink-soft); background: var(--sc-sheet); }
div[data-testid="stFileUploader"] section button { border-radius: 3px !important; }

div[data-testid="stAlert"] {
  border-radius: 2px 10px 2px 2px !important;
  border: 1px solid var(--sc-line) !important;
  border-left: 3px solid var(--sc-ink-soft) !important;
  background: var(--sc-sheet) !important;
  color: var(--sc-ink) !important;
  box-shadow: 2px 2px 0 rgba(23, 58, 71, .05);
}
div[data-testid="stAlert"] p, div[data-testid="stAlert"] span { color: var(--sc-ink) !important; }
div[data-testid="stAlert"]:has([data-testid="stAlertContentSuccess"]) { border-left-color: var(--sc-jade) !important; background: #F0F5EC !important; }
div[data-testid="stAlert"]:has([data-testid="stAlertContentWarning"]) { border-left-color: var(--sc-ochre) !important; background: #F8F1E2 !important; }
div[data-testid="stAlert"]:has([data-testid="stAlertContentError"]) { border-left-color: var(--sc-cinnabar) !important; background: #F8EAE3 !important; }
div[data-testid="stAlert"]:has([data-testid="stAlertContentInfo"]) { border-left-color: var(--sc-blue) !important; background: #EEF3F3 !important; }

div[data-testid="stDataFrame"] {
  border: 1px solid var(--sc-line);
  border-radius: 2px 10px 2px 2px;
  overflow: hidden;
  box-shadow: 2px 2px 0 rgba(23, 58, 71, .05);
  background: var(--sc-sheet);
}
div[data-testid="stTable"] table { border-radius: 2px; overflow: hidden; }

div[data-testid="stTabs"] [data-baseweb="tab-list"] { gap: 24px; border-bottom: 1px solid var(--sc-line-strong); padding-bottom: 0; }
div[data-testid="stTabs"] [data-baseweb="tab"] { border-radius: 0; height: 2.75rem; padding: 0 2px; font-size: .86rem; font-weight: 600; color: var(--sc-muted); background: transparent; }
div[data-testid="stTabs"] [data-baseweb="tab"][aria-selected="true"] { color: var(--sc-ink); font-weight: 700; }
div[data-testid="stTabs"] [data-baseweb="tab-highlight"] { background: var(--sc-cinnabar); height: 2px; }

/* 主内容区单选：横向是卷内视图切换/归属选择，纵向是复核队列 */
[data-testid="stMain"] [data-testid="stRadioGroup"][aria-orientation="horizontal"] {
  display: flex; flex-wrap: wrap; gap: 0; align-items: center; margin-bottom: 8px;
  border-bottom: 1px solid var(--sc-line);
}
[data-testid="stMain"] [data-testid="stRadioGroup"][aria-orientation="horizontal"] label[data-testid="stRadioOption"] {
  display: inline-flex; align-items: center; width: auto; margin: 0 4px 0 0; padding: 8px 15px 7px 15px;
  min-height: 2.75rem; box-sizing: border-box;
  border: 1px solid transparent; border-bottom: none; border-radius: 2px 9px 0 0;
  cursor: pointer; transition: background-color .12s ease, color .12s ease;
}
[data-testid="stMain"] [data-testid="stRadioGroup"][aria-orientation="horizontal"] label[data-testid="stRadioOption"]:hover { background: var(--sc-sheet); }
[data-testid="stMain"] [data-testid="stRadioGroup"][aria-orientation="horizontal"] label[data-testid="stRadioOption"][data-selected="true"] { background: var(--sc-ink); color: var(--sc-sheet); }
[data-testid="stMain"] [data-testid="stRadioGroup"] label[data-testid="stRadioOption"] > div > div:first-child { display: none !important; }
[data-testid="stMain"] [data-testid="stRadioGroup"][aria-orientation="horizontal"] label[data-testid="stRadioOption"] p { font-size: .84rem !important; font-weight: 600 !important; color: var(--sc-ink) !important; letter-spacing: .01em; }
[data-testid="stMain"] [data-testid="stRadioGroup"][aria-orientation="horizontal"] label[data-testid="stRadioOption"][data-selected="true"] p { color: var(--sc-sheet) !important; font-weight: 700 !important; }
[data-testid="stMain"] [data-testid="stRadioGroup"][aria-orientation="vertical"] { display: flex; flex-direction: column; gap: 0; border-top: 1px solid var(--sc-line); }
[data-testid="stMain"] [data-testid="stRadioGroup"][aria-orientation="vertical"] label[data-testid="stRadioOption"] {
  display: flex; align-items: center; width: 100%; margin: 0; padding: 10px 9px 10px 10px;
  min-height: 2.75rem; box-sizing: border-box;
  border: none; border-bottom: 1px solid var(--sc-line-soft); border-left: 3px solid transparent;
  border-radius: 0; cursor: pointer; transition: background-color .12s ease;
}
[data-testid="stMain"] [data-testid="stRadioGroup"][aria-orientation="vertical"] label[data-testid="stRadioOption"]:hover { background: var(--sc-sheet); }
[data-testid="stMain"] [data-testid="stRadioGroup"][aria-orientation="vertical"] label[data-testid="stRadioOption"][data-selected="true"] { background: var(--sc-sheet); border-left-color: var(--sc-cinnabar); box-shadow: 2px 2px 0 rgba(23, 58, 71, .06); }
[data-testid="stMain"] [data-testid="stRadioGroup"][aria-orientation="vertical"] label[data-testid="stRadioOption"] p { font-size: .81rem !important; line-height: 1.65 !important; font-weight: 500 !important; color: var(--sc-text) !important; }
[data-testid="stMain"] [data-testid="stRadioGroup"][aria-orientation="vertical"] label[data-testid="stRadioOption"][data-selected="true"] p { color: var(--sc-ink) !important; font-weight: 650 !important; }

div[data-testid="stProgress"] > div > div > div > div { background-color: var(--sc-cinnabar) !important; }
.stCaption, [data-testid="stCaptionContainer"] { color: var(--sc-muted) !important; opacity: 1 !important; font-size: .8rem !important; line-height: 1.75 !important; }
hr { border-color: var(--sc-line-soft); }
code { background: var(--sc-sheet-2); color: var(--sc-ink); border-radius: 2px; padding: .05rem .25rem; }
pre { border-radius: 2px 10px 2px 2px !important; }

[data-testid="stSidebar"] .stButton > button {
  background: rgba(250, 247, 238, .07) !important;
  color: #E8EADD !important;
  border-color: rgba(250, 247, 238, .18) !important;
  box-shadow: none;
  font-size: .78rem !important;
}
[data-testid="stSidebar"] .stButton > button:hover { background: rgba(250, 247, 238, .14) !important; }

/* ---------------- Navigation groups / focus / localized shell ---------------- */
section[data-testid="stSidebar"] label[data-testid="stWidgetLabel"] { margin-bottom: .1rem; }
section[data-testid="stSidebar"] label[data-testid="stWidgetLabel"] p {
  margin: 11px 5px 3px 5px;
  font-family: var(--sc-display) !important;
  font-size: .8rem !important;
  font-weight: 700 !important;
  letter-spacing: .18em;
  color: rgba(250, 247, 238, .76) !important;
}
section[data-testid="stSidebar"] .stRadio { margin-bottom: .55rem; }

/* Streamlit's own resets win the cascade on buttons unless the focus rule is both
   later and more specific; keep these after every widget rule. */
.stApp button:focus-visible,
.stApp a:focus-visible,
.stApp summary:focus-visible,
.stApp [role="button"]:focus-visible,
.stApp [role="tab"]:focus-visible,
.stApp [role="menuitem"]:focus-visible,
.stApp [role="option"]:focus-visible,
.stApp input:focus-visible,
.stApp textarea:focus-visible,
.stApp select:focus-visible,
.stApp label[data-testid="stRadioOption"]:has(input:focus-visible) {
  outline: 2px solid var(--sc-cinnabar) !important;
  outline-offset: 2px !important;
}
section[data-testid="stSidebar"] button:focus-visible,
section[data-testid="stSidebar"] a:focus-visible,
section[data-testid="stSidebar"] [role="button"]:focus-visible,
section[data-testid="stSidebar"] label[data-testid="stRadioOption"]:has(input:focus-visible) {
  outline: 2px solid #F2D6AB !important;
  outline-offset: 2px !important;
}
/* Decorative markdown heading links duplicate the heading text for screen readers. */
a[aria-label="Link to heading"] { display: none !important; }

/* Small controls need a real hit area even when their glyph is tiny. */
[data-testid="stTooltipIcon"] button {
  min-width: 24px !important;
  min-height: 24px !important;
  display: inline-flex !important;
  align-items: center;
  justify-content: center;
  padding: 4px !important;
  color: var(--sc-ink-soft) !important;
}
[data-testid="stMultiSelect"] [data-tag] { min-height: 32px; box-sizing: border-box; }
[data-testid="stMultiSelect"] [data-tag] button {
  min-width: 24px !important;
  min-height: 24px !important;
  display: inline-flex !important;
  align-items: center;
  justify-content: center;
  padding: 4px !important;
  margin-left: 2px;
}
[data-testid="stSelectbox"] button[aria-haspopup="listbox"] {
  min-width: 32px !important;
  min-height: 32px !important;
}
.react-aria-ComboBox button[aria-haspopup="listbox"] {
  min-width: 32px !important;
  min-height: 32px !important;
}
.sc-rule-card details > summary {
  min-height: 32px;
  box-sizing: border-box;
  padding: .3rem 0;
  display: flex;
  align-items: center;
}
[data-testid="stFileUploader"] button { min-height: 2.75rem; }

.sc-sr-only {
  position: absolute !important;
  width: 1px; height: 1px;
  padding: 0; margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}
.sc-active-flag {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 2.75rem;
  box-sizing: border-box;
  padding: .55rem .8rem;
  border: 1px solid rgba(65, 107, 91, .38);
  border-radius: 2px 9px 2px 2px;
  background: var(--sc-jade-soft);
  color: var(--sc-jade-deep);
  font-weight: 650;
}
.sc-jump-row { display: flex; justify-content: flex-end; margin: -8px 0 8px 0; }
.sc-jump-link {
  display: inline-flex;
  align-items: center;
  min-height: 32px;
  padding: 2px 9px;
  border: 1px solid var(--sc-line);
  border-radius: 2px;
  background: var(--sc-sheet);
  font-size: .78rem;
  font-weight: 600;
  text-decoration: none !important;
}
.sc-jump-link:hover { border-color: var(--sc-ink-soft); background: var(--sc-sheet-2); }

/* ---------------- Mobile tables: card rows replace canvas grids ---------------- */
.sc-mobile-list { display: none; }
.sc-mobile-card {
  border: 1px solid var(--sc-line);
  border-radius: 2px 9px 2px 2px;
  background: var(--sc-sheet);
  padding: 10px 12px;
}
.sc-mobile-title {
  color: var(--sc-ink);
  font-family: var(--sc-display);
  font-size: .95rem;
  font-weight: 700;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.sc-mobile-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 3px 11px;
  margin-top: 5px;
  color: var(--sc-muted);
  font-size: .78rem;
  line-height: 1.6;
}
.sc-mobile-meta b { color: var(--sc-text); font-weight: 600; }
.sc-scroll-hint { display: none; }

/* ---------------- Responsive / reduced motion ---------------- */
@media (max-width: 1200px) {
  .sc-metrics, .sc-metrics--5 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .sc-metric:nth-child(3) { border-left: none; }
  .sc-metric:nth-child(-n+2) { border-bottom: 1px solid var(--sc-line); }
  .block-container { padding-left: 1.6rem; padding-right: 1.6rem; }
  .sc-cover-body { grid-template-columns: minmax(0, 1fr) 160px; gap: 18px; }
  .sc-stamp { width: 130px; height: 130px; }
  .sc-stamp-big { font-size: 2.25rem; }
  .sc-stamp-big--small { font-size: 1.58rem; }
}
@media (max-width: 900px) {
  div[data-testid="stForm"]:has(#review-actions-anchor) div[data-testid="stHorizontalBlock"]:last-child {
    position: sticky;
    bottom: 0;
    z-index: 30;
    background: var(--sc-sheet);
    padding: .55rem 0 .35rem 0;
    border-top: 1px solid var(--sc-line-strong);
    flex-wrap: nowrap !important;
    gap: 6px !important;
  }
  div[data-testid="stForm"]:has(#review-actions-anchor) div[data-testid="stHorizontalBlock"]:last-child > [data-testid="stColumn"] {
    flex: 1 1 0 !important;
    width: auto !important;
    min-width: 0 !important;
  }
  .sc-page-head { flex-direction: column; align-items: flex-start; gap: 10px; }
  .sc-head-meta { justify-content: flex-start; max-width: 100%; padding-bottom: 0; }
  .sc-cover { padding: 18px 20px 22px 26px; }
  .sc-cover-body { grid-template-columns: 1fr; }
  .sc-cover-seal { flex-direction: row; justify-content: flex-start; align-items: center; gap: 16px; padding-top: 4px; }
  .sc-cover-seal-note { text-align: left; }
  .sc-steps { grid-template-columns: 1fr 1fr; }
  .sc-step:nth-child(3) { border-left: none; padding-left: 2px; }
  .sc-step:nth-child(-n+2) { border-bottom: 1px solid var(--sc-line-soft); }
  [data-testid="stHorizontalBlock"] { flex-wrap: wrap !important; gap: 12px !important; }
  [data-testid="stHorizontalBlock"] > [data-testid="stColumn"] { flex: 1 1 100% !important; width: 100% !important; min-width: 100% !important; }
}
@media (max-width: 760px) {
  [data-testid="stMainBlockContainer"], .block-container { padding-top: 3.7rem; padding-left: 1.1rem; padding-right: 1.1rem; }
}
@media (max-width: 640px) {
  .sc-mobile-list { display: flex; flex-direction: column; gap: 8px; margin: 6px 0 12px 0; }
  .sc-scroll-hint { display: block; margin: 2px 0 6px 0; color: var(--sc-muted); font-size: .78rem; }
  .st-key-sc_table_library, .st-key-sc_table_annual, .st-key-sc_table_annual_locked,
  .st-key-sc_table_title_cycle, .st-key-sc_table_title_matrix,
  .st-key-sc_table_funnel { display: none !important; }
  .sc-list-title { white-space: normal; overflow: visible; text-overflow: clip; }
  .sc-metrics, .sc-metrics--5 { grid-template-columns: 1fr; }
  .sc-metric { border-left: none !important; border-bottom: 1px solid var(--sc-line); padding-left: 2px; padding-right: 2px; }
  .sc-metric:last-child { border-bottom: none; }
  .sc-cover-top { flex-direction: column; align-items: flex-start; gap: 6px; }
  .sc-cover-title { font-size: 2.35rem; }
  .sc-quick-card { min-height: auto; }
  .sc-steps { grid-template-columns: 1fr; }
  .sc-step { border-left: none !important; border-bottom: 1px solid var(--sc-line-soft); padding-left: 2px; }
  .sc-step:last-child { border-bottom: none; }
  .sc-board-grid, .sc-card-head { flex-wrap: wrap; }
}
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { transition: none !important; animation: none !important; scroll-behavior: auto !important; }
}
@keyframes sc-stamp-in {
  from { opacity: 0; transform: rotate(-5deg) scale(1.06); }
  to { opacity: .94; transform: rotate(-5deg) scale(1); }
}
@media (prefers-reduced-motion: no-preference) {
  .sc-stamp { animation: sc-stamp-in .36s cubic-bezier(.22, .8, .35, 1) 1 both; }
}
"""


def inject_theme() -> None:
    st.markdown(f"<style>{THEME_CSS}</style>", unsafe_allow_html=True)
