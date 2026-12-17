"""Local patch: force-follow channel gate for Ferrari 交流群 newcomers.

- Newcomer muted, prompt with follow/check/admin-pass buttons.
- 3 minutes to verify; timeout = kick only (can rejoin).
- Same TG ID failing 3 times -> global blacklist (groups + channel).
- Passing clears the fail count.
Bot must be admin in the channel to check follow status.
"""

from __future__ import annotations

import asyncio
import json
import pathlib
import time

from aiogram import F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.filters import ChatMemberUpdatedFilter, IS_MEMBER, IS_NOT_MEMBER
from aiogram.types import (
    CallbackQuery,
    ChatMemberUpdated,
    ChatPermissions,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

router = Router(name="follow_gate")

CHANNEL = "@FLLJCcom"
CHANNEL_URL = "https://t.me/FLLJCcom"
GATED_GROUPS = {-1004364443018}  # Ferrari 交流群
TIMEOUT_SECONDS = 180
EPHEMERAL_SECONDS = 90
MAX_FAILS = 3
_FAIL_FILE = pathlib.Path("data/follow_fails.json")

_MUTE = ChatPermissions(
    can_send_messages=False, can_send_audios=False, can_send_documents=False,
    can_send_photos=False, can_send_videos=False, can_send_video_notes=False,
    can_send_voice_notes=False, can_send_polls=False,
    can_send_other_messages=False, can_add_web_page_previews=False,
    can_react_to_messages=False, can_change_info=False,
    can_invite_users=False, can_pin_messages=False, can_manage_topics=False,
)
_UNMUTE = ChatPermissions(
    can_send_messages=True, can_send_audios=True, can_send_documents=True,
    can_send_photos=True, can_send_videos=True, can_send_video_notes=True,
    can_send_voice_notes=True, can_send_polls=True,
    can_send_other_messages=True, can_add_web_page_previews=True,
    can_react_to_messages=True, can_change_info=True,
    can_invite_users=True, can_pin_messages=True, can_manage_topics=True,
)

# (group_id, user_id) -> public prompt message id (0 = ephemeral only so far)
_PENDING: dict[tuple[int, int], int] = {}
_DEADLINE: dict[tuple[int, int], float] = {}


def _load_fails() -> dict[str, int]:
    try:
        return {str(k): int(v) for k, v in json.loads(_FAIL_FILE.read_text()).items()}
    except Exception:
        return {}


def _save_fails(fails: dict[str, int]) -> None:
    try:
        _FAIL_FILE.parent.mkdir(parents=True, exist_ok=True)
        _FAIL_FILE.write_text(json.dumps(fails))
    except Exception:
        pass


async def _is_following(bot, user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(CHANNEL, user_id)
    except Exception:
        return False
    status = getattr(member, "status", "")
    if status in ("member", "administrator", "creator"):
        return True
    if status == "restricted":
        return bool(getattr(member, "is_member", False))
    return False


async def _global_blacklist(bot, session_factory, user_id: int) -> None:
    """Add to global_bans registry and ban from gated groups + channel."""
    if session_factory is not None:
        try:
            from bot.services.join_screening import add_global_ban

            async with session_factory() as session:
                await add_global_ban(
                    session,
                    user_id,
                    reason="进群验证失败3次",
                    source="follow_gate",
                    created_by=0,
                )
                await session.commit()
        except Exception:
            pass
    for chat in (*GATED_GROUPS, CHANNEL):
        try:
            await bot.ban_chat_member(chat, user_id, revoke_messages=True)
        except Exception:
            pass


async def _timeout(bot, session_factory, group_id: int, user_id: int) -> None:
    await asyncio.sleep(TIMEOUT_SECONDS)
    prompt_id = _PENDING.pop((group_id, user_id), None)
    _DEADLINE.pop((group_id, user_id), None)
    if prompt_id is None:
        return  # already passed
    if await _is_following(bot, user_id):
        fails = _load_fails(); fails.pop(str(user_id), None); _save_fails(fails)
        try:
            await bot.restrict_chat_member(group_id, user_id, permissions=_UNMUTE)
        except Exception:
            pass
    else:
        fails = _load_fails()
        count = fails.get(str(user_id), 0) + 1
        if count >= MAX_FAILS:
            fails.pop(str(user_id), None); _save_fails(fails)
            await _global_blacklist(bot, session_factory, user_id)
        else:
            fails[str(user_id)] = count; _save_fails(fails)
            # Kick only: ban + unban, can rejoin and verify again.
            try:
                await bot.ban_chat_member(group_id, user_id, revoke_messages=True)
                await bot.unban_chat_member(group_id, user_id, only_if_banned=True)
            except Exception:
                pass
    if prompt_id:
        try:
            await bot.delete_message(group_id, prompt_id)
        except Exception:
            pass



def _deadline_text(group_id: int, user_id: int) -> str:
    import datetime
    ts = _DEADLINE.get((group_id, user_id), time.time() + TIMEOUT_SECONDS)
    clock = datetime.datetime.fromtimestamp(ts).strftime("%H:%M:%S")
    return f"请在 {clock} 前完成验证，未验证将移出群聊，可重新进群再次验证"


async def _send_ephemeral(bot, group_id: int, user_id: int, text: str, keyboard) -> bool:
    """Send a message only the newcomer can see (Bot API ephemeral messages)."""
    import os
    import aiohttp
    payload = {
        "chat_id": group_id,
        "text": text,
        "parse_mode": "HTML",
        "reply_markup": keyboard.model_dump(exclude_none=True),
        "ephemeral_message_parameters": {"receiver_user_id": user_id},
    }
    proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    try:
        async with aiohttp.ClientSession() as http:
            async with http.post(
                f"https://api.telegram.org/bot{bot.token}/sendMessage",
                json=payload, proxy=proxy,
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                data = await resp.json()
                return bool(data.get("ok"))
    except Exception:
        return False


async def _fallback_now(bot, group_id: int, user) -> None:
    global EPHEMERAL_SECONDS
    saved = EPHEMERAL_SECONDS
    try:
        # reuse public prompt logic without the wait
        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="📢 关注频道", url=CHANNEL_URL)],
            [InlineKeyboardButton(text="✅ 我已关注", callback_data=f"followcheck:{user.id}")],
            [InlineKeyboardButton(text="🛡️ 管理员通过", callback_data=f"followpass:{user.id}")],
        ])
        sent = await bot.send_message(
            group_id,
            f'<a href="tg://user?id={user.id}">{user.full_name}</a> '
            "欢迎加入！请先关注我们的频道，关注后点「我已关注」即可发言"
            f"（{_deadline_text(group_id, user.id)}）。",
            parse_mode="HTML", reply_markup=keyboard,
        )
        if (group_id, user.id) in _PENDING:
            _PENDING[(group_id, user.id)] = sent.message_id
            asyncio.create_task(_countdown(bot, group_id, user))
    except Exception:
        pass


