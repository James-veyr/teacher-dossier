"""材料分类、主体归属判定与结构化提取（大模型 + 本地规则双引擎）。"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.config import Library
from app.constants import (
    CATEGORY_BY_CODE,
    CATEGORY_KEYWORDS,
    DEFAULT_SCENARIOS,
    OWNERSHIP_LABELS,
    SCENARIOS,
)
from app.errors import AIError
from app.models import Profile
from app.services import ai as ai_service
from app.services import extractors
from app.services.extractors import DocumentContent
from app.services.materials import get_material_by_md5
from app.services.profiles import get_active_profile
from app.services.settings import AISettings, get_ai_settings
from app.utils import (
    archive_filename,
    excerpt,
    hash_file,
    iso_date,
    normalize_title,
    parse_date,
    safe_filename,
    strip_date_prefix,
)

_DATE_TOKEN = (
    r"(?<!\d)(?:19|20)\d{2}\s*(?:"
    r"[-/.]\s*\d{1,2}\s*[-/.]\s*\d{1,2}"
    r"|年\s*\d{1,2}\s*月\s*\d{1,2}\s*日?"
    r")(?!\d)"
)
_DATE_RANGE_RE = re.compile(
    rf"({_DATE_TOKEN})\s*(?:~|～|至|—|–|到|--|-)\s*({_DATE_TOKEN})"
)
_DATE_RE = re.compile(_DATE_TOKEN)
_LABEL_DATE_RE = re.compile(
    r"(?:获奖时间|获奖日期|发证日期|发证时间|颁发日期|授予日期|授予时间|取得时间|取得日期|"
    r"批准日期|批准时间|通过日期|发表日期|见刊日期|出版日期|立项日期|立项时间|签订日期|"
    r"认定日期|认定时间|考核日期|生效日期|填表时间|证书日期|落款日期|申报日期)"
    rf"\s*[:：]?\s*({_DATE_TOKEN})"
)
_RANGE_LABEL_RE = re.compile(
    r"(?:起止时间|起止日期|培训时间|项目周期|项目时间|聘期|任职时间|合同期限|服务时间|"
    rf"学习时间|工作周期|起止期限)\s*[:：]?\s*({_DATE_TOKEN})\s*(?:~|～|至|—|–|到|--|-)\s*({_DATE_TOKEN})"
)
_YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*(?:年度|学年|年)(?!\d)")
_ACADEMIC_YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*[-—/至]\s*((?:19|20)\d{2})\s*学年")


def _parse_token(token: str) -> str | None:
    text = str(token or "").strip()
    if not text:
        return None
    text = re.sub(r"\s+", "", text)
    text = text.replace("年", "-").replace("月", "-").replace("日", "")
    text = text.replace("/", "-").replace(".", "-")
    parts = [p for p in text.split("-") if p]
    if len(parts) != 3:
        return None
    try:
        d = parse_date(f"{int(parts[0]):04d}-{int(parts[1]):02d}-{int(parts[2]):02d}")
    except ValueError:
        return None
    if d is None or not (1990 <= d.year <= 2035):
        return None
    return d.isoformat()


def _filename_stem(name: str) -> str:
    return Path(str(name).replace("\\", "/")).stem


def _valid_dates(text: str) -> list[re.Match[str]]:
    out: list[re.Match[str]] = []
    for m in _DATE_RE.finditer(text or ""):
        # 排除出生日期等明显无关日期
        prefix = text[max(0, m.start() - 10) : m.start()]
        if any(word in prefix for word in ("出生", "生日", "身份证")):
            continue
        if _parse_token(m.group(0)):
            out.append(m)
    return out


def extract_dates(text: str, *, filename: str = "") -> dict[str, str | None]:
    """从文件名与正文提取认定日期及起止周期，作为大模型缺失时的回退。"""
    result: dict[str, str | None] = {"effective_date": None, "start_date": None, "end_date": None}
    fname = _filename_stem(filename)
    fm = _DATE_RANGE_RE.search(fname)
    if fm:
        s, e = _parse_token(fm.group(1)), _parse_token(fm.group(2))
        if s and e:
            result.update(effective_date=s, start_date=s, end_date=e)
    else:
        fdates = [_parse_token(m.group(0)) for m in _valid_dates(fname)]
        fdates = [d for d in fdates if d]
        if fdates:
            result["effective_date"] = fdates[0]

    body = text or ""
    label_match = _LABEL_DATE_RE.search(body)
    if label_match:
        labeled = _parse_token(label_match.group(1))
        if labeled:
            result["effective_date"] = labeled
    range_match = _RANGE_LABEL_RE.search(body)
    if not range_match:
        range_match = _DATE_RANGE_RE.search(body)
    if range_match:
        s, e = _parse_token(range_match.group(1)), _parse_token(range_match.group(2))
        if s and e:
            if not result["start_date"]:
                result["start_date"] = s
            if not result["end_date"]:
                result["end_date"] = e
            if not result["effective_date"]:
                result["effective_date"] = s

    if not result["effective_date"]:
        valid = [_parse_token(m.group(0)) for m in _valid_dates(body)]
        valid = [d for d in valid if d]
        if valid:
            result["effective_date"] = valid[0]

    if not result["effective_date"] and not result["start_date"]:
        # 仅有年度信息时的保守回退：学年/自然年，供人工复核。
        ay = _ACADEMIC_YEAR_RE.search(fname + "\n" + body[:3000])
        if ay:
            y1 = int(ay.group(1))
            result["start_date"] = f"{y1:04d}-09-01"
            result["end_date"] = f"{y1 + 1:04d}-08-31"
            result["effective_date"] = result["end_date"]
        else:
            ym = _YEAR_RE.search(fname) or _YEAR_RE.search(body[:3000])
            if ym and int(ym.group(1)) <= 2030:
                y = int(ym.group(1))
                result["start_date"] = f"{y:04d}-01-01"
                result["end_date"] = f"{y:04d}-12-31"
                result["effective_date"] = result["end_date"]
    return result


def _normalize_for_name(text: str) -> str:
    return re.sub(r"[\s\u200b\u3000·•,，。;；、:：()（）\[\]【】《》\"'“”‘’]", "", text or "")


def detect_subject(text: str, filename: str, profile: Profile) -> dict[str, Any]:
    """基于姓名与排除名单做保守的主体归属判定。"""
    combined = f"{filename}\n{text or ''}"
    compact = _normalize_for_name(combined)
    own_found: list[str] = []
    for name in profile.all_names:
        if name and (name in combined or name in compact):
            own_found.append(name)
    excluded_found: list[str] = []
    for name in profile.exclude_names:
        if name and name not in own_found and (name in combined or name in compact):
            excluded_found.append(name)

    if own_found:
        if excluded_found:
            return {
                "ownership": "own",
                "subject_name": profile.name or own_found[0],
                "evidence": f"命中目标申报人「{own_found[0]}」，也出现排除名单「{excluded_found[0]}」；请核对目标是否为实际参与人。",
                "own_found": own_found,
                "excluded_found": excluded_found,
                "confidence": 0.7,
            }
        return {
            "ownership": "own",
            "subject_name": profile.name or own_found[0],
            "evidence": f"在文件名或正文中命中目标申报人「{own_found[0]}」。",
            "own_found": own_found,
            "excluded_found": excluded_found,
            "confidence": 0.86,
        }
    if excluded_found:
        return {
            "ownership": "other",
            "subject_name": excluded_found[0],
            "evidence": f"正文/文件名命中排除名单「{excluded_found[0]}」，未命中目标申报人姓名。",
            "own_found": own_found,
            "excluded_found": excluded_found,
            "confidence": 0.9,
        }
    if not profile.name:
        return {
            "ownership": "uncertain",
            "subject_name": "",
            "evidence": "尚未在画像中设置本人姓名，无法自动校验主体归属。",
            "own_found": [],
            "excluded_found": [],
            "confidence": 0.2,
        }
    return {
        "ownership": "uncertain",
        "subject_name": "",
        "evidence": "正文/文件名未明确出现本人或排除名单姓名，需人工确认归属。",
        "own_found": [],
        "excluded_found": [],
        "confidence": 0.45,
    }


def classify_category(text: str, filename: str) -> dict[str, Any]:
    """基于关键词打分的 12 类分类回退。"""
    hay = f"{filename}\n{text or ''}".lower()
    scores: dict[str, float] = {}
    hits: dict[str, list[str]] = {}
    for code, keywords in CATEGORY_KEYWORDS.items():
        score = 0.0
        matched: list[str] = []
        for kw in keywords:
            count = hay.count(kw.lower())
            if count <= 0:
                continue
            matched.append(kw)
            score += 1.2 + min(count - 1, 2) * 0.5
            if kw.lower() in filename.lower():
                score += 3.0
        if code == "09" and ("指导学生" in hay or "指导参赛" in hay or "优秀指导教师" in hay):
            score += 7.0
        if code == "10" and ("班主任" in hay or "辅导员" in hay):
            score += 4.0
        if code == "02" and "继续教育" in hay:
            score += 3.0
        if code == "06" and ("第一作者" in hay or "独著" in hay or "论文" in filename.lower()):
            score += 2.5
        if code == "07" and ("软件著作权" in hay or "软著" in hay or "专利" in filename.lower()):
            score += 2.5
        if code == "04" and ("教改" in filename.lower() or "一流课程" in hay):
            score += 2.5
        if code == "05" and ("到款" in hay or "横向" in hay or "纵向" in hay or "科研" in filename.lower()):
            score += 2.0
        if code == "12" and ("年度考核" in hay or "述职报告" in hay or "个人总结" in hay):
            score += 3.0
        if code == "03" and ("课表" in hay or "课时统计" in hay or "教学工作任务" in hay):
            score += 2.5
        if code == "08" and ("获奖" in hay or "荣誉" in hay) and "指导学生" not in hay:
            score += 2.0
        if score > 0:
            scores[code] = score
            hits[code] = matched
    if scores:
        top = max(scores, key=lambda c: (scores[c], -int(c)))
        return {
            "category": top,
            "score": scores[top],
            "hits": hits[top],
            "scores": scores,
            "confident": scores[top] >= 5.0,
        }
    if "证书" in filename:
        return {"category": "01", "score": 0.5, "hits": ["证书"], "scores": {"01": 0.5}, "confident": False}
    return {"category": "12", "score": 0.0, "hits": [], "scores": {}, "confident": False}


_GENERIC_STEMS = re.compile(
    r"^(?:微信图片|微信截图|mmexport|IMG|DSC|DCIM|图片|照片|扫描件|扫描|新建|未命名|文档|文件|"
    r"image|photo|screenshot|download|新建\s*Microsoft\s*Word|Microsoft\s*Word|WPS|PDF)[_\-\s\d().]*$",
    re.IGNORECASE,
)
_GENERIC_TITLES = {"荣誉证书", "获奖证书", "证书", "结业证书", "培训证书", "聘书", "证明", "证明材料", "通知", "文件"}


def _clean_filename_title(filename: str) -> str:
    stem = _filename_stem(filename)
    stem = strip_date_prefix(stem.strip(" _-."))
    stem = re.sub(r"(?i)^(?:微信图片|微信截图|mmexport|IMG|DSC|Screenshot|image|photo)[_\-\s]*", "", stem)
    stem = re.sub(r"^(?:扫描件|扫描|新建文档|新建\s*Microsoft\s*Word\s*文档|Microsoft\s*Word\s*文档)", "", stem, flags=re.I)
    stem = stem.replace("_", " ").replace("-", " ")
    stem = re.sub(r"^[\s_\-—]+|[\s_\-—]+$", "", stem)
    stem = re.sub(r"\s+", " ", stem).strip()
    return stem


def _title_from_text(text: str) -> str:
    body = text or ""
    patterns = [
        r"荣获\s*[“\"「]?([^\n，。；;]{2,40})",
        r"获得\s*[“\"「]?([^\n，。；;]{2,40})",
        r"授予\s*[“\"「]?([^\n，。；;]{2,36})",
        r"关于(?:公布|表彰|开展|做好|组织|举办|认定|聘任)([^\n]{2,36}?)的通知",
        r"《([^《》\n]{2,48})》",
    ]
    for pat in patterns:
        m = re.search(pat, body)
        if m:
            val = re.sub(r"\s+", "", m.group(1)).strip("，。；;：: ")
            if len(val) >= 3 and val not in _GENERIC_TITLES:
                return val
    for line in body.splitlines():
        value = re.sub(r"\s+", " ", line).strip()
        if 4 <= len(value) <= 42 and value not in _GENERIC_TITLES and not re.fullmatch(r"[\d\s\-_.:/]+", value):
            if any(k in value for k in ("证书", "证明", "通知", "报告", "合同", "论文", "教材", "著作", "课表", "统计表", "登记表", "评审", "立项", "结题")):
                return value
    return ""


def guess_title(filename: str, text: str) -> tuple[str, str]:
    fname_title = _clean_filename_title(filename)
    if (
        fname_title
        and len(fname_title) >= 3
        and not _GENERIC_STEMS.match(fname_title)
        and not re.fullmatch(r"[\d\s_\-().]+", fname_title)
    ):
        # 文件名完整保留原名含义，最多 60 字
        return fname_title[:60], "filename"
    text_title = _title_from_text(text)
    if text_title:
        return text_title[:60], "text"
    return "", "none"


def _first_group(pattern: str, text: str, flags: int = 0) -> str:
    m = re.search(pattern, text or "", flags)
    if not m:
        return ""
    return re.sub(r"\s+", "", m.group(1)).strip("：:，。；;、 ")


def _labeled_value(text: str, labels: list[str], *, max_len: int = 40) -> str:
    label_expr = "|".join(re.escape(x) for x in labels)
    m = re.search(rf"(?:{label_expr})\s*[:：]\s*([^\n\r|;；]{{1,{max_len}}})", text or "")
    return re.sub(r"\s+", " ", m.group(1)).strip("：:，。；; ") if m else ""


def _detect_level(text: str) -> str:
    for level in (
        "国家级",
        "省部级",
        "省级",
        "市厅级",
        "厅局级",
        "市级",
        "校级",
        "院级",
        "区级",
        "县区级",
        "横向",
        "纵向",
    ):
        if level in (text or ""):
            return level
    for level in ("核心期刊", "CSSCI", "SCI", "EI", "北大核心", "普通期刊", "公开出版", "规划教材"):
        if level.lower() in (text or "").lower():
            return level
    return ""


def _detect_grade(text: str) -> str:
    for grade in ("特等奖", "一等奖", "二等奖", "三等奖", "金奖", "银奖", "铜奖", "优秀奖", "优胜奖"):
        if grade in (text or ""):
            return grade
    return ""


def _detect_rank(text: str) -> str:
    for word in ("第一作者", "通讯作者", "独著", "第二作者", "第三作者"):
        if word in (text or ""):
            return "独著" if word == "独著" else word
    m = re.search(r"(?:排名|排序|名次)\s*[:：]?\s*(\d+(?:\s*/\s*\d+)?)", text or "")
    if m:
        return re.sub(r"\s+", "", m.group(1))
    m = re.search(r"(?<![\d/])(\d)\s*/\s*(\d)(?![\d/])", text or "")
    if m:
        return f"{m.group(1)}/{m.group(2)}"
    return ""


def _extract_score(category: str, text: str) -> tuple[float | None, str]:
    body = text or ""
    if category == "02":
        m = re.search(r"(\d+(?:\.\d+)?)\s*学时", body)
        if m:
            return float(m.group(1)), "学时"
        return None, ""
    if category == "03":
        m = re.search(r"(\d+(?:\.\d+)?)\s*(?:总)?课时", body)
        if m:
            return float(m.group(1)), "课时"
        return None, ""
    if category in ("04", "05"):
        m = re.search(r"(\d+(?:\.\d+)?)\s*万元", body)
        if m:
            return float(m.group(1)), "万元"
        m = re.search(r"(\d+(?:\.\d+)?)\s*元", body)
        if m:
            return round(float(m.group(1)) / 10000.0, 4), "万元"
        return None, ""
    if category == "11":
        m = re.search(r"(\d+(?:\.\d+)?)\s*学时", body)
        if m:
            return float(m.group(1)), "学时"
        m = re.search(r"(\d+(?:\.\d+)?)\s*(?:服务)?课时", body)
        if m:
            return float(m.group(1)), "课时"
        return None, ""
    if category == "06":
        m = re.search(r"(\d+)\s*篇", body)
        if m:
            return float(m.group(1)), "篇"
    return None, ""


def _fields_for_category(category: str, title: str, text: str, score: float | None, unit: str) -> dict[str, Any]:
    body = text or ""
    fields: dict[str, Any] = {}
    if category == "01":
        fields["certificate_name"] = title
        issuing = _labeled_value(body, ["发证机关", "发证机构", "发证单位", "颁发单位", "授予单位", "批准机关"])
        if issuing:
            fields["issuing_org"] = issuing
        degree = _first_group(r"(博士研究生|硕士研究生|博士|硕士|学士|研究生|本科|专科)", body)
        if degree:
            fields["major_or_degree"] = degree
        level = _labeled_value(body, ["资格级别", "证书等级", "等级"])
        if level:
            fields["level"] = level
        valid = _labeled_value(body, ["有效期至", "有效期限至", "有效期"])
        if valid:
            fields["valid_until"] = valid
        cert_no = _labeled_value(body, ["证书编号", "证书号", "编号"])
        if cert_no:
            fields["certificate_no"] = cert_no
    elif category == "02":
        fields["project_name"] = title
        organizer = _labeled_value(body, ["组织单位", "主办单位", "承办单位", "培训单位", "培训机构"])
        if organizer:
            fields["organizer"] = organizer
        course_type = _first_group(r"(公需课程|专业课程|其他课程|一般公需课程|专业课|公需课)", body)
        if course_type:
            fields["course_type"] = course_type
        if score is not None:
            fields["hours"] = score
        result = _first_group(r"(成绩合格|考核合格|合格|优秀)", body)
        if result:
            fields["training_result"] = result
    elif category == "03":
        course = _labeled_value(body, ["课程名称", "主讲课程", "授课课程"])
        if course:
            fields["course_name"] = course
        if score is not None:
            fields["total_hours"] = score
        perf = _first_group(r"(?:教学业绩(?:考核)?等级|业绩等级)\s*[:：]?\s*(优秀|良好|合格|不合格)", body)
        if perf:
            fields["performance_level"] = perf
        semester = _first_group(r"(第一学期|第二学期|上学期|下学期)", body)
        if semester:
            fields["semester"] = semester
        ay = _ACADEMIC_YEAR_RE.search(body) or _ACADEMIC_YEAR_RE.search(title)
        if ay:
            fields["academic_year"] = f"{ay.group(1)}-{ay.group(2)}学年"
        cls = _labeled_value(body, ["班级人数", "学生人数", "人数"])
        if cls and re.search(r"\d", cls):
            m = re.search(r"\d+", cls)
            fields["class_size"] = int(m.group(0)) if m else cls
    elif category == "04":
        project = _labeled_value(body, ["项目名称", "课题名称", "课程名称", "团队名称"])
        fields["project_name"] = project or title
        level = _detect_level(body)
        if level:
            fields["level"] = level
        if score is not None:
            fields["funding_wan"] = score
        role = "主持" if any(w in body for w in ("主持", "负责人", "主持人")) else ("参与" if "参与" in body else "")
        if role:
            fields["role"] = role
        status = _first_group(r"(已结题|结题|在研|立项|进行中)", body)
        if status:
            fields["completion_status"] = "结题" if "结题" in status else status
    elif category == "05":
        project = _labeled_value(body, ["项目名称", "课题名称", "合同名称"])
        fields["project_name"] = project or title
        client = _labeled_value(body, ["委托单位", "委托方", "资助单位", "来源单位"])
        if client:
            fields["client_or_funder"] = client
        level = _detect_level(body)
        if level:
            fields["level"] = level
        if score is not None:
            fields["amount_wan"] = score
        role = "主持" if any(w in body for w in ("主持", "负责人", "主持人")) else ("参与" if "参与" in body else "")
        if role:
            fields["role"] = role
        status = _first_group(r"(已结题|结题|在研|立项|进行中)", body)
        if status:
            fields["completion_status"] = "结题" if "结题" in status else status
    elif category == "06":
        fields["title"] = title
        journal = _labeled_value(body, ["期刊名称", "刊物名称", "出版社", "发表期刊"])
        if not journal:
            journal = _first_group(r"《([^《》\n]{2,40})》", body)
        if journal:
            fields["journal_or_publisher"] = journal
        level = _detect_level(body)
        if level:
            fields["level"] = level
        author_rank = _detect_rank(body)
        if author_rank and not re.fullmatch(r"\d/\d", author_rank):
            fields["author_rank"] = author_rank
        elif "第一作者" in body or "独著" in body:
            fields["author_rank"] = "第一作者" if "第一作者" in body else "独著"
        order = _first_group(r"(?:作者排序|作者排名|排名)\s*[:：]?\s*(\d+\s*/\s*\d+)", body)
        if order:
            fields["author_order"] = re.sub(r"\s+", "", order)
        if "独著" in body:
            fields["author_rank"] = "独著"
        if "第一作者" in body:
            fields["author_rank"] = "第一作者"
    elif category == "07":
        fields["achievement_name"] = title
        if "软件著作权" in body or "软著" in body:
            fields["level"] = "软件著作权"
        elif "发明专利" in body:
            fields["level"] = "发明专利"
        elif "实用新型" in body:
            fields["level"] = "实用新型专利"
        elif "标准" in body:
            fields["level"] = "标准"
        cert_no = _labeled_value(body, ["证书编号", "专利号", "登记号", "标准号"])
        if cert_no:
            fields["certificate_no"] = cert_no
        rank = _detect_rank(body)
        if rank:
            fields["inventor_rank"] = rank
        status = _first_group(r"(已授权|授权|已受理|受理|已发布|发布|已转化|转化)", body)
        if status:
            fields["status"] = status
    elif category in ("08", "09"):
        fields["award_name" if category == "08" else "competition_name"] = title
        level = _detect_level(body)
        if level:
            fields["award_level"] = level
        grade = _detect_grade(body)
        if grade:
            fields["award_grade"] = grade
        org = _labeled_value(body, ["授奖单位", "颁奖单位", "主办单位", "组织单位", "授予单位"])
        if org:
            fields["issuing_org"] = org
        rank = _detect_rank(body)
        if rank:
            fields["ranking"] = rank
        if category == "09":
            stu = _labeled_value(body, ["参赛学生", "指导学生", "学生姓名"])
            if stu:
                fields["student_names"] = stu
    elif category == "10":
        position = ""
        for candidate in ("班主任", "辅导员", "社团指导教师", "学业导师", "青教导师", "结对导师", "心理助人"):
            if candidate in body or candidate in title:
                position = candidate
                break
        fields["position"] = position or title
        group = _labeled_value(body, ["班级", "社团", "指导对象", "所带班级"])
        if group:
            fields["class_or_group"] = group
    elif category == "11":
        service = ""
        for candidate in ("公益培训", "志愿服务", "科普", "技术服务", "企业培训", "社会培训", "社区服务"):
            if candidate in body or candidate in title:
                service = candidate
                break
        if service:
            fields["service_form"] = service
        loc = _labeled_value(body, ["服务地点", "服务对象", "地点"])
        if loc:
            fields["location"] = loc
        if score is not None:
            fields["hours"] = score
        people = _first_group(r"(\d+)\s*人次", body)
        if people:
            fields["beneficiaries"] = int(people)
    elif category == "12":
        ay = _first_group(r"((?:19|20)\d{2})\s*年度", body)
        if not ay:
            ay = _first_group(r"((?:19|20)\d{2})\s*年度", title)
        if ay:
            fields["assessment_year"] = ay
        employer = _labeled_value(body, ["用人单位", "工作单位", "考核单位"])
        if employer:
            fields["employer"] = employer
        level = _first_group(r"(?:考核等次|考核结果|评定等次)\s*[:：]?\s*(优秀|合格|基本合格|不合格)", body)
        if level:
            fields["assessment_level"] = level
        if any(w in body or w in title for w in ("述职", "个人总结", "工作总结")):
            fields["report_type"] = "述职报告"
        elif any(w in body or w in title for w in ("年度考核", "考核登记")):
            fields["report_type"] = "年度考核表"
    return {k: v for k, v in fields.items() if v not in (None, "", [])}


def _project_group(category: str, fields: dict[str, Any]) -> str:
    if category not in ("04", "05"):
        return ""
    name = str(fields.get("project_name") or "").strip()
    if not name:
        return ""
    digest = hashlib.md5(name.encode("utf-8"), usedforsecurity=False).hexdigest()[:6].upper()
    return f"PG-{digest}"


def _local_analysis(content: DocumentContent, profile: Profile) -> tuple[dict[str, Any], dict[str, Any]]:
    text = content.combined_text or ""
    subject = detect_subject(text, content.filename, profile)
    cls = classify_category(text, content.filename)
    category = cls["category"]
    dates = extract_dates(text, filename=content.filename)
    raw_title, title_source = guess_title(content.filename, text)
    title = normalize_title(raw_title or f"{CATEGORY_BY_CODE[category].name}材料", content.filename)
    score, unit = _extract_score(category, text)
    fields = _fields_for_category(category, title, text, score, unit)
    for key in ("total_hours", "hours", "funding_wan", "amount_wan"):
        if key in fields:
            try:
                score = float(fields[key])
                unit = {"total_hours": "课时", "hours": "学时", "funding_wan": "万元", "amount_wan": "万元"}[key]
            except (TypeError, ValueError):
                pass
            break

    scenarios = list(DEFAULT_SCENARIOS)
    if category == "01":
        scenarios = ["职称评聘"]

    confidence = 0.24
    if content.combined_text:
        confidence += 0.13
    if cls["score"] >= 2.5:
        confidence += 0.16
    if cls["score"] >= 5:
        confidence += 0.1
    if subject["ownership"] in ("own", "other"):
        confidence += 0.12
    if title_source in ("filename", "text"):
        confidence += 0.05
    if dates["effective_date"]:
        confidence += 0.07
    confidence = min(0.88, round(confidence, 2))
    if subject["ownership"] == "uncertain":
        confidence = min(confidence, 0.58)
    if not content.combined_text:
        confidence = min(confidence, 0.35)

    reasons: list[str] = []
    if cls["hits"]:
        reasons.append("命中关键词：" + "、".join(cls["hits"][:4]))
    else:
        reasons.append("未命中明确分类关键词，暂归入 12 类，请人工调整")
    reasons.append(subject["evidence"])
    if dates["effective_date"]:
        reasons.append(f"认定日期回退为 {dates['effective_date']}")
    else:
        reasons.append("未识别到认定日期，需人工填写")
    if title_source == "none":
        reasons.append("材料名称由系统暂拟，需人工完善")
    if content.ocr_used:
        reasons.append("扫描件已使用本地 OCR 提取正文")

    proposal: dict[str, Any] = {
        "ownership": subject["ownership"],
        "subject_name": subject["subject_name"],
        "ownership_evidence": subject["evidence"],
        "category": category,
        "title": title,
        "effective_date": dates["effective_date"],
        "start_date": dates["start_date"],
        "end_date": dates["end_date"],
        "project_group": _project_group(category, fields),
        "scenarios": scenarios,
        "score_or_amount": score,
        "amount_unit": unit,
        "fields": fields,
        "confidence": confidence,
        "reasoning": "本地规则：" + "；".join(reasons),
    }
    meta = {
        "subject": subject,
        "category": cls,
        "dates": dates,
        "title_source": title_source,
    }
    return proposal, meta


def _clean_ai_result(
    raw: dict[str, Any],
    local: dict[str, Any],
    meta: dict[str, Any],
    profile: Profile,
    content: DocumentContent,
) -> dict[str, Any]:
    """校验 AI 输出并与本地规则保守融合，避免主体误判。"""
    proposal = dict(local)
    issues: list[str] = []
    ai_category = str(raw.get("category") or "").strip().zfill(2)
    if ai_category in CATEGORY_BY_CODE:
        proposal["category"] = ai_category
    else:
        issues.append(f"模型返回的类别 {ai_category!r} 无效，保留本地分类")

    ai_title = normalize_title(str(raw.get("title") or "").strip(), content.filename) if raw.get("title") else ""
    if ai_title and ai_title not in ("未命名材料",) and len(ai_title) >= 2:
        proposal["title"] = ai_title
    else:
        issues.append("模型未返回有效标题，保留本地标题")

    # 日期校验：无效/空值时回退到本地提取；合法的 AI 日期优先。
    ai_eff = iso_date(raw.get("effective_date")) if raw.get("effective_date") else None
    ai_start = iso_date(raw.get("start_date")) if raw.get("start_date") else None
    ai_end = iso_date(raw.get("end_date")) if raw.get("end_date") else None
    if ai_eff:
        proposal["effective_date"] = ai_eff
    if ai_start:
        proposal["start_date"] = ai_start
    if ai_end:
        proposal["end_date"] = ai_end
    if proposal["start_date"] and proposal["end_date"] and parse_date(proposal["start_date"]) > parse_date(proposal["end_date"]):
        issues.append("模型返回的起止日期顺序颠倒，已回退本地结果")
        proposal["start_date"] = local.get("start_date")
        proposal["end_date"] = local.get("end_date")
    if not proposal.get("effective_date") and proposal.get("start_date"):
        proposal["effective_date"] = proposal["start_date"]
    if not proposal.get("effective_date"):
        issues.append("仍未识别到认定日期，请人工填写")

    # 分类变更后，如果 AI 没有提供项目组，则不要沿用旧分类推导的项目组。
    if proposal["category"] != local["category"] and not raw.get("project_group"):
        proposal["project_group"] = ""

    ai_fields = raw.get("fields")
    merged_fields = dict(local.get("fields") or {})
    if isinstance(ai_fields, dict):
        for key, value in ai_fields.items():
            if value is None or value == "":
                continue
            merged_fields[str(key)] = value
        proposal["fields"] = merged_fields
    else:
        issues.append("模型 fields 非对象，保留本地字段")

    if raw.get("project_group"):
        proposal["project_group"] = str(raw.get("project_group")).strip()[:100]
    elif not proposal.get("project_group"):
        proposal["project_group"] = _project_group(proposal["category"], proposal.get("fields", {}))

    # 量化指标：AI 数值有效时优先；否则保留本地。
    ai_score = raw.get("score_or_amount")
    if ai_score is not None and ai_score != "":
        try:
            value = float(ai_score)
            if value >= 0:
                proposal["score_or_amount"] = value
        except (TypeError, ValueError):
            issues.append("模型 score_or_amount 非数字，保留本地结果")
    if raw.get("amount_unit"):
        proposal["amount_unit"] = str(raw.get("amount_unit")).strip()[:20]

    ai_scenarios = raw.get("scenarios")
    if isinstance(ai_scenarios, list):
        valid_scenarios = [s for s in SCENARIOS if s in ai_scenarios]
        if valid_scenarios:
            proposal["scenarios"] = valid_scenarios

    # ---- 主体归属安全融合 ----
    local_owner = local["ownership"]
    ai_owner = str(raw.get("ownership") or "").strip().lower()
    if ai_owner not in OWNERSHIP_LABELS:
        issues.append("模型 ownership 无效，保留本地归属判定")
        ai_owner = ""
    subject_meta = meta["subject"]
    final_owner = local_owner
    evidence = str(raw.get("ownership_evidence") or "").strip() or local["ownership_evidence"]
    if ai_owner:
        if ai_owner == local_owner:
            final_owner = ai_owner
        elif ai_owner == "own" and local_owner == "other":
            final_owner = "uncertain"
            evidence = "大模型判断为本人，但本地未检索到本人姓名且命中排除名单姓名；请人工确认归属。"
            issues.append("AI 归属与本地姓名校验不一致，已降级为待确认")
        elif ai_owner == "own" and local_owner == "uncertain":
            final_owner = "uncertain"
            evidence = "大模型判断为本人，但文本中未直接检索到本人姓名；请人工确认归属。"
            issues.append("AI 判本人但未命中姓名，已降级为待确认")
        elif ai_owner == "other" and local_owner == "own":
            final_owner = "uncertain"
            evidence = "大模型判断为非本人，但文本命中本人姓名；请人工确认归属。"
            issues.append("AI 判非本人但本地命中本人姓名，已降级为待确认")
        elif ai_owner == "other" and local_owner == "uncertain":
            final_owner = "other"
        else:
            final_owner = "uncertain"
    proposal["ownership"] = final_owner
    if final_owner == "own":
        proposal["subject_name"] = profile.name or str(raw.get("subject_name") or "")
    elif final_owner == "other":
        proposal["subject_name"] = str(raw.get("subject_name") or local.get("subject_name") or "").strip()
        if not proposal["subject_name"] and subject_meta.get("excluded_found"):
            proposal["subject_name"] = subject_meta["excluded_found"][0]
    else:
        proposal["subject_name"] = str(raw.get("subject_name") or "").strip() if local_owner == "uncertain" else ""
    proposal["ownership_evidence"] = evidence[:1000]

    try:
        conf = float(raw.get("confidence", local.get("confidence", 0.5)))
    except (TypeError, ValueError):
        conf = float(local.get("confidence", 0.5))
    conf = max(0.0, min(1.0, conf))
    if final_owner != ai_owner and ai_owner:
        conf = min(conf, 0.62)
    if final_owner == "uncertain":
        conf = min(conf, 0.68)
    proposal["confidence"] = round(conf, 2)
    reasoning = str(raw.get("reasoning") or "").strip()
    proposal["reasoning"] = reasoning or local.get("reasoning") or ""
    if issues:
        proposal["reasoning"] = (proposal["reasoning"] + "；校验提示：" + "；".join(issues)).strip("；")
    return proposal


def analyze_content(
    content: DocumentContent,
    profile: Profile,
    *,
    ai_settings: AISettings | None = None,
    use_ai: bool | None = None,
    ai_client: ai_service.LLMClient | None = None,
) -> dict[str, Any]:
    """核心分析入口：返回可直接用于复核台的 proposal。"""
    local, meta = _local_analysis(content, profile)
    settings = ai_settings or AISettings(
        enabled=False,
        provider="dashscope",
        base_url="",
        text_model="",
        vision_model="",
        timeout_seconds=90,
        max_retries=0,
    )
    if use_ai is None:
        use_ai = bool(settings.enabled and settings.configured)
    parser: dict[str, Any] = {
        "engine": "local",
        "ai_used": False,
        "ai_model": "",
        "ai_error": "",
        "text_source": content.text_source,
        "ocr_used": bool(content.ocr_used),
        "pages": content.pages,
        "warnings": list(content.warnings),
    }
    proposal = local
    if use_ai and settings.configured:
        try:
            raw = ai_service.analyze_with_ai(settings, content, profile, client=ai_client)
            proposal = _clean_ai_result(raw, local, meta, profile, content)
            parser["engine"] = "llm"
            parser["ai_used"] = True
            parser["ai_model"] = settings.vision_model if (settings.vision_model and content.images) else settings.text_model
            parser["provider"] = settings.provider
        except AIError as exc:
            parser["ai_error"] = str(exc)
            parser["warnings"].append("大模型识别失败，已自动降级为本地规则：" + str(exc))
        except Exception as exc:  # noqa: BLE001
            parser["ai_error"] = f"{type(exc).__name__}: {exc}"
            parser["warnings"].append("大模型识别异常，已自动降级为本地规则")
    elif use_ai and not settings.configured:
        parser["ai_error"] = "AI 未启用或未完整配置，使用本地规则"
    proposal["parser"] = parser
    return proposal


@dataclass
class AnalysisResult:
    proposal: dict[str, Any]
    preview_path: str
    text_excerpt: str
    filename: str
    file_md5: str


def analyze_path(
    lib: Library,
    path: str | Path,
    *,
    md5: str | None = None,
    original_name: str | None = None,
    profile: Profile | None = None,
    use_ai: bool | None = None,
    ai_settings: AISettings | None = None,
    ai_client: ai_service.LLMClient | None = None,
    do_ocr: bool = True,
    prepare_images: bool = True,
) -> AnalysisResult:
    p = Path(path)
    name = original_name or p.name
    file_md5 = md5 or hash_file(p)
    profile = profile or get_active_profile(lib)
    content = extractors.extract_content(
        p,
        md5=file_md5,
        previews_dir=lib.previews_dir,
        do_ocr=do_ocr,
        prepare_images=prepare_images,
    )
    content.filename = name
    settings = ai_settings or get_ai_settings(lib)
    proposal = analyze_content(
        content,
        profile,
        ai_settings=settings,
        use_ai=use_ai,
        ai_client=ai_client,
    )
    preview_rel = ""
    if content.preview_path:
        try:
            preview_rel = Path(content.preview_path).resolve().relative_to(lib.root.resolve()).as_posix()
        except ValueError:
            preview_rel = ""
    return AnalysisResult(
        proposal=proposal,
        preview_path=preview_rel,
        text_excerpt=excerpt(content.combined_text, 1200),
        filename=name,
        file_md5=file_md5,
    )


def quick_screen_text(path: str | Path, *, do_ocr: bool = True) -> tuple[str, list[str]]:
    return extractors.extract_first_page_text(path, do_ocr=do_ocr)
