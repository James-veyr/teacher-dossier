"""企业微信回调协议（SHA1 签名 / AES-CBC 加解密）与图片/文件消息处理。

协议要点（企业微信「自建应用」回调）：
* 签名：``sha1("".join(sorted([token, timestamp, nonce, msg_encrypt])))``；
* 加密：``AESKey = base64_decode(EncodingAESKey + "=")``（32 字节），``IV = AESKey[:16]``，
  AES-CBC + PKCS#7（block_size=32）；明文为
  ``random(16) + pack(">I", len(msg)) + msg + receive_id(corp_id)``，整体 Base64；
* GET 验证 URL：对 ``echostr`` 验签、解密后返回明文 msg；
* POST 回调：外层 XML 的 ``<Encrypt>`` 验签解密后得到内层消息 XML。

本模块导入时**不会**发起任何网络请求；所有 HTTP 调用只在函数被调用时发生，
且可注入 ``httpx.Client``（含 ``httpx.MockTransport``）便于离线测试。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import re
import struct
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import httpx
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from app.config import Library
from app.constants import MAX_UPLOAD_SIZE_MB
from app.services import inbox as inbox_service
from app.services.events import log_event
from app.services.settings import get_wecom_config
from app.utils import atomic_write_bytes, now_iso, safe_filename, unique_path

logger = logging.getLogger(__name__)

WECOM_API_BASE = "https://qyapi.weixin.qq.com"
WECOM_TOKEN_PATH = "/cgi-bin/gettoken"
WECOM_MEDIA_GET_PATH = "/cgi-bin/media/get"
WECOM_MESSAGE_SEND_PATH = "/cgi-bin/message/send"
WECOM_DEFAULT_TIMEOUT = 15.0
WECOM_MEDIA_TIMEOUT = 45.0
MAX_CALLBACK_XML_BYTES = 2 * 1024 * 1024
MAX_MEDIA_BYTES = MAX_UPLOAD_SIZE_MB * 1024 * 1024

_SIGN_FIELDS = ("token", "timestamp", "nonce", "msg_encrypt")


# --------------------------------------------------------------------------- #
# 异常
# --------------------------------------------------------------------------- #
class WeComCryptoError(ValueError):
    """回调签名/加解密/XML 格式错误。"""


class WeComAPIError(RuntimeError):
    """企业微信 API 调用失败或配置不完整。"""


# --------------------------------------------------------------------------- #
# 纯函数：签名 / 加解密 / XML
# --------------------------------------------------------------------------- #
def sign(token: str, timestamp: str | int, nonce: str, encrypt: str) -> str:
    """企业微信回调签名：sha1(排序后的 token,timestamp,nonce,encrypt 拼接)。"""
    parts = sorted(str(x) for x in (token, timestamp, nonce, encrypt))
    return hashlib.sha1("".join(parts).encode("utf-8")).hexdigest()


def verify(token: str, timestamp: str | int, nonce: str, encrypt: str, signature: str) -> bool:
    """常量时间比较签名是否合法。"""
    expected = sign(token, timestamp, nonce, encrypt)
    return hmac.compare_digest(expected, str(signature or "").strip().lower())


# 语义别名，便于调用方按需选择
verify_signature = verify


def _decode_aes_key(encoding_aes_key: str) -> bytes:
    key_text = str(encoding_aes_key or "").strip()
    if len(key_text) != 43:
        raise WeComCryptoError(f"EncodingAESKey 应为 43 位（当前 {len(key_text)} 位）")
    try:
        key = base64.b64decode(key_text + "=", validate=True)
    except (binascii.Error, ValueError) as exc:
        raise WeComCryptoError("EncodingAESKey 不是合法的 Base64 字符串") from exc
    if len(key) != 32:
        raise WeComCryptoError("EncodingAESKey 解码后应为 32 字节")
    return key


def _pkcs7_pad(data: bytes, block_size: int = 32) -> bytes:
    pad = block_size - (len(data) % block_size)
    if pad == 0:
        pad = block_size
    return data + bytes([pad]) * pad


def _pkcs7_unpad(data: bytes, block_size: int = 32) -> bytes:
    if not data:
        raise WeComCryptoError("解密结果为空")
    pad = data[-1]
    if pad < 1 or pad > block_size or pad > len(data):
        raise WeComCryptoError("解密数据 PKCS#7 填充无效")
    if data[-pad:] != bytes([pad]) * pad:
        raise WeComCryptoError("解密数据 PKCS#7 填充无效")
    return data[:-pad]


def _pack_packet(message: str, corp_id: str, random_prefix: bytes) -> bytes:
    if len(random_prefix) != 16:
        raise WeComCryptoError("随机前缀必须为 16 字节")
    msg_bytes = str(message).encode("utf-8")
    corp_bytes = str(corp_id or "").encode("utf-8")
    return random_prefix + struct.pack(">I", len(msg_bytes)) + msg_bytes + corp_bytes


def _unpack_packet(raw: bytes) -> tuple[str, str]:
    if len(raw) < 20:
        raise WeComCryptoError("解密后的明文长度不足")
    body = raw[16:]
    (msg_len,) = struct.unpack(">I", body[:4])
    if msg_len > len(body) - 4:
        raise WeComCryptoError("解密后的消息长度字段超出范围")
    msg_bytes = body[4 : 4 + msg_len]
    receive_bytes = body[4 + msg_len :]
    try:
        message = msg_bytes.decode("utf-8")
        receive_id = receive_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise WeComCryptoError("解密后的消息不是合法 UTF-8") from exc
    return message, receive_id


def decrypt_packet(
    encoding_aes_key: str, encrypted: str, corp_id: str = ""
) -> tuple[str, str]:
    """解密回调密文，返回 ``(message, receive_id)``；``corp_id`` 非空时校验接收方。"""
    key = _decode_aes_key(encoding_aes_key)
    # Base64 在 XML/CDATA 传输中可能被折行：去掉所有空白后再严格解码。
    ciphertext_text = re.sub(r"\s+", "", str(encrypted or ""))
    if not ciphertext_text:
        raise WeComCryptoError("密文为空")
    try:
        ciphertext = base64.b64decode(ciphertext_text, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise WeComCryptoError("密文不是合法的 Base64") from exc
    if not ciphertext or len(ciphertext) % 16 != 0:
        raise WeComCryptoError("密文长度不是 AES 块长度的整数倍")
    try:
        decryptor = Cipher(algorithms.AES(key), modes.CBC(key[:16])).decryptor()
        raw = decryptor.update(ciphertext) + decryptor.finalize()
    except Exception as exc:  # noqa: BLE001
        raise WeComCryptoError(f"AES 解密失败：{exc}") from exc
    plain = _pkcs7_unpad(raw, 32)
    message, receive_id = _unpack_packet(plain)
    expected = str(corp_id or "").strip()
    if expected and receive_id != expected:
        raise WeComCryptoError("回调消息的接收方 CorpID 与本地配置不一致")
    return message, receive_id


def decrypt(encoding_aes_key: str, encrypted: str, corp_id: str = "") -> str:
    """解密回调密文并返回消息明文（校验 CorpID）。"""
    message, _ = decrypt_packet(encoding_aes_key, encrypted, corp_id=corp_id)
    return message


def encrypt(
    encoding_aes_key: str,
    plaintext: str,
    corp_id: str = "",
    *,
    random_prefix: bytes | None = None,
) -> str:
    """按企业微信协议加密消息，返回 Base64 密文（测试/被动回复/构造 echostr 用）。"""
    key = _decode_aes_key(encoding_aes_key)
    prefix = random_prefix if random_prefix is not None else os.urandom(16)
    raw = _pack_packet(plaintext, corp_id, prefix)
    padded = _pkcs7_pad(raw, 32)
    encryptor = Cipher(algorithms.AES(key), modes.CBC(key[:16])).encryptor()
    ciphertext = encryptor.update(padded) + encryptor.finalize()
    return base64.b64encode(ciphertext).decode("ascii")


def parse_xml_fields(xml_text: str | bytes) -> dict[str, str]:
    """安全解析企业微信回调 XML（禁用实体展开，限制体积），返回一层字段 dict。"""
    if isinstance(xml_text, (bytes, bytearray)):
        if len(xml_text) > MAX_CALLBACK_XML_BYTES:
            raise WeComCryptoError("回调 XML 过大")
        try:
            text = bytes(xml_text).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise WeComCryptoError("回调 XML 不是合法 UTF-8") from exc
    else:
        text = str(xml_text or "")
        if len(text.encode("utf-8", errors="ignore")) > MAX_CALLBACK_XML_BYTES:
            raise WeComCryptoError("回调 XML 过大")
    text = text.strip()
    if not text:
        raise WeComCryptoError("回调 XML 为空")
    # 显式拒绝 DTD/实体声明，避免任何实体扩展攻击面（企业微信回调不需要 DTD）。
    if "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():
        raise WeComCryptoError("回调 XML 不允许包含 DOCTYPE/ENTITY 声明")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise WeComCryptoError(f"回调 XML 解析失败：{exc}") from exc
    tag = str(root.tag)
    if "}" in tag:
        tag = tag.split("}", 1)[1]
    if tag.lower() != "xml":
        raise WeComCryptoError("回调 XML 根节点应为 <xml>")
    fields: dict[str, str] = {}
    for child in list(root):
        key = str(child.tag)
        if "}" in key:
            key = key.split("}", 1)[1]
        fields[key] = (child.text or "").strip()
    return fields


# 别名：解析消息 XML
parse_message_xml = parse_xml_fields


# --------------------------------------------------------------------------- #
# 配置校验
# --------------------------------------------------------------------------- #
def validate_wecom_config(config: dict[str, Any] | None, *, require_notify: bool = False) -> list[str]:
    """返回中文配置问题列表（空列表=通过）。供 UI 保存前校验与 server 强制校验共用。"""
    cfg = config if isinstance(config, dict) else {}
    errors: list[str] = []
    corp_id = str(cfg.get("corp_id") or "").strip()
    token = str(cfg.get("token") or "").strip()
    aes_key = str(cfg.get("encoding_aes_key") or "").strip()
    corp_secret = str(cfg.get("corp_secret") or "").strip()
    agent_id = str(cfg.get("agent_id") or "").strip()
    if not corp_id:
        errors.append("缺少企业 ID（corp_id）")
    if not token:
        errors.append("缺少回调 Token")
    if not aes_key:
        errors.append("缺少 EncodingAESKey（43 位）")
    else:
        try:
            _decode_aes_key(aes_key)
        except WeComCryptoError as exc:
            errors.append(str(exc))
    if require_notify:
        if not corp_secret:
            errors.append("缺少应用 Secret（corp_secret），无法获取 access_token / 下载素材")
        if not agent_id:
            errors.append("缺少应用 AgentID（agent_id），无法发送主动通知")
    return errors


def is_wecom_configured(config: dict[str, Any] | None) -> bool:
    return not validate_wecom_config(config, require_notify=False)


def _can_notify(config: dict[str, Any]) -> bool:
    return bool(
        str(config.get("corp_id") or "").strip()
        and str(config.get("corp_secret") or "").strip()
        and str(config.get("agent_id") or "").strip()
    )


# --------------------------------------------------------------------------- #
# 企业微信 API（需要 corp_secret；测试可注入 httpx.MockTransport）
# --------------------------------------------------------------------------- #
@dataclass
class MediaFile:
    data: bytes
    filename: str = ""
    content_type: str = ""


_TOKEN_CACHE: dict[str, tuple[str, float]] = {}
_TOKEN_LOCK = threading.Lock()


def clear_token_cache() -> None:
    """清空 access_token 内存缓存（测试/切换企业时用）。"""
    with _TOKEN_LOCK:
        _TOKEN_CACHE.clear()


def _endpoint(path: str) -> str:
    return f"{WECOM_API_BASE}{path}"


def _json_error(resp: httpx.Response, action: str) -> dict[str, Any]:
    try:
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise WeComAPIError(f"{action}返回非 JSON（HTTP {resp.status_code}）") from exc
    if not isinstance(data, dict):
        raise WeComAPIError(f"{action}返回格式异常（HTTP {resp.status_code}）")
    errcode = data.get("errcode", 0)
    try:
        code = int(errcode or 0)
    except (TypeError, ValueError):
        code = -1
    if code != 0:
        raise WeComAPIError(f"{action}失败：errcode={errcode} errmsg={data.get('errmsg', '')}")
    return data


def fetch_access_token(
    corp_id: str,
    corp_secret: str,
    *,
    client: httpx.Client | None = None,
    timeout: float = WECOM_DEFAULT_TIMEOUT,
    use_cache: bool = True,
    force_refresh: bool = False,
) -> str:
    """获取应用 access_token（默认内存缓存到过期前 120 秒）。"""
    cid = str(corp_id or "").strip()
    secret = str(corp_secret or "").strip()
    if not cid or not secret:
        raise WeComAPIError("缺少 corp_id 或 corp_secret，无法获取 access_token")
    cache_key = f"{cid}:{secret}"
    now = time.time()
    if use_cache and not force_refresh:
        with _TOKEN_LOCK:
            cached = _TOKEN_CACHE.get(cache_key)
        if cached and cached[1] > now + 5:
            return cached[0]

    own_client = client is None
    http = client if client is not None else httpx.Client(timeout=timeout)
    try:
        try:
            resp = http.get(
                _endpoint(WECOM_TOKEN_PATH),
                params={"corpid": cid, "corpsecret": secret},
                timeout=timeout,
            )
        except httpx.HTTPError as exc:
            raise WeComAPIError(f"请求 access_token 失败：{type(exc).__name__}: {exc}") from exc
        if resp.status_code >= 400:
            raise WeComAPIError(f"请求 access_token 失败：HTTP {resp.status_code}")
        data = _json_error(resp, "获取 access_token ")
        token = str(data.get("access_token") or "").strip()
        if not token:
            raise WeComAPIError("获取 access_token 失败：响应缺少 access_token")
        try:
            expires_in = int(data.get("expires_in") or 7200)
        except (TypeError, ValueError):
            expires_in = 7200
        ttl = max(60, expires_in - 120)
        with _TOKEN_LOCK:
            _TOKEN_CACHE[cache_key] = (token, now + ttl)
        return token
    finally:
        if own_client:
            http.close()


def _filename_from_content_disposition(value: str) -> str:
    header = str(value or "")
    if not header:
        return ""
    match = re.search(r"filename\*\s*=\s*([^;]+)", header, re.IGNORECASE)
    if match:
        raw = match.group(1).strip().strip('"')
        if "''" in raw:
            raw = raw.split("''", 1)[1]
        name = unquote(raw)
        if name:
            return Path(name.replace("\\", "/")).name
    match = re.search(r'filename\s*=\s*"([^"]*)"', header, re.IGNORECASE)
    if match:
        return Path(match.group(1).replace("\\", "/")).name
    match = re.search(r"filename\s*=\s*([^;\s]+)", header, re.IGNORECASE)
    if match:
        return Path(unquote(match.group(1)).replace("\\", "/")).name
    return ""


def _content_type(resp: httpx.Response) -> str:
    return str(resp.headers.get("content-type") or "").split(";", 1)[0].strip().lower()


def _is_json_response(resp: httpx.Response) -> bool:
    ctype = _content_type(resp)
    if "json" in ctype:
        return True
    return resp.content[:1] == b"{" and "image/" not in ctype


def download_media(
    access_token: str,
    media_id: str,
    *,
    client: httpx.Client | None = None,
    timeout: float = WECOM_MEDIA_TIMEOUT,
    max_bytes: int = MAX_MEDIA_BYTES,
) -> MediaFile:
    """通过 ``media/get`` 下载临时素材（文件/图片）。失败抛 ``WeComAPIError``。"""
    token = str(access_token or "").strip()
    mid = str(media_id or "").strip()
    if not token or not mid:
        raise WeComAPIError("缺少 access_token 或 media_id，无法下载素材")
    own_client = client is None
    http = client if client is not None else httpx.Client(timeout=timeout)
    try:
        try:
            resp = http.get(
                _endpoint(WECOM_MEDIA_GET_PATH),
                params={"access_token": token, "media_id": mid},
                timeout=timeout,
            )
        except httpx.HTTPError as exc:
            raise WeComAPIError(f"下载企业微信素材失败：{type(exc).__name__}: {exc}") from exc
        if resp.status_code >= 400:
            raise WeComAPIError(f"下载企业微信素材失败：HTTP {resp.status_code}")
        if _is_json_response(resp):
            # 出错时企业微信会返回 JSON（errcode/errmsg）；若 errcode==0 则继续按二进制处理。
            try:
                payload = resp.json()
            except Exception as exc:  # noqa: BLE001
                raise WeComAPIError("下载企业微信素材返回了无法解析的 JSON") from exc
            if isinstance(payload, dict) and int(payload.get("errcode") or 0) != 0:
                raise WeComAPIError(
                    f"下载企业微信素材失败：errcode={payload.get('errcode')} errmsg={payload.get('errmsg', '')}"
                )
            # errcode==0 的 JSON 不是有效素材
            raise WeComAPIError("下载企业微信素材失败：返回了 JSON 而非文件内容")
        data = resp.content
        if not data:
            raise WeComAPIError("下载企业微信素材失败：返回内容为空")
        if len(data) > max_bytes:
            raise WeComAPIError(
                f"企业微信素材过大（{len(data)} 字节，超过上限 {max_bytes} 字节）"
            )
        filename = _filename_from_content_disposition(resp.headers.get("content-disposition", ""))
        return MediaFile(data=data, filename=filename, content_type=_content_type(resp))
    finally:
        if own_client:
            http.close()


def send_text_message(
    config: dict[str, Any] | None,
    to_user: str,
    content: str,
    *,
    client: httpx.Client | None = None,
    timeout: float = WECOM_DEFAULT_TIMEOUT,
) -> bool:
    """发送应用文本消息（主动通知）。**最佳努力：任何异常都返回 False，不抛。**"""
    try:
        cfg = config if isinstance(config, dict) else {}
        corp_id = str(cfg.get("corp_id") or "").strip()
        corp_secret = str(cfg.get("corp_secret") or "").strip()
        agent_raw = str(cfg.get("agent_id") or "").strip()
        user = str(to_user or "").strip()
        text = str(content or "").strip()
        if not (corp_id and corp_secret and agent_raw and user and text):
            return False
        agentid: int | str = int(agent_raw) if re.fullmatch(r"-?\d+", agent_raw) else agent_raw
        token = fetch_access_token(corp_id, corp_secret, client=client, timeout=timeout)
        payload = {
            "touser": user,
            "msgtype": "text",
            "agentid": agentid,
            "text": {"content": text[:2000]},
            "safe": 0,
        }
        own_client = client is None
        http = client if client is not None else httpx.Client(timeout=timeout)
        try:
            resp = http.post(
                _endpoint(WECOM_MESSAGE_SEND_PATH),
                params={"access_token": token},
                json=payload,
                timeout=timeout,
            )
            if resp.status_code >= 400:
                logger.warning("企业微信消息发送 HTTP %s", resp.status_code)
                return False
            data = resp.json()
            if not isinstance(data, dict):
                return False
            return int(data.get("errcode") or 0) == 0
        finally:
            if own_client:
                http.close()
    except Exception:  # noqa: BLE001 - 主动通知永远 best effort
        logger.warning("企业微信主动消息发送失败（已忽略）", exc_info=True)
        return False


# --------------------------------------------------------------------------- #
# 收件箱落地
# --------------------------------------------------------------------------- #
_CONTENT_TYPE_EXT: dict[str, str] = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/pjpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
    "image/webp": ".webp",
    "image/tiff": ".tiff",
    "application/pdf": ".pdf",
    "text/plain": ".txt",
    "text/markdown": ".md",
    "application/zip": ".zip",
    "application/msword": ".doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.ms-excel": ".xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
}
_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tif", ".tiff")


def _ext_from_content_type(content_type: str) -> str:
    return _CONTENT_TYPE_EXT.get(str(content_type or "").strip().lower(), "")


def _message_text(message: dict[str, Any], key: str, default: str = "") -> str:
    value = message.get(key, default)
    return "" if value is None else str(value).strip()


def _stable_msg_id(message: dict[str, Any]) -> str:
    """由 MsgId（或回退到内容指纹）生成稳定的文件名片段，便于回调重试幂等。"""
    raw = re.sub(r"[^0-9A-Za-z_-]", "", _message_text(message, "MsgId"))
    if raw:
        return raw[:40]
    fingerprint = "|".join(
        [
            _message_text(message, "FromUserName"),
            _message_text(message, "CreateTime"),
            _message_text(message, "MsgType"),
            _message_text(message, "MediaId"),
            _message_text(message, "FileName"),
        ]
    )
    return "t" + hashlib.md5(fingerprint.encode("utf-8"), usedforsecurity=False).hexdigest()[:14]


def _landing_filename(message: dict[str, Any], media: MediaFile) -> str:
    """生成落地到收件箱的确定性文件名：``wecom_<msgid>_<原名>`` / 图片 ``wecom_<msgid>.<ext>``。"""
    msg_id = _stable_msg_id(message)
    msg_type = _message_text(message, "MsgType").lower()
    if msg_type == "image":
        ext = ""
        dl_ext = Path(media.filename).suffix.lower() if media.filename else ""
        if dl_ext in _IMAGE_EXTS:
            ext = dl_ext
        ext = ext or _ext_from_content_type(media.content_type) or ".jpg"
        return f"wecom_{msg_id}{ext}"
    original = _message_text(message, "FileName") or media.filename or ""
    original = original.replace("\\", "/").split("/")[-1].strip()
    original = safe_filename(original, max_len=110, default="微信文件")
    stem = Path(original).stem
    ext = Path(original).suffix.lower()
    if not ext:
        dl_ext = Path(media.filename).suffix.lower() if media.filename else ""
        ext = dl_ext or _ext_from_content_type(media.content_type) or ""
    stem = safe_filename(stem, max_len=80, default="微信文件")
    return f"wecom_{msg_id}_{stem}{ext}"


def _save_landing_file(lib: Library, filename: str, data: bytes) -> Path:
    """把素材写入收件箱；同内容同路径直接复用，不同内容则追加唯一后缀，绝不覆盖。"""
    inbox = lib.inbox_dir
    inbox.mkdir(parents=True, exist_ok=True)
    target = inbox / safe_filename(filename, max_len=150, default="wecom_file")
    if target.exists():
        try:
            if target.read_bytes() == data:
                return target
        except OSError:
            pass
        target = unique_path(inbox, target.name)
    atomic_write_bytes(target, data)
    return target


def _download_pic_url(pic_url: str, *, client: httpx.Client | None = None, timeout: float = WECOM_MEDIA_TIMEOUT) -> MediaFile:
    url = str(pic_url or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise WeComAPIError("图片 PicUrl 不是合法的 http(s) 地址")
    own_client = client is None
    http = client if client is not None else httpx.Client(timeout=timeout, follow_redirects=True)
    try:
        try:
            resp = http.get(url, timeout=timeout)
        except httpx.HTTPError as exc:
            raise WeComAPIError(f"下载图片 PicUrl 失败：{type(exc).__name__}: {exc}") from exc
        if resp.status_code >= 400:
            raise WeComAPIError(f"下载图片 PicUrl 失败：HTTP {resp.status_code}")
        data = resp.content
        if not data:
            raise WeComAPIError("下载图片 PicUrl 失败：返回内容为空")
        if len(data) > MAX_MEDIA_BYTES:
            raise WeComAPIError("企业微信图片过大")
        return MediaFile(
            data=data,
            filename=_filename_from_content_disposition(resp.headers.get("content-disposition", "")),
            content_type=_content_type(resp),
        )
    finally:
        if own_client:
            http.close()


def _fetch_media(
    message: dict[str, Any],
    config: dict[str, Any],
    *,
    client: httpx.Client | None = None,
) -> MediaFile:
    corp_id = str(config.get("corp_id") or "").strip()
    corp_secret = str(config.get("corp_secret") or "").strip()
    if not corp_id or not corp_secret:
        raise WeComAPIError("企业微信配置不完整：缺少 corp_id 或 corp_secret，无法获取素材")
    media_id = _message_text(message, "MediaId")
    msg_type = _message_text(message, "MsgType").lower()
    pic_url = _message_text(message, "PicUrl")
    if media_id:
        token = fetch_access_token(corp_id, corp_secret, client=client)
        return download_media(token, media_id, client=client)
    if msg_type == "image" and pic_url:
        return _download_pic_url(pic_url, client=client)
    raise WeComAPIError("回调消息缺少 MediaId（或图片 PicUrl），无法下载素材")


# --------------------------------------------------------------------------- #
# 通知文案与消息处理
# --------------------------------------------------------------------------- #
def _reply_text(result: dict[str, Any], display_name: str) -> str:
    status = str(result.get("status") or "")
    name = display_name or Path(str(result.get("path") or "")).name or "文件"
    review_id = result.get("review_id")
    if status == "created":
        suffix = f"（复核项 #{review_id}）" if review_id is not None else ""
        return f"已收到《{name}》，已进入人工复核台{suffix}，请到电脑端「人工复核台」确认归档。"
    if status == "quarantined":
        return f"已收到《{name}》。识别到疑似非本人材料，已移入隔离区，未写入个人底库。"
    if status == "duplicate_pending":
        suffix = f"（#{review_id}）" if review_id is not None else ""
        return f"《{name}》已在人工复核台等待确认{suffix}，无需重复发送。"
    if status == "duplicate_archived":
        return f"《{name}》已在材料底库中（MD5 重复），无需重复发送。"
    if status == "skipped_unsupported":
        return f"《{name}》格式暂不支持，请发送图片、PDF、Word、Excel 或 TXT 文件。"
    if status == "skipped_unchanged":
        return f"《{name}》已处理过，无需重复发送。"
    return f"《{name}》处理失败：{result.get('message') or '请稍后重试或到电脑端收件箱查看'}"


def _notify_user(
    config: dict[str, Any],
    to_user: str,
    content: str,
    *,
    client: httpx.Client | None,
) -> bool:
    if not _can_notify(config) or not str(to_user or "").strip():
        return False
    return send_text_message(config, to_user, content, client=client)


def process_wecom_message(
    lib: Library,
    message: dict[str, Any] | str | bytes,
    *,
    config: dict[str, Any] | None = None,
    client: httpx.Client | None = None,
    notify: bool = True,
    use_ai: bool | None = None,
) -> dict[str, Any]:
    """处理一条已解密的企业微信消息（图片/文件）。

    流程：取 access_token → 下载素材 → 保存到收件箱 → ``inbox.process_inbox_file``
    （source_type='wecom'）→ 主动文本通知结果（最佳努力）。永不抛异常，返回 dict：
    ``{status, message, msg_type, from_user, msg_id, path, review_id, notified, inbox_result?}``。
    """
    cfg = config if isinstance(config, dict) else get_wecom_config(lib)
    out: dict[str, Any] = {
        "status": "ignored",
        "message": "",
        "msg_type": "",
        "from_user": "",
        "msg_id": "",
        "path": "",
        "review_id": None,
        "notified": False,
    }
    try:
        fields = parse_xml_fields(message) if isinstance(message, (str, bytes, bytearray)) else message
        if not isinstance(fields, dict):
            raise WeComCryptoError("消息不是合法的字典/XML")
        msg = {str(k): ("" if v is None else str(v)) for k, v in fields.items()}
        msg_type = _message_text(msg, "MsgType").lower()
        from_user = _message_text(msg, "FromUserName")
        msg_id = _message_text(msg, "MsgId")
        out.update({"msg_type": msg_type, "from_user": from_user, "msg_id": msg_id})

        if msg_type == "event":
            event = _message_text(msg, "Event").lower()
            if notify and event == "subscribe" and from_user:
                out["notified"] = _notify_user(
                    cfg, from_user, "欢迎使用师材！请直接发送图片或文件（PDF/Word/Excel/TXT），我会自动识别并进入人工复核台。", client=client
                )
            out["message"] = f"事件消息（{event or 'unknown'}）已忽略"
            return out

        if msg_type not in ("file", "image"):
            if notify and msg_type == "text" and from_user:
                out["notified"] = _notify_user(
                    cfg, from_user, "请直接发送图片或文件（PDF/Word/Excel/TXT），我会自动识别并进入人工复核台。", client=client
                )
            out["message"] = f"暂不处理 {msg_type or '未知'} 类型消息"
            return out

        media = _fetch_media(msg, cfg, client=client)
        filename = _landing_filename(msg, media)
        saved = _save_landing_file(lib, filename, media.data)
        out["path"] = str(saved)

        inbox_result = inbox_service.process_inbox_file(
            lib,
            saved,
            source_type="wecom",
            source_ref=msg_id or from_user,
            use_ai=use_ai,
            auto_quarantine=True,
        )
        out.update(
            {
                "status": str(inbox_result.get("status") or "error"),
                "message": str(inbox_result.get("message") or ""),
                "review_id": inbox_result.get("review_id"),
                "inbox_result": inbox_result,
            }
        )
        # 回调重试导致的 skipped_unchanged 不再重复通知，避免骚扰。
        if notify and out["status"] not in ("skipped_unchanged", "skipped_ignored") and from_user:
            out["notified"] = _notify_user(
                cfg, from_user, _reply_text(inbox_result, saved.name), client=client
            )
        return out
    except Exception as exc:  # noqa: BLE001 - 后台任务不能因单条消息异常崩溃
        message_text = f"{type(exc).__name__}: {exc}"
        logger.exception("企业微信消息处理失败")
        out["status"] = "error"
        out["message"] = message_text
        try:
            log_event(
                lib,
                "warning",
                "企业微信消息处理失败",
                message_text[:1000],
                entity_type="wecom",
                entity_id=str(out.get("msg_id") or ""),
            )
        except Exception:  # noqa: BLE001
            pass
        if notify and out.get("from_user"):
            try:
                out["notified"] = _notify_user(
                    cfg, str(out["from_user"]), "文件处理失败，请稍后重试，或到电脑端收件箱查看。", client=client
                )
            except Exception:  # noqa: BLE001
                pass
        return out


__all__ = [
    "WeComCryptoError",
    "WeComAPIError",
    "MediaFile",
    "sign",
    "verify",
    "verify_signature",
    "decrypt_packet",
    "decrypt",
    "encrypt",
    "parse_xml_fields",
    "parse_message_xml",
    "validate_wecom_config",
    "is_wecom_configured",
    "fetch_access_token",
    "clear_token_cache",
    "download_media",
    "send_text_message",
    "process_wecom_message",
]
