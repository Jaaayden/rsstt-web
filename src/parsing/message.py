#  RSS to Telegram Bot
#  Copyright (C) 2021-2024  Rongrong <i@rong.moe>
#
#  This program is free software: you can redistribute it and/or modify
#  it under the terms of the GNU Affero General Public License as
#  published by the Free Software Foundation, either version 3 of the
#  License, or (at your option) any later version.
#
#  This program is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU Affero General Public License for more details.
#
#  You should have received a copy of the GNU Affero General Public License
#  along with this program.  If not, see <https://www.gnu.org/licenses/>.

from __future__ import annotations
from typing import Union, Optional
from collections.abc import Sequence

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import random
from datetime import datetime, timedelta, timezone
from telethon.tl import types, functions
from telethon.errors.rpcbaseerrors import TimedOutError
from telethon.errors.rpcerrorlist import SlowModeWaitError, FloodWaitError, ServerError
from telethon.utils import get_message_id
from collections import defaultdict

from .. import log, env, locks
from ..errors_collection import MediaSendFailErrors
from ..management import diagnostics
from ..management import send_guard
from .medium import Media, TypeMessage, TypeMessageMedia, VIDEO, ANIMATION, MEDIA_GROUP
from .splitter import html_to_telegram_split

logger = log.getLogger('RSStT.message')


@dataclass
class PartialDelivery:
    user_id: int
    remaining: list[Message]
    reply_to: types.Message


_server_error_policy: ContextVar[Optional[dict]] = ContextVar('rsstt_server_error_policy', default=None)


@contextmanager
def server_error_retry_policy(*,
                              backoff: Optional[tuple[float, ...]] = None,
                              report_exhausted: bool = True,
                              capture_partial: Optional[dict] = None):
    token = _server_error_policy.set({
        'backoff': backoff,
        'report_exhausted': report_exhausted,
        'capture_partial': capture_partial,
    })
    try:
        yield
    finally:
        _server_error_policy.reset(token)


async def _dispatch_messages(user_id: int,
                             messages: Sequence[Message],
                             reply_to: Optional[types.Message] = None,
                             sending_lock: Optional[asyncio.Lock] = None) -> bool:
    sent_msgs: list[types.Message] = []
    all_sent = True
    last_reply = reply_to
    lock = sending_lock if sending_lock is not None else MessageDispatcher.user_sending_lock[user_id]
    try:
        async with lock:
            for index, message in enumerate(messages):
                try:
                    msg = await message.send(reply_to=last_reply)
                except ServerError:
                    policy = _server_error_policy.get()
                    if last_reply is not None and policy is not None and policy.get('capture_partial') is not None:
                        policy['capture_partial']['partial'] = PartialDelivery(
                            user_id=user_id,
                            remaining=list(messages[index:]),
                            reply_to=last_reply,
                        )
                    raise
                if msg:
                    if isinstance(msg, list):
                        sent_msgs.extend(msg)
                        last_reply = msg[-1]
                    else:
                        sent_msgs.append(msg)
                        last_reply = msg
                else:
                    all_sent = False
    except MediaSendFailErrors as e:
        if sent_msgs:
            await asyncio.gather(
                *(env.bot.delete_messages(user_id, msg, revoke=True) for msg in sent_msgs),
                return_exceptions=True
            )
        raise e
    return bool(sent_msgs) and all_sent


async def send_remaining_messages(partial: PartialDelivery) -> bool:
    return await _dispatch_messages(partial.user_id, partial.remaining, reply_to=partial.reply_to)


