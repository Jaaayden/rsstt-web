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
from typing import Sequence, MutableMapping, Union, Final, ClassVar, Optional, Any, Callable, Awaitable

import asyncio
import re
from collections import defaultdict, Counter
from telethon import hints
from telethon.errors import BadRequestError, ServerError
from traceback import format_exc, format_exception

from ._common import logger, TIMEOUT
from ._retry_queue import PendingDelivery, delivery_retry_queue
from ._stat import NotifierStat
from .. import db, env, web
from ..command import inner
from ..command.utils import default_leave_chat_helper, escape_html
from ..compat import nullcontext
from ..errors_collection import EntityNotFoundError, UserBlockedErrors
from ..helpers.bg import bg
from ..helpers.pipeline import SameFuncPipelineContextManager, StopPipeline
from ..helpers.timeout import BatchTimeout
from ..i18n import i18n
from ..parsing.message import server_error_retry_policy
from ..parsing.post import get_post_from_entry, Post
from ..management import diagnostics
from ..management import articles as article_history
from ..management import send_guard

null_ctx_obj: Final[nullcontext] = nullcontext()


def _rpc_detail(error: BaseException) -> str:
    detail = type(error).__name__
    rpc_code = getattr(error, 'message', None)
    # Fixed Telegram RPC identifiers are safe; arbitrary exception text
    # may contain posts, URLs or request objects and is excluded.
    if isinstance(rpc_code, str) and re.fullmatch(r'[A-Z][A-Z0-9_]{0,79}', rpc_code):
        detail += '; ' + rpc_code
    return detail


async def report_send_error(post: Union[str, Post], user_id: int, error: BaseException) -> None:
    feed_link = getattr(post, 'feed_link', None)
    link = getattr(post, 'link', None)
    title = getattr(post, 'title', None)
    feed_title = getattr(post, 'feed_title', None)
    author = getattr(post, 'author', None)
    trace = ''.join(format_exception(type(error), error, error.__traceback__)).replace('\n', '<br>')
    try:
        error_message = Post(
            f'Something went wrong while sending this post (feed: {feed_link}, user: {user_id}). '
            'Please check:<br><br>' + trace,
            title=title,
            feed_title=feed_title,
            link=link,
            author=author,
            feed_link=feed_link,
        )
        await error_message.send_formatted_post(env.ERROR_LOGGING_CHAT, send_mode=2)
    except Exception as e:
        logger.error(
            f'Failed to send sending error message for {link} '
            f'(feed: {feed_link}, user: {user_id}):',
            exc_info=e,
        )
        await env.bot.send_message(
            env.ERROR_LOGGING_CHAT,
            'An sending error message cannot be sent, please check the logs.',
        )


