"""收件箱（sweep / watchdog / 幂等）与企业微信（签名/加解密/回调/消息落地）测试。

全部使用临时材料库与临时收件箱；企业微信 HTTP 调用一律用 ``httpx.MockTransport``
在进程内拦截，绝不向 qyapi.weixin.qq.com 发真实请求；也不启动常驻 HTTP 服务。
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import struct
import time
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from fastapi.testclient import TestClient

from app.db import session
from app.models import MaterialPayload
from app.services import archive, events, inbox, profiles, review, runtime, settings, wecom
from app.services.wecom_server import create_app
from app.utils import hash_file

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


# --------------------------------------------------------------------------- #
# 夹具 / 工具
# --------------------------------------------------------------------------- #
@pytest.fixture(autouse=True)
def _clean_state(monkeypatch):
    for name in ("WECOM_TOKEN", "WECOM_AES_KEY", "WECOM_CORP_SECRET"):
        monkeypatch.delenv(name, raising=False)
    wecom.clear_token_cache()
    try:
        inbox.stop_inbox_watcher()
    except Exception:  # noqa: BLE001
        pass
    yield
    try:
        inbox.stop_inbox_watcher()
    except Exception:  # noqa: BLE001
        pass
    try:
        runtime.shutdown_runtime()
    except Exception:  # noqa: BLE001
        pass
    wecom.clear_token_cache()


def _use_profile(lib, name: str = "张三", excludes: tuple[str, ...] = ("沈知远", "顾清和", "陆嘉禾")):
    active = profiles.get_active_profile(lib)
    return profiles.save_profile(
        lib,
        {"label": "测试画像", "name": name, "exclude_names": list(excludes)},
        profile_id=active.id,
        make_active=True,
    )


def _reviews(lib):
    return review.list_reviews(lib, status=None)


def _inbox_file(lib, name: str, text: str = "", *, raw: bytes | None = None) -> Path:
    p = lib.inbox_dir / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(raw if raw is not None else text.encode("utf-8"))
    return p


def _all_inbox_files(lib) -> list[Path]:
    return sorted(p for p in lib.inbox_dir.iterdir() if p.is_file())


def _new_aes_key() -> str:
    return base64.b64encode(os.urandom(32)).decode("ascii").rstrip("=")


def _save_wecom(
    lib,
    *,
    corp_id: str = "wwtest",
    token: str = "tok",
    aes_key: str | None = None,
    corp_secret: str = "sec",
    agent_id: str = "1000002",
    enabled: bool = True,
) -> str:
    key = aes_key or _new_aes_key()
    assert len(key) == 43
    settings.save_wecom_config(
        lib,
        {
            "enabled": enabled,
            "corp_id": corp_id,
            "agent_id": agent_id,
            "callback_url": "http://127.0.0.1:8787/api/wecom/callback",
        },
        token=token,
        encoding_aes_key=key,
        corp_secret=corp_secret,
    )
    return key


def _wait_until(predicate, timeout: float = 20.0, interval: float = 0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    return None


def _seen(lib, path: Path):
    seen = review.inbox_seen_for(lib, path)
    return dict(seen) if seen else None


def _count_materials(lib) -> int:
    with session(lib) as con:
        return int(con.execute("SELECT COUNT(*) FROM materials").fetchone()[0])


# --------------------------------------------------------------------------- #
# 1) 收件箱 sweep：支持格式、顶层限定、幂等、审计、心跳
# --------------------------------------------------------------------------- #
def test_sweep_inbox_processes_top_level_supported_files_idempotently(lib, tmp_path):
    _use_profile(lib)
    a_text = "张三 2024年度考核登记表 2024年12月31日 优秀"
    a = _inbox_file(lib, "张三_2024-06-30_年度考核登记表.txt", a_text)
    b = _inbox_file(lib, "继续教育证明.txt", "继续教育 培训证书 40学时 2024年6月30日")
    bad = _inbox_file(lib, "notice.exe", raw=b"MZ-not-supported")
    hidden = _inbox_file(lib, ".hidden.txt", "张三 年度考核 2024年12月31日")
    temp = _inbox_file(lib, "~$临时文档.docx", "张三 年度考核")
    sub = _inbox_file(lib, "sub/张三_子目录证书.txt", "张三 职称证书 2024年6月30日")
    outside = tmp_path / "outside.txt"
    outside.write_text("张三 职称证书 2024年6月30日", encoding="utf-8")

    results = inbox.sweep_inbox(lib)
    by_name = {Path(r["path"]).name: r for r in results}
    assert set(by_name) == {a.name, b.name, bad.name}, "sweep 只应处理收件箱顶层、非隐藏/非临时文件"
    assert by_name[a.name]["status"] == "created"
    assert by_name[b.name]["status"] == "created"
    assert by_name[bad.name]["status"] == "skipped_unsupported"
    assert len(results) == 3

    reviews = _reviews(lib)
    assert {r.original_name for r in reviews} == {a.name, b.name}
    a_review = next(r for r in reviews if r.original_name == a.name)
    b_review = next(r for r in reviews if r.original_name == b.name)
    assert a_review.source_type == "inbox" and b_review.source_type == "inbox"
    assert a_review.source_ref == ""
    assert Path(a_review.source_path) == a and Path(b_review.source_path) == b
    assert a_review.status == "pending" and a_review.ownership == "own"
    assert a_review.hint_category and a_review.proposal.get("title")
    # 收件箱文件先复制到 staging，原件不被移动/修改
    assert a_review.staging_path and (lib.root / a_review.staging_path).exists()
    assert hash_file(lib.root / a_review.staging_path) == hash_file(a)
    assert a.read_bytes() == a_text.encode("utf-8") and b.exists()
    assert sub.exists() and hidden.exists() and temp.exists()
    assert _count_materials(lib) == 0

    # inbox_seen：处理过的有记录；忽略/越界/目录外的不写
    a_seen = _seen(lib, a)
    assert a_seen is not None
    assert a_seen["status"] == "created" and a_seen["review_id"] == a_review.id
    assert a_seen["file_md5"] == hash_file(a) == a_review.file_md5
    assert a_seen["size"] == a.stat().st_size and a_seen["mtime_ns"] == a.stat().st_mtime_ns
    assert _seen(lib, bad)["status"] == "skipped_unsupported"
    for p in (hidden, temp, sub, outside):
        assert _seen(lib, p) is None, p.name

    # 审计：收件箱事件 + 未支持格式 warning
    evs = events.list_events(lib, limit=50)
    assert any(e["kind"] == "inbox" and a.name in e["title"] for e in evs)
    assert any(e["kind"] == "warning" and bad.name in e["title"] for e in evs)

    # 心跳：没有 watcher 时记为 idle，并带 last_result
    hb = runtime.get_heartbeat(lib, "inbox")
    assert hb is not None and hb["status"] == "idle"
    assert hb["detail_data"]["last_result"] == "created"
    assert hb["detail_data"]["watcher_running"] is False
    assert hb["detail_data"]["watch_dir"] == str(lib.inbox_dir)

    # ---- 第二次 sweep：同路径同 size+mtime 全部 skipped_unchanged ----
    staging_before = sorted(p.name for p in (lib.root / "_staging").iterdir())
    results2 = inbox.sweep_inbox(lib)
    assert len(results2) == 3
    assert all(r["status"] == "skipped_unchanged" for r in results2)
    assert len(_reviews(lib)) == 2
    assert sorted(p.name for p in (lib.root / "_staging").iterdir()) == staging_before

    again = inbox.process_inbox_file(lib, a)
    assert again["status"] == "skipped_unchanged"
    assert again["existing_status"] == "created"
    assert again["review_id"] == a_review.id
    assert again.get("existing") is True
    assert len(_reviews(lib)) == 2

    # ---- 收件箱之外路径：skipped_outside，不读写数据库 ----
    out_result = inbox.process_inbox_file(lib, outside)
    assert out_result["status"] == "skipped_outside"
    assert "00_待分类收件箱" in out_result["message"]
    assert _seen(lib, outside) is None
    assert len(_reviews(lib)) == 2

    # ---- 不存在文件：不抛异常，返回 error，不写 inbox_seen ----
    missing = lib.inbox_dir / "nope.txt"
    miss_result = inbox.process_inbox_file(lib, missing)
    assert miss_result["status"] == "error"
    assert "无法读取" in miss_result["message"]
    assert _seen(lib, missing) is None
    assert runtime.get_heartbeat(lib, "inbox")["detail_data"]["last_error"]

    # ---- 同一路径内容/mtime 变化：重新处理并新建复核项 ----
    a.write_text("张三 2024年度考核登记表 2024年12月31日 优秀 更新版", encoding="utf-8")
    st = a.stat()
    os.utime(a, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000))
    updated = inbox.process_inbox_file(lib, a)
    assert updated["status"] == "created"
    assert updated["review_id"] != a_review.id
    assert len(_reviews(lib)) == 3
    assert _seen(lib, a)["review_id"] == updated["review_id"]


# --------------------------------------------------------------------------- #
# 2) 收件箱非本人：自动隔离（高置信度 other）且幂等
# --------------------------------------------------------------------------- #
def test_process_inbox_file_other_owned_is_auto_quarantined(lib):
    _use_profile(lib)
    other = _inbox_file(lib, "沈知远_荣誉证书.txt", "沈知远 荣获 优秀教师 荣誉称号 特发此证 2024年9月30日 一等奖")
    before = other.read_bytes()

    result = inbox.process_inbox_file(lib, other)
    assert result["status"] == "quarantined"
    assert result["review_id"] is not None
    r = review.get_review(lib, result["review_id"])
    assert r is not None and r.status == "quarantined" and r.ownership == "other"
    assert r.source_type == "inbox" and Path(r.source_path) == other
    assert r.quarantine_path
    qfile = lib.root / r.quarantine_path
    assert qfile.exists() and qfile.read_bytes() == before
    assert other.exists() and other.read_bytes() == before  # 原件不移动
    assert _count_materials(lib) == 0
    seen = _seen(lib, other)
    assert seen["status"] == "quarantined" and seen["review_id"] == r.id
    evs = events.list_events(lib, limit=50)
    assert any(e["kind"] == "quarantine" and "沈知远_荣誉证书.txt" in e["title"] for e in evs)

    # 幂等：再次调用不重复隔离
    q_before = sorted(p.name for p in lib.quarantine_dir.iterdir() if p.is_file())
    again = inbox.process_inbox_file(lib, other)
    assert again["status"] == "skipped_unchanged"
    assert again["existing_status"] == "quarantined"
    assert sorted(p.name for p in lib.quarantine_dir.iterdir() if p.is_file()) == q_before
    assert len(_reviews(lib)) == 1


# --------------------------------------------------------------------------- #
# 3) 收件箱归档后 MD5 重复归档 → duplicate_archived
# --------------------------------------------------------------------------- #
def test_inbox_archive_then_same_content_is_duplicate_archived(lib):
    _use_profile(lib)
    a = _inbox_file(lib, "张三_2024-06-30_年度考核登记表.txt", "张三 2024年度考核登记表 2024年12月31日 优秀")
    created = inbox.process_inbox_file(lib, a)
    assert created["status"] == "created"
    r = review.get_review(lib, created["review_id"])
    assert r is not None and r.status == "pending"
    staging = lib.root / r.staging_path
    assert staging.exists()

    material = archive.archive_review(lib, r.id, MaterialPayload.from_proposal(r.proposal, ownership="own"))
    assert (lib.root / material.stored_path).exists()
    assert a.exists()  # 收件箱原件保留
    assert not staging.exists()  # staging 清理
    assert review.get_review(lib, r.id).status == "archived"
    seen_after_archive = _seen(lib, a)
    assert seen_after_archive["status"] == "archived" and seen_after_archive["review_id"] == r.id

    # 同内容、不同文件名 → duplicate_archived，不新建复核项
    dup = _inbox_file(lib, "张三_年度考核登记表_副本.txt", "张三 2024年度考核登记表 2024年12月31日 优秀")
    result = inbox.process_inbox_file(lib, dup)
    assert result["status"] == "duplicate_archived"
    assert result["review_id"] is None
    assert result.get("material_id") == material.id
    assert len(_reviews(lib)) == 1
    assert _count_materials(lib) == 1
    assert _seen(lib, dup)["status"] == "duplicate_archived"
    assert dup.exists() and dup.read_bytes() == a.read_bytes()
    # 再次 sweep 均为 skipped_unchanged
    sweep = inbox.sweep_inbox(lib)
    assert len(sweep) == 2 and all(x["status"] == "skipped_unchanged" for x in sweep)
    assert len(_reviews(lib)) == 1


# --------------------------------------------------------------------------- #
# 4) watchdog：启动 sweep + 监听新文件；轮询兜底
# --------------------------------------------------------------------------- #
def test_inbox_watcher_sweeps_existing_and_watches_new_file(lib):
    _use_profile(lib)
    existing = _inbox_file(lib, "张三_2024-06-30_年度考核登记表.txt", "张三 2024年度考核登记表 2024年12月31日 优秀")

    watcher = inbox.start_inbox_watcher(
        lib, poll_interval=0.25, stability_seconds=0.25, tick_interval=0.05, heartbeat_interval=0.5
    )
    try:
        assert watcher.running is True
        assert inbox.is_inbox_watcher_running(lib) is True
        info = inbox.get_inbox_watcher_info(lib)
        assert info["running"] is True
        assert info["watch_dir"] == str(lib.inbox_dir)
        assert info["poll_interval"] == 0.25 and info["stability_seconds"] == 0.25
        assert info["pid"] == os.getpid() and info["started_at"]
        assert runtime.get_heartbeat(lib, "inbox")["status"] == "running"

        # 启动时 sweep 已处理的存量文件
        got_existing = _wait_until(lambda: [r for r in _reviews(lib) if r.original_name == existing.name])
        assert got_existing, "watcher 启动 sweep 未处理收件箱已有文件"
        assert runtime.get_heartbeat(lib, "inbox")["detail_data"]["watcher_running"] is True

        # 运行中投递的新文件（watchdog 事件；即使漏事件也有 0.25s 轮询兜底）
        new = _inbox_file(lib, "李四_继续教育证明.txt", "李四 继续教育 培训证书 40学时 2024年6月30日")
        got_new = _wait_until(lambda: [r for r in _reviews(lib) if r.original_name == new.name])
        assert got_new, "watcher 未处理运行中新增的收件箱文件"
        assert got_new[0].source_type == "inbox"

        def _watcher_caught_up():
            current = inbox.get_inbox_watcher_info(lib)
            if current["running"] and current["processed"] >= 2 and current["last_result"] == "created":
                return current
            return None

        info = _wait_until(_watcher_caught_up, timeout=10)
        assert info, "watcher 处理完新文件后计数/状态未及时更新"

        def _heartbeat_caught_up():
            current = runtime.get_heartbeat(lib, "inbox")
            data = (current or {}).get("detail_data") or {}
            if current and current["status"] == "running" and data.get("processed", 0) >= 2:
                return current
            return None

        hb = _wait_until(_heartbeat_caught_up, timeout=10)
        assert hb, "watcher 心跳未反映最新处理计数"
        assert hb["detail_data"]["last_result"] == "created"
        assert existing.exists() and new.exists()
    finally:
        inbox.stop_inbox_watcher()

    assert inbox.is_inbox_watcher_running(lib) is False
    assert watcher.running is False
    assert inbox.get_inbox_watcher_info(lib)["running"] is False
    assert runtime.get_heartbeat(lib, "inbox")["status"] == "stopped"
    assert {r.original_name for r in _reviews(lib)} == {existing.name, new.name}


def test_inbox_watcher_polling_fallback_without_observer(lib):
    _use_profile(lib)
    try:
        watcher = inbox.start_inbox_watcher(
            lib,
            poll_interval=0.2,
            stability_seconds=0.2,
            tick_interval=0.05,
            heartbeat_interval=0.5,
            use_observer=False,
        )
        assert watcher.running is True
        info = inbox.get_inbox_watcher_info(lib)
        assert info["running"] is True and info["observer_running"] is False

        new = _inbox_file(lib, "王五_职称证书.txt", "王五 职称证书 2024年6月30日")
        got = _wait_until(lambda: [r for r in _reviews(lib) if r.original_name == new.name], timeout=15)
        assert got, "无 watchdog observer 时轮询兜底未处理新文件"
        assert got[0].ownership == "uncertain"  # 王五 既非本人也非排除名单 → 待确认
        assert got[0].source_type == "inbox"
        assert runtime.get_heartbeat(lib, "inbox")["status"] == "running"
    finally:
        inbox.stop_inbox_watcher()
    assert runtime.get_heartbeat(lib, "inbox")["status"] == "stopped"


# --------------------------------------------------------------------------- #
# 5) 企业微信纯函数：签名 / 加解密 / XML
# --------------------------------------------------------------------------- #
def test_sign_and_verify_known_vector():
    token, ts, nonce, encrypt = "QDG6eK", "1409659813", "1372623149", "msg_encrypt_中文"
    expected = hashlib.sha1("".join(sorted([token, ts, nonce, encrypt])).encode("utf-8")).hexdigest()
    assert wecom.sign(token, ts, nonce, encrypt) == expected
    assert wecom.sign(token, int(ts), nonce, encrypt) == expected  # 时间为 int 也等价
    assert wecom.verify(token, ts, nonce, encrypt, expected) is True
    assert wecom.verify_signature(token, ts, nonce, encrypt, expected) is True
    assert wecom.verify(token, ts, nonce, encrypt, "0" * 40) is False
    assert wecom.verify(token, ts, nonce, encrypt, "not-a-signature") is False
    # 任何字段变化都应改变签名
    assert wecom.sign(token, ts, nonce, encrypt + "x") != expected


def test_encrypt_decrypt_protocol_layout_roundtrip_and_errors():
    key = _new_aes_key()
    assert len(key) == 43
    message = '<xml><Content><![CDATA[荣誉证书 & 张三 <测试>]]></Content></xml>'
    prefix = bytes(range(16))
    encrypted = wecom.encrypt(key, message, corp_id="wwcorp123", random_prefix=prefix)
    assert wecom.decrypt(key, encrypted, corp_id="wwcorp123") == message
    assert wecom.decrypt_packet(key, encrypted, corp_id="wwcorp123") == (message, "wwcorp123")

    # 用 cryptography 独立拆包，核对协议布局：16 随机 + 4 字节网络序长度 + msg + receive_id + PKCS#7(32)
    aes_key = base64.b64decode(key + "=")
    assert len(aes_key) == 32
    ciphertext = base64.b64decode(encrypted)
    decryptor = Cipher(algorithms.AES(aes_key), modes.CBC(aes_key[:16])).decryptor()
    plain = decryptor.update(ciphertext) + decryptor.finalize()
    pad = plain[-1]
    assert 1 <= pad <= 32 and plain[-pad:] == bytes([pad]) * pad
    body = plain[:-pad]
    assert body[:16] == prefix
    (msg_len,) = struct.unpack(">I", body[16:20])
    assert msg_len == len(message.encode("utf-8"))
    assert body[20 : 20 + msg_len].decode("utf-8") == message
    assert body[20 + msg_len :].decode("utf-8") == "wwcorp123"

    # CorpID 不一致 → 拒绝
    with pytest.raises(wecom.WeComCryptoError):
        wecom.decrypt(key, encrypted, corp_id="wwother")
    # 篡改密文 → PKCS#7/解析失败
    tampered = bytearray(ciphertext)
    tampered[0] ^= 0xFF
    with pytest.raises(wecom.WeComCryptoError):
        wecom.decrypt(key, base64.b64encode(bytes(tampered)).decode("ascii"), corp_id="wwcorp123")
    with pytest.raises(wecom.WeComCryptoError):
        wecom.decrypt(key, "!!!not-base64!!!", corp_id="wwcorp123")
    # 非法 EncodingAESKey / 随机前缀
    for bad_key in ("", "x" * 42, "!" * 43, base64.b64encode(b"short").decode("ascii")):
        with pytest.raises(wecom.WeComCryptoError):
            wecom.encrypt(bad_key, message, corp_id="x")
        with pytest.raises(wecom.WeComCryptoError):
            wecom.decrypt(bad_key, encrypted, corp_id="wwcorp123")
    with pytest.raises(wecom.WeComCryptoError):
        wecom.encrypt(key, message, corp_id="x", random_prefix=b"short")


def test_parse_xml_fields_and_dtd_rejection():
    fields = wecom.parse_xml_fields(
        "<xml><ToUserName><![CDATA[wwtest]]></ToUserName><MsgType><![CDATA[file]]></MsgType>"
        "<FileName><![CDATA[张三_证书.txt]]></FileName><MsgId>1234567890</MsgId></xml>"
    )
    assert fields["ToUserName"] == "wwtest"
    assert fields["MsgType"] == "file"
    assert fields["FileName"] == "张三_证书.txt"
    assert fields["MsgId"] == "1234567890"

    with pytest.raises(wecom.WeComCryptoError):
        wecom.parse_xml_fields('<!DOCTYPE x [<!ENTITY a "b">]><xml><A>&a;</A></xml>')
    with pytest.raises(wecom.WeComCryptoError):
        wecom.parse_xml_fields("<notxml><A>1</A></notxml>")
    with pytest.raises(wecom.WeComCryptoError):
        wecom.parse_xml_fields("")
    with pytest.raises(wecom.WeComCryptoError):
        wecom.parse_xml_fields(b"\xff\xfe\x00")


def test_validate_wecom_config_reports_missing_and_bad_fields():
    errors = wecom.validate_wecom_config({})
    joined = "；".join(errors)
    assert "corp_id" in joined and "Token" in joined and "EncodingAESKey" in joined
    assert not wecom.is_wecom_configured({})

    key = _new_aes_key()
    base = {"corp_id": "wwtest", "token": "tok", "encoding_aes_key": key}
    assert wecom.validate_wecom_config(base, require_notify=False) == []
    assert wecom.is_wecom_configured(base) is True
    notify_errors = "；".join(wecom.validate_wecom_config(base, require_notify=True))
    assert "corp_secret" in notify_errors and "agent_id" in notify_errors
    full = {**base, "corp_secret": "sec", "agent_id": "1000002"}
    assert wecom.validate_wecom_config(full, require_notify=True) == []
    assert any("43" in e for e in wecom.validate_wecom_config({**base, "encoding_aes_key": "short"}))


# --------------------------------------------------------------------------- #
# 6) 企业微信消息处理（httpx.MockTransport 拦截全部 HTTP，不触网）
# --------------------------------------------------------------------------- #
def _mock_wecom_transport(
    *,
    token: str = "ACCESS_TOKEN",
    file_bytes: bytes = b"",
    content_type: str = "text/plain; charset=utf-8",
    disposition: str = 'attachment; filename="file.txt"',
    token_response: dict | None = None,
    media_response: dict | None = None,
):
    """返回 (transport, requests)。requests 记录每次调用的 path/params/json。"""
    requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = request.content
        json_body = None
        if body and "json" in str(request.headers.get("content-type", "")).lower():
            try:
                json_body = json.loads(body.decode("utf-8"))
            except Exception:  # noqa: BLE001
                json_body = None
        requests.append({"method": request.method, "path": path, "params": dict(request.url.params), "json": json_body})
        if path.endswith("/cgi-bin/gettoken"):
            if token_response is not None:
                return httpx.Response(200, json=token_response)
            return httpx.Response(200, json={"errcode": 0, "errmsg": "ok", "access_token": token, "expires_in": 7200})
        if path.endswith("/cgi-bin/media/get"):
            if media_response is not None:
                return httpx.Response(200, json=media_response)
            return httpx.Response(
                200, content=file_bytes, headers={"Content-Type": content_type, "Content-Disposition": disposition}
            )
        if path.endswith("/cgi-bin/message/send"):
            return httpx.Response(200, json={"errcode": 0, "errmsg": "ok"})
        return httpx.Response(404, json={"errcode": 404, "errmsg": "not found"})

    return httpx.MockTransport(handler), requests


def test_process_wecom_file_message_lands_inbox_creates_review_and_notifies(lib):
    _use_profile(lib)
    _save_wecom(lib)
    content = "张三 2024年度考核登记表 2024年12月31日 优秀".encode("utf-8")
    transport, requests = _mock_wecom_transport(file_bytes=content)
    message = {
        "MsgType": "file",
        "FromUserName": "zhangsan",
        "ToUserName": "wwtest",
        "CreateTime": "1700000000",
        "MsgId": "777001",
        "MediaId": "MEDIA1",
        "FileName": "张三_年度考核登记表.txt",
        "AgentID": "1000002",
    }
    with httpx.Client(transport=transport) as client:
        out = wecom.process_wecom_message(lib, message, client=client)

        assert out["status"] == "created", out
        assert out["notified"] is True
        assert out["review_id"] is not None
        saved = Path(out["path"])
        assert saved.parent == lib.inbox_dir and saved.exists()
        assert saved.name.startswith("wecom_777001_") and saved.name.endswith(".txt")
        assert saved.read_bytes() == content

        reviews = _reviews(lib)
        assert len(reviews) == 1
        r = reviews[0]
        assert r.source_type == "wecom" and r.source_ref == "777001"
        assert r.original_name == saved.name
        assert r.status == "pending" and r.ownership == "own" and r.subject_name == "张三"
        assert _seen(lib, saved)["status"] == "created"
        assert _seen(lib, saved)["review_id"] == r.id

        # 三次 API 调用：gettoken → media/get → message/send
        paths = [x["path"] for x in requests]
        assert paths == ["/cgi-bin/gettoken", "/cgi-bin/media/get", "/cgi-bin/message/send"]
        token_req, media_req, send_req = requests
        assert token_req["params"]["corpid"] == "wwtest" and token_req["params"]["corpsecret"] == "sec"
        assert media_req["params"]["access_token"] == "ACCESS_TOKEN" and media_req["params"]["media_id"] == "MEDIA1"
        assert send_req["params"]["access_token"] == "ACCESS_TOKEN"
        payload = send_req["json"]
        assert payload["touser"] == "zhangsan" and payload["msgtype"] == "text"
        assert payload["agentid"] == 1000002
        assert "人工复核台" in payload["text"]["content"] and "年度考核登记表" in payload["text"]["content"]

        # ---- 同一回调重试（同 MsgId）幂等：不新建复核、不再发通知 ----
        requests.clear()
        out2 = wecom.process_wecom_message(lib, message, client=client)
        assert out2["status"] == "skipped_unchanged"
        assert out2["notified"] is False
        assert len(_reviews(lib)) == 1
        assert [x["path"] for x in requests] == ["/cgi-bin/media/get"], "token 缓存应生效；重试只重新下载一次素材"
        assert all(x["path"] != "/cgi-bin/message/send" for x in requests)
        assert _all_inbox_files(lib) == [saved]

    evs = events.list_events(lib, limit=50)
    assert any(e["kind"] == "wecom" and saved.name in e["title"] for e in evs)
    assert any(e["kind"] == "wecom" and "收到新文件" in e["title"] for e in evs)


def test_process_wecom_image_message_downloads_png_and_notifies(lib):
    from PIL import Image

    _use_profile(lib)
    _save_wecom(lib)
    buf = io.BytesIO()
    Image.new("RGB", (120, 60), "white").save(buf, format="PNG")
    png_bytes = buf.getvalue()
    transport, requests = _mock_wecom_transport(
        file_bytes=png_bytes,
        content_type="image/png",
        disposition='attachment; filename="pic.png"',
    )
    message = {
        "MsgType": "image",
        "FromUserName": "lisi",
        "ToUserName": "wwtest",
        "CreateTime": "1700000000",
        "MsgId": "888002",
        "MediaId": "IMG_MEDIA",
        "PicUrl": "https://example.invalid/pic.png",
        "AgentID": "1000002",
    }
    with httpx.Client(transport=transport) as client:
        out = wecom.process_wecom_message(lib, message, client=client)

    assert out["status"] == "created", out
    assert out["notified"] is True
    saved = Path(out["path"])
    assert saved.parent == lib.inbox_dir
    assert saved.name == "wecom_888002.png"
    assert saved.read_bytes() == png_bytes
    reviews = _reviews(lib)
    assert len(reviews) == 1
    r = reviews[0]
    assert r.source_type == "wecom" and r.source_ref == "888002"
    assert r.original_name == "wecom_888002.png"
    assert r.status == "pending" and r.ownership == "uncertain"  # 空白图无姓名 → 待人工确认
    assert _seen(lib, saved)["status"] == "created"
    send = next(x for x in requests if x["path"].endswith("/message/send"))
    assert send["json"]["touser"] == "lisi"
    assert "人工复核台" in send["json"]["text"]["content"]
    # 只下载 MediaId 对应素材，未访问 PicUrl
    assert [x["path"] for x in requests if x["path"].endswith("/media/get")] == ["/cgi-bin/media/get"]
    assert all(x["params"].get("media_id") == "IMG_MEDIA" for x in requests if x["path"].endswith("/media/get"))


def test_process_wecom_message_api_error_is_graceful(lib):
    _use_profile(lib)
    _save_wecom(lib)
    transport, requests = _mock_wecom_transport(
        token_response={"errcode": 40013, "errmsg": "invalid corpid"}
    )
    message = {
        "MsgType": "file",
        "FromUserName": "zhangsan",
        "ToUserName": "wwtest",
        "CreateTime": "1700000000",
        "MsgId": "999003",
        "MediaId": "MEDIA_ERR",
        "FileName": "张三_证书.txt",
    }
    with httpx.Client(transport=transport) as client:
        out = wecom.process_wecom_message(lib, message, client=client)

    assert out["status"] == "error"
    assert "40013" in out["message"]
    assert out["notified"] is False
    # 取 token 失败：不会请求素材，也不会成功发出通知（错误兜底通知 best effort 可能再次尝试取 token）
    paths = [x["path"] for x in requests]
    assert paths and paths[0] == "/cgi-bin/gettoken"
    assert "/cgi-bin/media/get" not in paths and "/cgi-bin/message/send" not in paths
    assert _all_inbox_files(lib) == []
    assert _reviews(lib) == []
    assert any(
        e["kind"] == "warning" and "企业微信消息处理失败" in e["title"]
        for e in events.list_events(lib, limit=20)
    )


# --------------------------------------------------------------------------- #
# 7) wecom_server：/healthz、GET URL 验证、POST 加密回调、异常分支、心跳
# --------------------------------------------------------------------------- #
def _inner_file_xml(
    *,
    msg_type: str = "file",
    msg_id: str = "1234567890123456",
    from_user: str = "zhangsan",
    filename: str = "张三_证书.txt",
    media_id: str = "MEDIA-CB-1",
) -> str:
    if msg_type == "image":
        body = (
            f"<ToUserName><![CDATA[wwtest]]></ToUserName><FromUserName><![CDATA[{from_user}]]></FromUserName>"
            f"<CreateTime>1700000000</CreateTime><MsgType><![CDATA[image]]></MsgType>"
            f"<PicUrl><![CDATA[https://example.invalid/pic.png]]></PicUrl>"
            f"<MediaId><![CDATA[{media_id}]]></MediaId><MsgId>{msg_id}</MsgId><AgentID>1000002</AgentID>"
        )
    else:
        body = (
            f"<ToUserName><![CDATA[wwtest]]></ToUserName><FromUserName><![CDATA[{from_user}]]></FromUserName>"
            f"<CreateTime>1700000000</CreateTime><MsgType><![CDATA[file]]></MsgType>"
            f"<MediaId><![CDATA[{media_id}]]></MediaId><FileName><![CDATA[{filename}]]></FileName>"
            f"<MsgId>{msg_id}</MsgId><AgentID>1000002</AgentID>"
        )
    return f"<xml>{body}</xml>"


def _outer_callback_xml(encrypt_text: str) -> str:
    return (
        "<xml><ToUserName><![CDATA[wwtest]]></ToUserName>"
        f"<Encrypt><![CDATA[{encrypt_text}]]></Encrypt>"
        "<AgentID><![CDATA[1000002]]></AgentID></xml>"
    )


def test_wecom_server_health_verify_and_encrypted_callbacks(lib, monkeypatch):
    _use_profile(lib)
    key = _save_wecom(lib)
    ts, nonce = "1700000000", "nonce-abc"

    calls: list[dict] = []

    def fake_process(lib_arg, message, *args, **kwargs):
        calls.append({"lib": lib_arg, "message": message})
        return {"status": "created"}

    monkeypatch.setattr(wecom, "process_wecom_message", fake_process)

    application = create_app(lib)
    with TestClient(application) as client:
        # ---- /healthz + 启动心跳 ----
        health = client.get("/healthz")
        assert health.status_code == 200
        hj = health.json()
        assert hj["status"] == "ok" and hj["service"] == "wecom_server"
        assert hj["configured"] is True and hj["notify_ready"] is True
        assert hj["library_root"] == str(lib.root)
        assert hj["callback_path"] == "/api/wecom/callback"
        hb = runtime.get_heartbeat(lib, "wecom")
        assert hb is not None and hb["status"] == "running"
        assert hb["detail_data"]["configured"] is True and hb["detail_data"]["port"] == 8787
        st = runtime.get_runtime_status(lib)
        assert st["wecom"]["configured"] is True
        assert st["wecom"]["heartbeat"]["status"] == "running"
        assert st["wecom"]["running"] is True  # 心跳新鲜 → 视为在线
        assert "wecom" in st["heartbeats"]

        # ---- GET 验证 URL：msg_signature 与 signature 别名 ----
        echo_plain = "echo-验证-中文-2024"
        echostr = wecom.encrypt(key, echo_plain, corp_id="wwtest")
        good_sig = wecom.sign("tok", ts, nonce, echostr)
        params = {"msg_signature": good_sig, "timestamp": ts, "nonce": nonce, "echostr": echostr}
        resp = client.get("/api/wecom/callback", params=params)
        assert resp.status_code == 200 and resp.text == echo_plain
        resp = client.get(
            "/api/wecom/callback",
            params={"signature": good_sig, "timestamp": ts, "nonce": nonce, "echostr": echostr},
        )
        assert resp.status_code == 200 and resp.text == echo_plain

        bad = client.get("/api/wecom/callback", params={**params, "msg_signature": "0" * 40})
        assert bad.status_code == 403
        missing = client.get("/api/wecom/callback", params={"msg_signature": good_sig, "timestamp": ts, "nonce": nonce})
        assert missing.status_code == 400

        # ---- POST 加密文件消息 → 200 success，后台任务拿到解密后的消息 ----
        inner = _inner_file_xml()
        enc = wecom.encrypt(key, inner, corp_id="wwtest")
        sig = wecom.sign("tok", ts, nonce, enc)
        post_params = {"msg_signature": sig, "timestamp": ts, "nonce": nonce}
        resp = client.post(
            "/api/wecom/callback", params=post_params, content=_outer_callback_xml(enc).encode("utf-8"),
            headers={"content-type": "text/xml"},
        )
        assert resp.status_code == 200 and resp.text == "success"
        assert len(calls) == 1
        assert calls[0]["lib"] is lib
        msg = calls[0]["message"]
        assert msg["MsgType"] == "file" and msg["FileName"] == "张三_证书.txt"
        assert msg["MediaId"] == "MEDIA-CB-1" and msg["FromUserName"] == "zhangsan"
        assert msg["MsgId"] == "1234567890123456"

        # ---- POST 签名错误 → 403，不进入处理 ----
        resp = client.post(
            "/api/wecom/callback", params={**post_params, "msg_signature": "bad-signature"},
            content=_outer_callback_xml(enc).encode("utf-8"),
        )
        assert resp.status_code == 403
        assert len(calls) == 1

        # ---- 用别的 CorpID 加密但签名合法（token 正确）→ 解密校验 400 ----
        enc_wrong_corp = wecom.encrypt(key, inner, corp_id="ww-other-corp")
        sig_wrong_corp = wecom.sign("tok", ts, nonce, enc_wrong_corp)
        resp = client.post(
            "/api/wecom/callback",
            params={"msg_signature": sig_wrong_corp, "timestamp": ts, "nonce": nonce},
            content=_outer_callback_xml(enc_wrong_corp).encode("utf-8"),
        )
        assert resp.status_code == 400
        assert len(calls) == 1

        # ---- 缺 Encrypt / XML 损坏 → 400 ----
        resp = client.post(
            "/api/wecom/callback", params=post_params,
            content=b"<xml><ToUserName><![CDATA[wwtest]]></ToUserName></xml>",
        )
        assert resp.status_code == 400
        resp = client.post("/api/wecom/callback", params=post_params, content=b"<xml><broken")
        assert resp.status_code == 400
        assert len(calls) == 1

        # ---- POST 图片消息也能解析 ----
        inner_img = _inner_file_xml(msg_type="image", msg_id="222333", from_user="lisi", media_id="IMG-CB-2")
        enc_img = wecom.encrypt(key, inner_img, corp_id="wwtest")
        sig_img = wecom.sign("tok", ts, nonce, enc_img)
        resp = client.post(
            "/api/wecom/callback",
            params={"msg_signature": sig_img, "timestamp": ts, "nonce": nonce},
            content=_outer_callback_xml(enc_img).encode("utf-8"),
        )
        assert resp.status_code == 200 and resp.text == "success"
        assert len(calls) == 2
        img_msg = calls[1]["message"]
        assert img_msg["MsgType"] == "image" and img_msg["MediaId"] == "IMG-CB-2" and img_msg["FromUserName"] == "lisi"

    # TestClient 上下文退出 → 写 stopped 心跳
    hb = runtime.get_heartbeat(lib, "wecom")
    assert hb is not None and hb["status"] == "stopped"
    st = runtime.get_runtime_status(lib)
    assert st["wecom"]["running"] is False
    assert st["wecom"]["heartbeat"]["status"] == "stopped"


def test_wecom_server_unconfigured_returns_503_but_health_ok(lib):
    _use_profile(lib)
    # 未配置任何 WeCom 凭据（默认 settings 无 token / aes key）
    cfg = settings.get_wecom_config(lib)
    assert not cfg.get("token") and not cfg.get("encoding_aes_key") and not cfg.get("corp_id")

    application = create_app(lib)
    with TestClient(application) as client:
        health = client.get("/healthz")
        assert health.status_code == 200
        hj = health.json()
        assert hj["status"] == "ok" and hj["service"] == "wecom_server"
        assert hj["configured"] is False and hj["notify_ready"] is False

        get_resp = client.get("/api/wecom/callback", params={"msg_signature": "x", "timestamp": "1", "nonce": "n", "echostr": "e"})
        assert get_resp.status_code == 503
        post_resp = client.post("/api/wecom/callback", params={"msg_signature": "x", "timestamp": "1", "nonce": "n"}, content=b"<xml><Encrypt>x</Encrypt></xml>")
        assert post_resp.status_code == 503
        # 健康检查仍 200，且启动心跳存在（未配置也不影响服务存活）
        hb = runtime.get_heartbeat(lib, "wecom")
        assert hb is not None and hb["status"] == "running"
        assert hb["detail_data"]["configured"] is False
    assert runtime.get_heartbeat(lib, "wecom")["status"] == "stopped"