class MessageDispatcher:
    user_sending_lock = defaultdict(asyncio.Lock)

    def __init__(self,
                 user_id: int,
                 html: Optional[str] = None,
                 media: Optional[Media] = None,
                 link_preview: bool = False,
                 silent: bool = False):
        if not any((html, media)):
            raise ValueError('At least one of html or media must be specified')
        self.user_id = user_id
        self.html = html
        self.original_html = html
        self.media = media
        self.link_preview = link_preview
        self.silent = silent

        self.messages: list[Message] = []

    async def generate_messages(self):
        media_msg_count: int = 0
        invalid_media_html: Optional[str] = None
        media_and_types = None
        if self.media:
            media_and_types, invalid_media_html_node = await self.media.upload_all(self.user_id)
            invalid_media_html = invalid_media_html_node.get_html() if invalid_media_html_node else None
            media_msg_count = len(media_and_types)

        if invalid_media_html:
            invalid_media_html = (' '.join(invalid_media_html.split('\n'))
                                  if len(invalid_media_html.split('\n')) == 2
                                  else invalid_media_html)  # if only one invalid media, trim the newline
            self.html += '\n\n' + invalid_media_html

        if self.html:
            tel = html_to_telegram_split(html=self.html,
                                         length_limit_head=1024 if media_msg_count else 4096,
                                         head_count=media_msg_count or -1,
                                         length_limit_tail=4096)
        else:
            tel = []

        while tel:
            plain_text, format_entities = tel.pop(0)
            if media_and_types:
                media, media_type = media_and_types.pop(0)
            else:
                media = media_type = None
            message = Message(self.user_id, plain_text, format_entities, media, media_type, self.link_preview,
                              self.silent)
            self.messages.append(message)

        while media_and_types:
            media, media_type = media_and_types.pop(0)
            message = Message(self.user_id, None, None, media, media_type, self.link_preview, self.silent)
            self.messages.append(message)

    async def send_messages(self):
        if not self.messages:
            await self.generate_messages()
        return await _dispatch_messages(
            self.user_id,
            self.messages,
            sending_lock=self.user_sending_lock[self.user_id],
        )


