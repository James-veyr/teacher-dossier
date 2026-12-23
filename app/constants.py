"""领域常量：12 类底库、23 项评聘表栏目、场景与识别关键词。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Category:
    code: str
    dirname: str
    name: str
    short_name: str
    form_items: tuple[int, ...]
    description: str
    field_keys: dict[str, str]


CATEGORIES: tuple[Category, ...] = (
    Category(
        "01",
        "01_基础资历与证书",
        "基础资历与证书",
        "基础资历",
        (1, 2, 14),
        "学历学位、工作经历、教师资格、双师型及各类资质证书",
        {
            "certificate_name": "证书/学历名称",
            "issuing_org": "发证机构",
            "level": "等级/层次",
            "valid_until": "有效期至（YYYY-MM-DD）",
            "major_or_degree": "专业/学位",
            "certificate_no": "证书编号",
        },
    ),
    Category(
        "02",
        "02_继续教育与培训",
        "继续教育与培训",
        "继续教育",
        (3,),
        "研修、专题培训、企业实践、挂职锻炼及学时证明",
        {
            "project_name": "培训/研修项目名称",
            "organizer": "组织单位",
            "course_type": "课程类型",
            "hours": "学时（数字）",
            "start_end": "起止时间",
            "training_result": "学习情况/成绩",
        },
    ),
    Category(
        "03",
        "03_教学工作与课时",
        "教学工作与课时",
        "教学工作",
        (17,),
        "学期课表、课时统计、教学质量与业绩考核等级",
        {
            "academic_year": "学年",
            "semester": "学期",
            "course_name": "课程名称",
            "class_size": "班级人数",
            "total_hours": "总课时（数字）",
            "performance_level": "教学业绩等级",
        },
    ),
    Category(
        "04",
        "04_教改与团队建设",
        "教改与团队建设",
        "教改团队",
        (18, 19),
        "教改立项结题、一流课程、教学团队、育人工作室与教学成果",
        {
            "project_name": "项目/团队/课程名称",
            "level": "级别",
            "funding_wan": "经费（万元，数字）",
            "role": "主持/参与角色",
            "completion_status": "立项/在研/结题",
            "start_end": "起止时间",
        },
    ),
    Category(
        "05",
        "05_科研项目与横向",
        "科研项目与横向",
        "科研项目",
        (7, 8),
        "纵向/横向课题合同、立项通知、到款凭证与结题报告",
        {
            "project_name": "项目名称",
            "client_or_funder": "委托单位/资助来源",
            "level": "级别/类型",
            "amount_wan": "金额（万元，数字）",
            "role": "主持/参与角色",
            "completion_status": "立项/在研/结题",
        },
    ),
    Category(
        "06",
        "06_论文与著作教材",
        "论文与著作教材",
        "论文著作",
        (9, 10),
        "期刊论文、检索证明、专著、教材及参编证明",
        {
            "title": "论文/著作/教材名称",
            "journal_or_publisher": "期刊/出版社",
            "level": "级别（核心期刊/普通期刊/专著/规划教材等）",
            "author_rank": "作者排名（第一作者/独著/第二作者等）",
            "author_order": "作者排序（如 1/3）",
            "publication_date": "发表日期（YYYY-MM-DD）",
            "issn_isbn": "ISSN/ISBN",
        },
    ),
    Category(
        "07",
        "07_专利软著与标准",
        "专利软著与标准",
        "专利标准",
        (11, 12, 13),
        "专利、软件著作权、标准发布件及成果转化证明",
        {
            "achievement_name": "专利/软著/标准/转化成果名称",
            "certificate_no": "证书编号/专利号/标准号",
            "level": "类别/级别",
            "inventor_rank": "发明人排名",
            "status": "授权/受理/发布/转化状态",
            "approved_date": "批准/发布时间（YYYY-MM-DD）",
        },
    ),
    Category(
        "08",
        "08_个人获奖与荣誉",
        "个人获奖与荣誉",
        "获奖荣誉",
        (5, 6, 15),
        "教师教学比赛、技能竞赛获奖，先进个人、荣誉与奖惩",
        {
            "award_name": "获奖/荣誉名称",
            "award_level": "级别（国家级/省部级/市厅级/校级等）",
            "award_grade": "等级（一等奖/二等奖/三等奖/荣誉等）",
            "issuing_org": "授奖单位",
            "ranking": "排名（如 1/1）",
            "award_date": "获奖时间（YYYY-MM-DD）",
        },
    ),
    Category(
        "09",
        "09_指导学生竞赛",
        "指导学生竞赛",
        "指导竞赛",
        (21,),
        "指导学生参加技能大赛、挑战杯、学科竞赛与创新创业比赛",
        {
            "competition_name": "大赛名称",
            "project_name": "参赛项目/作品名称",
            "award_level": "获奖级别",
            "award_grade": "获奖等级",
            "ranking": "指导排名",
            "student_names": "参赛学生",
        },
    ),
    Category(
        "10",
        "10_学生工作与思政",
        "学生工作与思政",
        "学生思政",
        (4, 16),
        "班主任、辅导员、社团/学业导师、青教指导与思政工作",
        {
            "position": "岗位/职务（如班主任、社团指导教师）",
            "class_or_group": "班级/社团/指导对象",
            "start_end": "起止时间",
            "outcome": "工作成果",
            "student_count": "覆盖学生人数",
        },
    ),
    Category(
        "11",
        "11_社会服务与培训",
        "社会服务与培训",
        "社会服务",
        (20,),
        "社区/企业公益培训、技术服务、科普、志愿服务与新闻报道",
        {
            "service_form": "服务形式",
            "location": "服务地点/对象",
            "task": "承担任务",
            "hours": "服务课时（数字）",
            "beneficiaries": "服务人次",
            "start_end": "起止时间",
        },
    ),
    Category(
        "12",
        "12_年度考核与述职",
        "年度考核与述职",
        "考核述职",
        (22, 23),
        "年度考核登记表、考核结果、个人述职报告与工作总结",
        {
            "assessment_year": "考核年度",
            "employer": "用人单位",
            "assessment_level": "考核等次（优秀/合格等）",
            "review_comment": "考核意见",
            "report_type": "材料类型（年度考核表/述职报告）",
        },
    ),
)

CATEGORY_BY_CODE: dict[str, Category] = {c.code: c for c in CATEGORIES}
CATEGORY_BY_DIRNAME: dict[str, Category] = {c.dirname: c for c in CATEGORIES}
CATEGORY_CODES: tuple[str, ...] = tuple(c.code for c in CATEGORIES)

FORM_ITEM_TITLES: dict[int, str] = {
    1: "教育经历",
    2: "工作经历",
    3: "继续教育（培训）情况",
    4: "学术技术兼职情况",
    5: "获奖情况",
    6: "获得荣誉情况",
    7: "科研项目",
    8: "工程技术项目",
    9: "论文",
    10: "著作教材",
    11: "专利软著",
    12: "标准",
    13: "转化",
    14: "资质证书",
    15: "奖惩情况",
    16: "思政/青教指导",
    17: "教学工作情况",
    18: "教改项目",
    19: "团队业绩",
    20: "服务社会工作情况",
    21: "指导参赛情况",
    22: "考核情况",
    23: "本人述职",
}

FORM_ITEM_CATEGORIES: dict[int, tuple[str, ...]] = {
    i: tuple(c.code for c in CATEGORIES if i in c.form_items) for i in FORM_ITEM_TITLES
}

SCENARIOS: tuple[str, ...] = ("年度业绩", "职称评聘", "聘期考核")
DEFAULT_SCENARIOS: tuple[str, ...] = ("年度业绩", "职称评聘")

OWNERSHIP_LABELS = {"own": "本人", "other": "非本人", "uncertain": "待确认"}
REVIEW_STATUS_LABELS = {
    "pending": "待复核",
    "archived": "已归档",
    "rejected": "已拒绝",
    "quarantined": "已隔离",
}
JOB_STATUS_LABELS = {
    "queued": "排队中",
    "running": "扫描中",
    "completed": "已完成",
    "failed": "失败",
    "cancel_requested": "正在取消",
    "cancelled": "已取消",
}

IMAGE_EXTENSIONS: tuple[str, ...] = (".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp")
PDF_EXTENSIONS: tuple[str, ...] = (".pdf",)
DOCX_EXTENSIONS: tuple[str, ...] = (".docx",)
XLSX_EXTENSIONS: tuple[str, ...] = (".xlsx", ".xlsm")
TEXT_EXTENSIONS: tuple[str, ...] = (".txt", ".md")
SUPPORTED_EXTENSIONS: tuple[str, ...] = (
    PDF_EXTENSIONS + IMAGE_EXTENSIONS + DOCX_EXTENSIONS + XLSX_EXTENSIONS + TEXT_EXTENSIONS
)

LEGACY_OFFICE_EXTENSIONS: tuple[str, ...] = (".doc", ".xls")

DEFAULT_SKIP_DIRS: tuple[str, ...] = (
    ".git",
    ".svn",
    ".hg",
    ".idea",
    ".vscode",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "site-packages",
    "dist",
    "build",
    "target",
    "$RECYCLE.BIN",
    "System Volume Information",
)

DEFAULT_FUNNEL_KEYWORDS: tuple[str, ...] = (
    "职称",
    "评聘",
    "评审",
    "证书",
    "学历",
    "学位",
    "毕业证",
    "教师资格",
    "双师",
    "继续教育",
    "培训",
    "研修",
    "学时",
    "课表",
    "课时",
    "教学",
    "教改",
    "课程",
    "立项",
    "结题",
    "课题",
    "项目",
    "合同",
    "科研",
    "论文",
    "期刊",
    "著作",
    "教材",
    "专利",
    "软著",
    "标准",
    "转化",
    "获奖",
    "荣誉",
    "表彰",
    "比赛",
    "竞赛",
    "大赛",
    "班主任",
    "辅导员",
    "思政",
    "聘书",
    "志愿",
    "社会服务",
    "考核",
    "述职",
    "总结",
    "业绩",
)

DEFAULT_STRONG_KEYWORDS: tuple[str, ...] = (
    "特发此证",
    "荣誉证书",
    "获奖证书",
    "结业证书",
    "任职资格",
    "专业技术职务",
    "聘任",
    "聘书",
    "学时",
    "继续教育",
    "成绩合格",
    "立项",
    "结题",
    "录用通知",
    "软件著作权",
    "发明专利",
    "实用新型",
    "年度考核",
    "述职报告",
    "优秀",
    "一等奖",
    "二等奖",
    "三等奖",
    "金奖",
    "银奖",
    "铜奖",
    "合格证书",
    "培训证书",
    "教学工作任务",
    "课时统计",
    "到款",
)

# 文件名/正文中的分类关键词；越靠前的类别在平局时优先。
CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "01": (
        "教师资格证",
        "教师资格",
        "学历证书",
        "学位证书",
        "毕业证书",
        "硕士学位",
        "学士学位",
        "双师型",
        "双师",
        "职称证书",
        "专业技术职务任职资格",
        "任职资格",
        "职业资格",
        "企业工作证明",
        "工作经历证明",
        "资质证书",
    ),
    "02": (
        "继续教育",
        "培训证书",
        "培训合格",
        "研修",
        "学时",
        "结业证书",
        "专题培训",
        "企业实践",
        "挂职锻炼",
        "网络培训",
        "公需课程",
        "专业课程",
    ),
    "03": (
        "课表",
        "课时统计",
        "教学工作量",
        "教学业绩",
        "授课",
        "课程表",
        "教学质量",
        "教学考核",
        "教学工作任务",
        "总课时",
    ),
    "04": (
        "教改",
        "教学改革",
        "一流课程",
        "教学团队",
        "育人工作室",
        "教改项目",
        "教改立项",
        "教改结题",
        "课程建设",
        "团队建设",
    ),
    "05": (
        "科研项目",
        "纵向课题",
        "横向课题",
        "技术开发合同",
        "技术服务合同",
        "到款",
        "立项通知",
        "结题报告",
        "科研课题",
        "工程技术项目",
    ),
    "06": (
        "论文",
        "期刊",
        "专著",
        "教材",
        "著作",
        "检索证明",
        "录用通知",
        "见刊",
        "ISSN",
        "ISBN",
        "第一作者",
        "通讯作者",
    ),
    "07": (
        "发明专利",
        "实用新型",
        "外观设计",
        "软件著作权",
        "软著",
        "专利证书",
        "专利",
        "技术标准",
        "标准发布",
        "成果转化",
    ),
    "08": (
        "获奖",
        "荣誉",
        "表彰",
        "先进个人",
        "优秀班主任",
        "优秀教师",
        "教学能力比赛",
        "优秀共产党员",
        "道德模范",
        "荣誉证书",
        "获奖证书",
        "优秀指导教师",
    ),
    "09": (
        "指导学生",
        "指导参赛",
        "学生获奖",
        "技能大赛",
        "挑战杯",
        "创新创业",
        "学科竞赛",
        "参赛学生",
    ),
    "10": (
        "班主任",
        "辅导员",
        "学生工作",
        "思政",
        "社团指导",
        "学业导师",
        "青教指导",
        "心理助人",
        "结对导师",
        "班主任聘书",
    ),
    "11": (
        "社会服务",
        "志愿服务",
        "公益培训",
        "社区",
        "企业培训",
        "社会培训",
        "科普",
        "双报到",
        "服务社会",
    ),
    "12": (
        "年度考核",
        "考核登记表",
        "述职报告",
        "个人述职",
        "年度工作总结",
        "个人总结",
        "考核等次",
        "考核结果",
    ),
}

ANNUAL_CLAIM_SUFFIX = "已报"
TITLE_SCENARIO = "职称评聘"
ANNUAL_SCENARIO = "年度业绩"
PERIOD_SCENARIO = "聘期考核"

TIMEZONE_NAME = "Asia/Shanghai"
ALLOWED_UPLOAD_EXTENSIONS = SUPPORTED_EXTENSIONS
MAX_UPLOAD_SIZE_MB = 100
MIN_SCAN_SIZE_KB = 30


def category_for_form_item(index: int) -> tuple[Category, ...]:
    return tuple(CATEGORY_BY_CODE[c] for c in FORM_ITEM_CATEGORIES.get(index, ()))


def category_choices() -> list[tuple[str, str]]:
    """返回 (code, 展示标签) 供 UI 下拉框使用。"""
    return [(c.code, f"{c.code} · {c.name}") for c in CATEGORIES]


def format_category(code: str) -> str:
    cat = CATEGORY_BY_CODE.get(str(code))
    return f"{cat.code} · {cat.name}" if cat else str(code)