async def _countdown(bot, group_id: int, user) -> None:
    """Edit public prompt every 5s so remaining time stays correct."""
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📢 关注频道", url=CHANNEL_URL)],
        [InlineKeyboardButton(text="✅ 我已关注", callback_data=f"followcheck:{user.id}")],
        [InlineKeyboardButton(text="🛡️ 管理员通过", callback_data=f"followpass:{user.id}")],
    ])
    while True:
        await asyncio.sleep(5)
        msg_id = _PENDING.get((group_id, user.id))
        deadline = _DEADLINE.get((group_id, user.id))
        if not msg_id or deadline is None:
            return
        remain = int(deadline - time.time())
        if remain <= 0:
            return
        try:
            await bot.edit_message_text(
                f'<a href="tg://user?id={user.id}">{user.full_name}</a> '
                "欢迎加入！请先关注我们的频道，关注后点「我已关注」即可发言"
                f"（{_deadline_text(group_id, user.id)}）。",
                chat_id=group_id, message_id=msg_id,
                parse_mode="HTML", reply_markup=keyboard,
            )
        except Exception:
            return


async def _fallback_public(bot, group_id: int, user) -> None:
    """After 90s without passing, post the public prompt with admin-pass."""
    await asyncio.sleep(EPHEMERAL_SECONDS)
    if _PENDING.get((group_id, user.id), None) is None:
        return  # already passed
    if await _is_following(bot, user.id):
        return  # timeout handler will unmute
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📢 关注频道", url=CHANNEL_URL)],
        [InlineKeyboardButton(text="✅ 我已关注", callback_data=f"followcheck:{user.id}")],
        [InlineKeyboardButton(text="🛡️ 管理员通过", callback_data=f"followpass:{user.id}")],
    ])
    try:
        sent = await bot.send_message(
            group_id,
            f'<a href="tg://user?id={user.id}">{user.full_name}</a> '
            "欢迎加入！请先关注我们的频道，关注后点「我已关注」即可发言"
            f"（{_deadline_text(group_id, user.id)}）。",
            parse_mode="HTML",
            reply_markup=keyboard,
        )
        if (group_id, user.id) in _PENDING:
            _PENDING[(group_id, user.id)] = sent.message_id
    except Exception:
        pass