class Message:
    no_retry = False
    max_tries = 2 * 2  # telethon internally tries twice
    server_error_backoff: tuple[float, ...] = (5.0, 15.0)
    server_error_jitter: float = 0.15
    __overall_concurrency = 30
    __overall_semaphore = asyncio.BoundedSemaphore(__overall_concurrency)

    def __init__(self,
                 user_id: int,
                 plain_text: Optional[str] = None,
                 format_entities: Optional[list[types.TypeMessageEntity]] = None,
                 media: Optional[Union[Sequence[TypeMessageMedia], TypeMessageMedia]] = None,
                 media_type: Optional[TypeMessage] = None,
                 link_preview: bool = False,
                 silent: bool = False):
        self.user_id = user_id
        self.plain_text = plain_text
        self.format_entities = format_entities
        self.media = media
        self.media_type = media_type
        self.link_preview = link_preview
        self.silent = silent
        self.tries = 0
        self.server_error_tries = 0

        self.attributes = (
            (types.DocumentAttributeVideo(0, 0, 0),)
            if media_type == VIDEO
            else (
                (types.DocumentAttributeAnimated(),)
                if media_type == ANIMATION
                else None
            )
        )

    def _server_error_delay(self, backoff: tuple[float, ...], retry_index: int) -> float:
        base = backoff[retry_index]
        if base <= 0 or self.server_error_jitter <= 0:
            return max(0.0, base)
        return base * random.uniform(max(0.0, 1.0 - self.server_error_jitter), 1.0 + self.server_error_jitter)

    # noinspection PyProtectedMember
    async def send(self, reply_to: Union[int, types.Message, None] = None) \
            -> Optional[Union[types.Message, list[types.Message]]]:
        msg_lock, flood_lock = locks.user_msg_locks(self.user_id)
        album_random_ids: Optional[list[int]] = None
        while True:
            try:
                async with flood_lock:
                    pass  # wait for flood wait

                async with msg_lock:  # acquire a msg lock
                    # only acquire overall semaphore when sending
                    async with self.__overall_semaphore:
                        # The manual task's permissions may have changed while
                        # waiting for flood, destination or concurrency locks.
                        await send_guard.check(self.user_id)
                        if self.media_type == MEDIA_GROUP:
                            # Extracted from telethon.client.uploads.UploadMethods._send_album()
                            media = []
                            for index, medium in enumerate(self.media):
                                _, fm, _ = await env.bot._file_to_media(medium)
                                random_id = album_random_ids[index] if album_random_ids is not None else None
                                media.append(types.InputSingleMedia(fm, message='', random_id=random_id))
                            if album_random_ids is None:
                                album_random_ids = [m.random_id for m in media]
                            media[-1].message = self.plain_text or ''
                            media[-1].entities = self.format_entities or None
                            entity = await env.bot.get_input_entity(self.user_id)
                            reply_to = get_message_id(reply_to)
                            request = functions.messages.SendMultiMediaRequest(
                                entity,
                                reply_to=None if reply_to is None else types.InputReplyToMessage(reply_to),
                                multi_media=media,
                                silent=self.silent
                            )
                            await send_guard.check(self.user_id)
                            send_guard.attempted(self.user_id)
                            result = await env.bot(request)
                            random_ids = [m.random_id for m in media]
                            return env.bot._get_response_message(random_ids, result, entity)
                        # non-album
                        send_guard.attempted(self.user_id)
                        return await env.bot.send_message(entity=self.user_id,
                                                          message=self.plain_text,
                                                          formatting_entities=self.format_entities,
                                                          file=self.media,
                                                          attributes=self.attributes,
                                                          reply_to=reply_to,
                                                          link_preview=self.link_preview,
                                                          silent=self.silent)
            # except locks.ContextTimeoutError:
            #     logger.error(f'Msg dropped due to lock acquisition timeout ({self.user_id})')
            #     return None
            except (FloodWaitError, SlowModeWaitError) as e:
                # telethon internally catches these errors and retries for us
                self.tries += 2
                exhausted = self.tries >= self.max_tries
                diagnostics.emit('delivery', 'error' if exhausted else 'warning',
                                 'delivery.rate_limit_exhausted' if exhausted else 'delivery.rate_limited',
                                 'Telegram 限流重试已达上限，本条消息未完成发送。' if exhausted else 'Telegram 限流，等待后重试。',
                                 target_id=self.user_id,
                                 context={'exception_type': type(e).__name__, 'retry_after_seconds': e.seconds,
                                          'attempt': self.tries, 'stage': 'send',
                                          'status': 'failed' if exhausted else 'pending'})
                if self.tries >= self.max_tries:
                    logger.error(f'Msg dropped due to too many flood control retries ({self.user_id})')
                    return None
                await locks.user_flood_wait_background(self.user_id, seconds=e.seconds)  # acquire a flood wait
            except ServerError as e:
                # telethon internally catches this error and retries for us
                self.tries += 2
                self.server_error_tries += 1
                policy = _server_error_policy.get()
                backoff = (self.server_error_backoff
                           if (policy is None or policy['backoff'] is None)
                           else policy['backoff'])
                report_exhausted = True if policy is None else policy['report_exhausted']
                exhausted = self.server_error_tries > len(backoff)
                delay = 0.0 if exhausted else self._server_error_delay(backoff, self.server_error_tries - 1)
                if not exhausted or report_exhausted:
                    context = {
                        'exception_type': type(e).__name__,
                        'attempt': self.tries,
                        'stage': 'send',
                        'status': 'failed' if exhausted else 'pending',
                    }
                    if not exhausted:
                        context['next_retry_at'] = datetime.now(timezone.utc) + timedelta(seconds=delay)
                    diagnostics.emit('delivery', 'error' if exhausted else 'warning',
                                     'delivery.transport_failed' if exhausted else 'delivery.transport_retry',
                                     'Telegram 发送重试已达上限，本条消息未完成发送。' if exhausted else 'Telegram 服务异常，正在按重试规则处理。',
                                     target_id=self.user_id,
                                     context=context)
                if exhausted:
                    raise e
                logger.warning(
                    f'Telegram server error ({type(e).__name__}) sending to {self.user_id}, '
                    f'retrying in {delay:.1f}s ({self.server_error_tries}/{len(backoff)})'
                )
                await asyncio.sleep(delay)
            except TimedOutError as e:
                # telethon does not catch this error or retry for us, so we do it ourselves
                self.tries += 1
                exhausted = self.tries >= self.max_tries
                diagnostics.emit('delivery', 'error' if exhausted else 'warning',
                                 'delivery.transport_failed' if exhausted else 'delivery.transport_retry',
                                 'Telegram 发送重试已达上限，本条消息未完成发送。' if exhausted else 'Telegram 服务异常，正在按重试规则处理。',
                                 target_id=self.user_id,
                                 context={'exception_type': type(e).__name__, 'attempt': self.tries,
                                          'stage': 'send', 'status': 'failed' if exhausted else 'pending'})
                if self.tries >= self.max_tries:
                    raise e