class Notifier:
    _stat: ClassVar[NotifierStat] = NotifierStat()

    # it may cause memory leak, but they are too small that leaking thousands of that is still not a big deal!
    _on_blocked_lock_bucket: ClassVar[dict[int, asyncio.Lock]] = defaultdict(asyncio.Lock)
    _user_blocked_counter: ClassVar[Counter] = Counter()

    def __init__(
            self,
            feed: db.Feed,
            subs: Sequence[db.Sub],
            entries: Optional[Sequence[MutableMapping]] = None,
            reason: Optional[Union[web.WebError, str]] = None,
            on_blocked_cb: Callable[[hints.EntityLike], Awaitable[None]] = default_leave_chat_helper,
            article_journal=None,
            article_source='scheduled',
            article_keys=None,
            resolve_subscription=None,
    ):
        if entries is not None and reason is not None:
            raise ValueError('entries and reason cannot be set at the same time')
        self._feed: Final[db.Feed] = feed
        self._subs: Final[set[db.Sub]] = set(subs)
        self._entries: Final[Optional[Sequence[MutableMapping]]] = entries
        self._reason: Final[Optional[Union[web.WebError, str]]] = reason
        self._on_blocked_cb: Callable[[hints.EntityLike], Awaitable[None]] = on_blocked_cb
        self._articles = article_journal if article_journal is not None else article_history.current()
        self._article_source = article_source
        self._article_keys = article_keys
        self._resolve_subscription = resolve_subscription

        self._entry_count: Final[int] = len(entries) if entries is not None else 0
        self._sub_count: Final[int] = len(subs)
        self._cached_posts: dict[int, Union[Post, None, False]] = {}
        self._posts_got_counter: Final[Counter] = Counter()

        self._get_post_lock: Union[dict[int, asyncio.Lock], dict[int, nullcontext]] = (
            defaultdict(asyncio.Lock)
            if self._sub_count > 1
            # Reuse the same null ctx obj.
            else defaultdict(lambda: null_ctx_obj)
        )

        self._raise_stop_pipeline_after_leave_chat: bool = False

    def _describe_subtask(self, sub: db.Sub, *_, **__) -> str:
        return f'{sub.id} (feed: {sub.feed_id}, user: {sub.user_id}): {self._feed.link}'

    def _diagnose(self, code, message, sub=None, error=None, *, stage='send', status='failed', level='error'):
        context = {'stage': stage, 'status': status}
        detail = ''
        if error is not None:
            context['exception_type'] = type(error).__name__
            detail = _rpc_detail(error)
        diagnostics.emit('delivery', level, code, message,
                         feed_id=self._feed.id, target_id=sub.user_id if sub is not None else None,
                         detail=detail, context=context)

    def _on_subtask_notified(self, *_, **__):
        self._stat.notified()

    def _on_subtask_deactivated(self, *_, **__):
        self._stat.deactivated()

    def _on_subtask_canceled(self, err: BaseException, sub: db.Sub, *_, **__):
        self._stat.cancelled()
        logger.error(
            f'Notifier subtask failed due to CancelledError: {self._describe_subtask(sub)}',
            exc_info=err,
        )

    def _on_subtask_unknown_error(self, err: BaseException, sub: db.Sub, *_, **__):
        self._stat.unknown_error()
        self._diagnose('delivery.exception', 'Telegram 推送任务发生异常。', sub, err)
        logger.error(
            f'Notifier subtask failed due to an unknown error: {self._describe_subtask(sub)}',
            exc_info=err,
        )

    def _on_subtask_timeout(self, err: BaseException, sub: db.Sub, *_, **__):
        self._stat.timeout()
        self._diagnose('delivery.timeout', 'Telegram 推送任务超时。', sub, err)
        logger.error(
            f'Notifier subtask timed out after {TIMEOUT}s: {self._describe_subtask(sub)}',
            exc_info=err,
        )

    def _on_subtask_timeout_unknown_error(self, err: BaseException, sub: db.Sub, *_, **__):
        self._stat.timeout_unknown_error()
        self._diagnose('delivery.timeout', 'Telegram 推送任务超时。', sub, err)
        logger.error(
            f'Notifier subtask timed out after {TIMEOUT}s and caused an unknown error: {self._describe_subtask(sub)}',
            exc_info=err,
        )

    def _on_notify_sub_with_entry_idx_finish(self, _any: Any, idx: int, *_, **__):
        self._posts_got_counter[idx] += 1
        if self._posts_got_counter[idx] >= self._sub_count and self._cached_posts.get(idx):
            # Release references so that it can be garbage collected while some other posts are being notified.
            self._cached_posts[idx] = None

    def _on_notify_sub_with_entry_idx_error(self, err: BaseException, idx: int, sub: db.Sub, *_, **__):
        self._diagnose('delivery.exception', 'Telegram 推送任务发生异常。', sub, err)
        post = self._cached_posts.get(idx)
        link = post and post.link
        logger.error(
            f'Error occurred while the notifier was sending {link} to sub {self._describe_subtask(sub)}',
            exc_info=err,
        )
        self._on_notify_sub_with_entry_idx_finish(_any=None, idx=idx)

    @classmethod
    def on_periodic_task(cls):
        cls._stat.print_summary()

    async def _get_post(self, idx: int) -> Union[Post, None, False]:
        if (cached := self._cached_posts.get(idx)) is not None:
            return cached
        else:
            assert self._posts_got_counter[idx] == 0

        feed = self._feed
        entry = self._entries[idx]
        link = entry.get('link')
        try:
            post = await get_post_from_entry(entry, feed.title, feed.link)
        except Exception as e:
            self._diagnose('delivery.parse_failed', '文章解析失败，未能生成推送内容。', error=e, stage='parse')
            logger.error(f'Failed to parse the post {link} (feed: {feed.link}) from entry:', exc_info=e)
            try:
                error_message = Post(
                    f'Something went wrong while parsing the post {link} (feed: {feed.link}). '
                    f'Please check:<br><br>' + format_exc().replace('\n', '<br>'),
                    feed_title=feed.title,
                    link=link,
                )
                await error_message.send_formatted_post(env.ERROR_LOGGING_CHAT, send_mode=2)
            except Exception as e:
                logger.error(f'Failed to send parsing error message for {link} (feed: {feed.link}):', exc_info=e)
                await env.bot.send_message(
                    env.ERROR_LOGGING_CHAT,
                    'A parsing error message cannot be sent, please check the logs.',
                )
            self._cached_posts[idx] = False
            return False
        else:
            self._cached_posts[idx] = post
            return post

    async def _notify_sub_with_entry_idx(self, idx: int, sub: db.Sub) -> None:
        if not self._articles or (self._article_keys is not None
                                 and article_history.article_key(self._entries[idx]) not in self._article_keys):
            async with self._get_post_lock[idx]:
                post = await self._get_post(idx)
            if post:
                await self._do_send(sub, post)
            return
        entry = self._entries[idx]
        await self._articles.mark(self._feed.id, entry, sub.user_id, 'queued', source=self._article_source)
        outcome = {'status': 'failed', 'detail': '文章格式化未完成。'}
        try:
            async with self._get_post_lock[idx]:
                post = await self._get_post(idx)
            if post:
                outcome.update(status='unconfirmed', detail='Telegram 未确认完整发送。')
                await self._do_send(sub, post, article_result=outcome, entry=entry)
            else:
                outcome['detail'] = '文章解析失败，未能生成推送内容。'
        except asyncio.CancelledError:
            if outcome['status'] != 'sent':
                outcome['detail'] = '推送任务已中断；如已开始发送，请到目标会话确认送达情况。'
            raise
        except BaseException as error:
            if outcome['status'] not in ('sent', 'failed') or outcome['detail'] == '文章格式化未完成。':
                outcome.update(status='failed', detail=type(error).__name__)
            raise
        finally:
            await self._articles.mark(self._feed.id, entry, sub.user_id, outcome['status'],
                                      detail=outcome['detail'], source=self._article_source)

    async def _notify_sub(self, sub: db.Sub) -> None:
        async with SameFuncPipelineContextManager[[int, db.Sub], None](
                func=self._notify_sub_with_entry_idx,
                on_success=self._on_notify_sub_with_entry_idx_finish,
                on_error=self._on_notify_sub_with_entry_idx_error,
        ) as _notify_sub_with_entry_idx:
            for idx in range(self._entry_count):
                _notify_sub_with_entry_idx(idx, sub)
        # Release references so that it can be garbage collected while some other subs are being notified.
        self._subs.discard(sub)

    async def _notify_all(self) -> None:
        subs = self._subs

        if not subs:
            return

        self._raise_stop_pipeline_after_leave_chat = True

        _notify_sub: BatchTimeout[[db.Sub], None]
        async with BatchTimeout[[db.Sub], None](
                func=self._notify_sub,
                timeout=TIMEOUT,
                loop=env.loop,
                on_success=self._on_subtask_notified,
                on_canceled=self._on_subtask_canceled,
                on_error=self._on_subtask_unknown_error,
                on_timeout=self._on_subtask_timeout,
                on_timeout_error=self._on_subtask_timeout_unknown_error,
        ) as _notify_sub:
            for sub in subs:
                _notify_sub(sub)
            del sub

        logger.debug(f'Notified {self._sub_count} subs: {self._feed.id}: {self._feed.link}')

    async def _deactivate_feed_and_notify_all(self) -> None:
        feed = self._feed
        subs = self._subs
        reason = self._reason

        await inner.utils.deactivate_feed(feed)
        await diagnostics.record('fetch', 'warning', 'fetch.deactivated', '订阅源已停用，相关订阅已暂停。',
                                 feed_id=feed.id, context={'stage': 'process', 'status': 'deactivated'})

        if not subs:  # nobody has subbed it or no active sub exists
            return

        user_id_lang_map: dict[int, str] = dict(
            await db.User.filter(id__in={sub.user_id for sub in subs}).values_list('id', 'lang')
        )
        lang_msg_body_map: dict[str, str] = {
            lang: '\n'.join((
                i18n[lang]['feed_deactivated_warn'],
                (
                    (
                        reason.i18n_message(lang)
                        if isinstance(reason, web.WebError)
                        else reason
                    )
                    if reason
                    else ''
                )
            ))
            for lang in user_id_lang_map.values()
        }

        sub_count = len(subs)
        feed_description = f'{feed.id}: {feed.link}'
        del reason

        _do_send: BatchTimeout[[db.Sub, str], None]
        async with BatchTimeout[[db.Sub, str], None](
                func=self._do_send,
                timeout=TIMEOUT,
                loop=env.loop,
                on_success=self._on_subtask_deactivated,
                on_canceled=self._on_subtask_canceled,
                on_error=self._on_subtask_unknown_error,
                on_timeout=self._on_subtask_timeout,
                on_timeout_error=self._on_subtask_timeout_unknown_error,
        ) as _do_send:
            for sub in subs:
                _do_send(
                    sub=sub,
                    post=(
                            f'<a href="{feed.link}">{escape_html(sub.title or feed.title)}</a>\n' +
                            lang_msg_body_map[user_id_lang_map[sub.user_id]]
                    )
                )
            del sub, subs, feed, user_id_lang_map, lang_msg_body_map

        logger.debug(f'Deactivated {sub_count} subs: {feed_description}')

    async def _do_send(self, sub: db.Sub, post: Union[str, Post], *,
                       article_result=None, entry: Optional[MutableMapping] = None) -> None:
        self._stat.start()
        try:
            if article_result is None and entry is None:
                await self._send(sub, post)
            else:
                kwargs: dict[str, Any] = {}
                if article_result is not None:
                    kwargs['article_result'] = article_result
                if entry is not None:
                    kwargs['entry'] = entry
                await self._send(sub, post, **kwargs)
        finally:
            self._stat.finish()

    async def _send(self, sub: db.Sub, post: Union[str, Post], *,
                    article_result=None, entry: Optional[MutableMapping] = None) -> None:
        user_id = sub.user_id
        try:
            try:
                await env.bot.get_input_entity(user_id)  # verify that the input entity can be gotten first
            except ValueError:  # cannot get the input entity, the user may have banned the bot
                if article_result is not None:
                    article_result.update(status='failed', detail='机器人无法访问此接收会话。')
                self._diagnose('delivery.blocked', '机器人无法向此会话发送消息。', sub,
                               EntityNotFoundError(user_id))
                return await self._on_blocked(
                    user_id=user_id,
                    err_msg=type(EntityNotFoundError).__name__,
                )
            try:
                if self._resolve_subscription is not None:
                    try:
                        sub = await self._resolve_subscription(sub)
                        if sub is None:
                            raise ValueError('Subscription is no longer eligible')
                    except Exception as error:
                        raise send_guard.SendStopped() from error
                if isinstance(post, str):
                    await env.bot.send_message(user_id, post, parse_mode='html', silent=not sub.notify)
                    return None
                if delivery_retry_queue.has_pending(user_id):
                    pending = PendingDelivery(
                        feed=self._feed,
                        sub=sub,
                        post=post,
                        entry=entry,
                        article_journal=self._articles if entry is not None else None,
                        article_source=self._article_source,
                        resolve_subscription=self._resolve_subscription,
                        on_blocked=self._on_blocked,
                    )
                    next_retry_at = delivery_retry_queue.enqueue(pending)
                    if next_retry_at is not None:
                        if article_result is not None:
                            article_result.update(status='queued', detail='目标会话正在等待延迟重试，已按顺序排队。')
                        diagnostics.emit('delivery', 'warning', 'delivery.transport_retry',
                                         '目标会话正在延迟重试，本条消息已按顺序排队。',
                                         feed_id=self._feed.id, target_id=user_id,
                                         context={'stage': 'send', 'status': 'pending',
                                                  'next_retry_at': next_retry_at})
                        return None
                partial_state: dict = {}
                with server_error_retry_policy(report_exhausted=False, capture_partial=partial_state):
                    if self._resolve_subscription is None:
                        delivered = await post.send_formatted_post_according_to_sub(sub)
                    else:
                        with send_guard.enforce(lambda: self._resolve_subscription(sub), sub.user_id):
                            delivered = await post.send_formatted_post_according_to_sub(sub)
                if article_result is not None:
                    article_result.update(status='sent' if delivered is True else 'unconfirmed',
                                          detail='' if delivered is True else 'Telegram 未确认完整发送。')
                from ..management.metrics import record
                if delivered:
                    await record(delivered=1)
                else:
                    self._diagnose('delivery.unconfirmed', 'Telegram 未确认完整发送，不能计为成功推送。',
                                   sub, status='unconfirmed', level='warning')
                if self._user_blocked_counter[user_id]:  # reset the counter if success
                    del self._user_blocked_counter[user_id]
            except UserBlockedErrors as e:
                if article_result is not None:
                    article_result.update(status='failed', detail=type(e).__name__)
                self._diagnose('delivery.blocked', '机器人无法向此会话发送消息。', sub, e)
                return await self._on_blocked(user_id=user_id, err_msg=type(e).__name__)
            except BadRequestError as e:
                if article_result is not None:
                    article_result.update(status='failed', detail=type(e).__name__)
                if e.message == 'TOPIC_CLOSED':
                    self._diagnose('delivery.blocked', '机器人无法向此会话发送消息。', sub, e)
                    return await self._on_blocked(user_id=user_id, err_msg=e.message)
                self._diagnose('delivery.failed', 'Telegram 推送失败。', sub, e)
            except ServerError as e:
                pending = PendingDelivery(
                    feed=self._feed,
                    sub=sub,
                    post=post,
                    entry=entry,
                    article_journal=self._articles if entry is not None else None,
                    article_source=self._article_source,
                    resolve_subscription=self._resolve_subscription,
                    on_blocked=self._on_blocked,
                    partial=partial_state.get('partial'),
                )
                next_retry_at = delivery_retry_queue.enqueue(pending)
                if next_retry_at is not None:
                    if article_result is not None:
                        article_result.update(status='queued', detail='Telegram 服务异常，已进入延迟重试队列。')
                    diagnostics.emit('delivery', 'warning', 'delivery.transport_retry',
                                     'Telegram 服务持续异常，已加入延迟重试队列。',
                                     feed_id=self._feed.id, target_id=user_id,
                                     context={'exception_type': type(e).__name__, 'stage': 'send',
                                              'status': 'pending', 'next_retry_at': next_retry_at})
                    logger.warning(
                        f'Deferred {getattr(post, "link", None)} '
                        f'(feed: {getattr(post, "feed_link", None)}, user: {user_id}) '
                        f'to delayed retry queue ({type(e).__name__})'
                    )
                    return None
                self._diagnose('delivery.transport_failed', 'Telegram 发送重试已达上限，本条消息未完成发送。', sub, e)
                raise
        except send_guard.SendStopped as error:
            if article_result is not None:
                article_result.update(status=error.status, detail=error.detail)
            self._diagnose('delivery.stopped', error.detail, sub, stage='send',
                           status=error.status, level='warning')
        except Exception as e:
            if article_result is not None:
                article_result.update(status='failed', detail=type(e).__name__)
            self._diagnose('delivery.failed', 'Telegram 推送失败。', sub, e)
            logger.error(f'Failed to send {getattr(post, "link", None)} '
                         f'(feed: {getattr(post, "feed_link", None)}, user: {sub.user_id}):', exc_info=e)
            await report_send_error(post, sub.user_id, e)
        return None

    async def _on_blocked(self, user_id: int, err_msg: str):
        on_blocked_lock = self._on_blocked_lock_bucket[user_id]
        if on_blocked_lock.locked():
            return  # no need to unsub twice!
        async with on_blocked_lock:
            if self._user_blocked_counter[user_id] < 5:
                self._user_blocked_counter[user_id] += 1
                return  # skip once
            # fail for 5 times, consider been banned
            del self._user_blocked_counter[user_id]
            logger.error(f'User blocked ({err_msg}): {user_id}')
            await self._on_blocked_cb(user_id)
            diagnostics.emit('delivery', 'warning', 'delivery.deactivated', '多次无法发送，已停止向此会话提供服务。',
                             feed_id=self._feed.id, target_id=user_id,
                             context={'stage': 'send', 'status': 'deactivated'})
            if self._raise_stop_pipeline_after_leave_chat:
                raise StopPipeline()

    @bg
    async def notify_all(self) -> None:
        return (
            await self._notify_all()
            if self._reason is None
            else await self._deactivate_feed_and_notify_all()
        )