@router.chat_member(
    ChatMemberUpdatedFilter(member_status_changed=IS_NOT_MEMBER >> IS_MEMBER)
)
async def on_member_join(
    event: ChatMemberUpdated,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> None:
    user = event.new_chat_member.user
    if user.is_bot or event.chat.id not in GATED_GROUPS:
        raise SkipHandler
    if await _is_following(event.bot, user.id):
        fails = _load_fails(); fails.pop(str(user.id), None); _save_fails(fails)
        raise SkipHandler
    try:
        await event.bot.restrict_chat_member(
            event.chat.id, user.id, permissions=_MUTE,
            until_date=int(time.time()) + 10 * 365 * 86400,
        )
    except Exception:
        raise SkipHandler
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📢 关注频道", url=CHANNEL_URL)],
        [InlineKeyboardButton(text="✅ 我已关注", callback_data=f"followcheck:{user.id}")],
    ])
    _PENDING[(event.chat.id, user.id)] = 0
    _DEADLINE[(event.chat.id, user.id)] = time.time() + TIMEOUT_SECONDS
    sent_ok = await _send_ephemeral(
        event.bot, event.chat.id, user.id,
        f'<a href="tg://user?id={user.id}">{user.full_name}</a> '
        "欢迎加入！请先关注我们的频道，关注后点「我已关注」即可发言"
        f"（{_deadline_text(event.chat.id, user.id)}）。这条只有你能看到。",
        keyboard,
    )
    asyncio.create_task(_timeout(event.bot, session_factory, event.chat.id, user.id))
    if sent_ok:
        asyncio.create_task(_fallback_public(event.bot, event.chat.id, user))
    else:
        # Ephemeral failed: public prompt right away.
        asyncio.create_task(_fallback_now(event.bot, event.chat.id, user))
    raise SkipHandler


async def _pass(callback: CallbackQuery, target_id: int) -> None:
    chat_id = callback.message.chat.id if callback.message else next(iter(GATED_GROUPS))
    public_id = _PENDING.pop((chat_id, target_id), None)
    _DEADLINE.pop((chat_id, target_id), None)
    fails = _load_fails(); fails.pop(str(target_id), None); _save_fails(fails)
    try:
        await callback.bot.restrict_chat_member(
            chat_id, target_id, permissions=_UNMUTE
        )
    except Exception:
        await callback.answer("解除禁言失败，请联系管理员", show_alert=True)
        return
    await callback.answer("验证通过，可以发言啦 🎉")
    if public_id:
        try:
            await callback.bot.delete_message(chat_id, public_id)
        except Exception:
            pass
    try:
        if callback.message:
            await callback.message.delete()
    except Exception:
        pass


@router.callback_query(F.data.startswith("followcheck:"))
async def on_follow_check(callback: CallbackQuery) -> None:
    try:
        target_id = int((callback.data or "").split(":", 1)[1])
    except (IndexError, ValueError):
        await callback.answer("无效按钮", show_alert=True)
        return
    if callback.from_user.id != target_id:
        await callback.answer("这不是你的验证按钮哦", show_alert=True)
        return
    if not await _is_following(callback.bot, target_id):
        await callback.answer("还没检测到关注，请先关注频道再点", show_alert=True)
        return
    await _pass(callback, target_id)


@router.callback_query(F.data.startswith("followpass:"))
async def on_admin_pass(callback: CallbackQuery) -> None:
    try:
        target_id = int((callback.data or "").split(":", 1)[1])
    except (IndexError, ValueError):
        await callback.answer("无效按钮", show_alert=True)
        return
    try:
        member = await callback.bot.get_chat_member(
            callback.message.chat.id, callback.from_user.id
        )
        if getattr(member, "status", "") not in ("administrator", "creator"):
            await callback.answer("仅群管理员可操作", show_alert=True)
            return
    except Exception:
        await callback.answer("仅群管理员可操作", show_alert=True)
        return
    await _pass(callback, target_id)
