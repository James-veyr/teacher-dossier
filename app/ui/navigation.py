"""侧边卷目索引：00—09 是案卷的固定章节号，与页面卷首编号一致。"""

from __future__ import annotations

NAV_ITEMS: list[tuple[str, str, str]] = [
    ("home", "工作台", "00"),
    ("intake", "智能归档", "01"),
    ("review", "人工复核", "02"),
    ("annual", "年度业绩", "03"),
    ("title", "职称评聘", "04"),
    ("library", "材料底库", "05"),
    ("funnel", "历史盘漏斗", "06"),
    ("inbox", "收件箱与微信", "07"),
    ("settings", "画像与规则", "08"),
    ("system", "AI 与系统", "09"),
]

NAV_LABELS: dict[str, str] = {key: label for key, label, _icon in NAV_ITEMS}
NAV_ICONS: dict[str, str] = {key: icon for key, _label, icon in NAV_ITEMS}
NAV_KEYS: tuple[str, ...] = tuple(key for key, _label, _icon in NAV_ITEMS)

# The ten folios stay in book order; group labels give the contents page a real
# information architecture instead of ten undifferentiated choices.
NAV_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("整理材料", ("home", "intake", "review")),
    ("申报取用", ("annual", "title", "library")),
    ("系统与设置", ("funnel", "inbox", "settings", "system")),
)


def nav_option(key: str) -> str:
    return f"{NAV_ICONS[key]}　　{NAV_LABELS[key]}"
