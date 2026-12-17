"""Local patch: /d, /w, /mute <id>, /ban <id> admin commands."""

from __future__ import annotations

import json
import pathlib
import time

from aiogram import F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.types import ChatPermissions

router = Router(name="admin_extras")

_WARN_FILE = pathlib.Path("data/warnings.json")
_MUTE = ChatPermissions(
    can_send_messages=False, can_send_audios=False, can_send_documents=False,
    can_send_photos=False, can_send_videos=False, can_send_video_notes=False,
    can_send_voice_notes=False, can_send_polls=False,
    can_send_other_messages=False, can_add_web_page_previews=False,
    can_react_to_messages=False, can_change_info=False,
    can_invite_users=False, can_pin_messages=False, can_manage_topics=False,
)


async def _is_admin(message) -> bool:
    if message.chat.type not in ("group", "supergroup"):
        return False
    try:
        member = await message.bot.get_chat_member(
            message.chat.id, message.from_user.id
        )
        return getattr(member, "status", "") in ("administrator", "creator")
    except Exception:
        return False


async def _delete(bot, chat_id: int, message_id: int) -> None:
    try:
        await bot.delete_message(chat_id, message_id)
    except Exception:
        pass


@router.message(F.text.regexp(r"^/d(@\w+)?(\s|$)"))
async def cmd_delete_reply(message) -> None:
    if not await _is_admin(message):
        return
    if message.reply_to_message is not None:
        await _delete(message.bot, message.chat.id, message.reply_to_message.message_id)
    await _delete(message.bot, message.chat.id, message.message_id)


@router.message(F.text.regexp(r"^/w(@\w+)?(\s|$)"))
async def cmd_delete_warn(message) -> None:
    if not await _is_admin(message):
        return
    target = message.reply_to_message
    if target is None or target.from_user is None:
        return
    reason = (message.text or "").partition(" ")[2].strip()
    try:
        warns = json.loads(_WARN_FILE.read_text())
    except Exception:
        warns = {}
    uid = str(target.from_user.id)
    warns[uid] = int(warns.get(uid, 0)) + 1
    count = warns[uid]
    try:
        _WARN_FILE.parent.mkdir(parents=True, exist_ok=True)
        _WARN_FILE.write_text(json.dumps(warns))
    except Exception:
        pass
    await _delete(message.bot, message.chat.id, target.message_id)
    await _delete(message.bot, message.chat.id, message.message_id)
    mention = f'<a href="tg://user?id={target.from_user.id}">{target.from_user.full_name}</a>'
    if count >= 3:
        try:
            await message.bot.restrict_chat_member(
                message.chat.id, target.from_user.id, permissions=_MUTE,
                until_date=int(time.time()) + 10 * 365 * 86400,
            )
        except Exception:
            pass
        text = f"{mention} ⚠️ 警告第 {count} 次，已永久禁言"
    else:
        text = f"{mention} ⚠️ 警告第 {count} 次" + (f"：{reason}" if reason else "，请注意群规")
    try:
        await message.bot.send_message(message.chat.id, text, parse_mode="HTML")
    except Exception:
        pass


@router.message(F.text.regexp(r"^/mute(@\w+)?\s+\d+"))
async def cmd_mute_by_id(message) -> None:
    if not await _is_admin(message):
        return
    target_id = int((message.text or "").split()[1])
    try:
        await message.bot.restrict_chat_member(
            message.chat.id, target_id, permissions=_MUTE,
            until_date=int(time.time()) + 10 * 365 * 86400,
        )
        await message.answer(f"已永久禁言 <code>{target_id}</code>", parse_mode="HTML")
    except Exception:
        await message.answer("禁言失败（对方不在群里或权限不足）")


@router.message(F.text.regexp(r"^/ban(@\w+)?\s+\d+"))
async def cmd_ban_by_id(message) -> None:
    if not await _is_admin(message):
        raise SkipHandler
    target_id = int((message.text or "").split()[1])
    try:
        await message.bot.ban_chat_member(
            message.chat.id, target_id, revoke_messages=True
        )
        await message.answer(f"已封禁 <code>{target_id}</code>", parse_mode="HTML")
    except Exception:
        await message.answer("封禁失败（权限不足？）")


@router.message(F.text.regexp(r"^/clearwarn(@\w+)?(\s|$)"))
async def cmd_clear_warn(message) -> None:
    """Admin: reply to user or /clearwarn <id> to reset warning count."""
    if not await _is_admin(message):
        return
    parts = (message.text or "").split()
    target_id = None
    if len(parts) > 1 and parts[1].isdigit():
        target_id = int(parts[1])
    elif message.reply_to_message is not None and message.reply_to_message.from_user:
        target_id = message.reply_to_message.from_user.id
    if target_id is None:
        await message.answer("用法：回复某人发 /clearwarn，或 /clearwarn 用户ID")
        return
    try:
        warns = json.loads(_WARN_FILE.read_text())
    except Exception:
        warns = {}
    old = int(warns.pop(str(target_id), 0))
    try:
        _WARN_FILE.parent.mkdir(parents=True, exist_ok=True)
        _WARN_FILE.write_text(json.dumps(warns))
    except Exception:
        pass
    await message.answer(
        f"已清空 <code>{target_id}</code> 的警告次数（原 {old} 次）",
        parse_mode="HTML",
    )
