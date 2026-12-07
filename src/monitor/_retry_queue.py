from __future__ import annotations

import asyncio
from collections import deque
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import random
from typing import Any, Awaitable, Callable, MutableMapping, Optional

from telethon.errors import BadRequestError, ServerError

from ._common import logger
from .. import db, env
from ..errors_collection import EntityNotFoundError, UserBlockedErrors
from ..helpers.pipeline import StopPipeline
from ..management import diagnostics, metrics, send_guard
from ..parsing.message import PartialDelivery, send_remaining_messages, server_error_retry_policy

DELAYED_BACKOFF: tuple[float, ...] = (120.0, 300.0, 600.0, 900.0, 1200.0)
DELAYED_JITTER: float = 0.15
MAX_PER_TARGET = 100
MAX_TOTAL = 500


@dataclass
class PendingDelivery:
    feed: db.Feed
    sub: db.Sub
    post: Any
    entry: Optional[MutableMapping]
    article_journal: Any
    article_source: str
    resolve_subscription: Optional[Callable[[db.Sub], Awaitable[Optional[db.Sub]]]]
    on_blocked: Callable[[int, str], Awaitable[None]]
    partial: Optional[PartialDelivery] = None
    attempts: int = 0
    due_at: float = 0.0


@dataclass
class _TargetState:
    queue: deque[PendingDelivery]
    cooldown_until: float = 0.0
    task: Optional[asyncio.Task] = None


class DeliveryRetryQueue:
    """Per-target delayed retry queue for sustained Telegram ServerError outages."""

    def __init__(self,
                 *,
                 backoff: tuple[float, ...] = DELAYED_BACKOFF,
                 jitter: float = DELAYED_JITTER,
                 max_per_target: int = MAX_PER_TARGET,
                 max_total: int = MAX_TOTAL):
        self.backoff = backoff
        self.jitter = jitter
        self.max_per_target = max_per_target
        self.max_total = max_total
        self._targets: dict[int, _TargetState] = {}
        self._total = 0
        self._closed = False

    def has_pending(self, user_id: int) -> bool:
        state = self._targets.get(user_id)
        return bool(state and state.queue)

    def pending_count(self, user_id: Optional[int] = None) -> int:
        if user_id is None:
            return self._total
        state = self._targets.get(user_id)
        return len(state.queue) if state else 0

    def _delay(self, retry_index: int) -> float:
        base = self.backoff[retry_index]
        if base <= 0 or self.jitter <= 0:
            return max(0.0, base)
        return base * random.uniform(max(0.0, 1.0 - self.jitter), 1.0 + self.jitter)

    def enqueue(self, item: PendingDelivery) -> Optional[datetime]:
        if self._closed or self._total >= self.max_total or not self.backoff:
            return None
        user_id = item.sub.user_id
        state = self._targets.get(user_id)
        if state is None:
            state = _TargetState(queue=deque())
            self._targets[user_id] = state
        if len(state.queue) >= self.max_per_target:
            return None

        loop = asyncio.get_running_loop()
        now = loop.time()
        if not state.queue:
            delay = self._delay(0)
            item.due_at = now + delay
            state.cooldown_until = item.due_at
            next_retry_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
        else:
            item.due_at = max(now, state.cooldown_until)
            wait_seconds = max(0.0, item.due_at - now)
            next_retry_at = datetime.now(timezone.utc) + timedelta(seconds=wait_seconds)

        state.queue.append(item)
        self._total += 1
        if state.task is None or state.task.done():
            state.task = loop.create_task(self._worker(user_id), name=f'delivery-retry-{user_id}')
        return next_retry_at

    async def _mark_article(self, item: PendingDelivery, status: str, detail: str = '') -> None:
        if item.article_journal and item.entry is not None:
            await item.article_journal.mark(
                item.feed.id,
                item.entry,
                item.sub.user_id,
                status,
                detail=detail,
                source=item.article_source,
            )

    def _emit(self, item: PendingDelivery, level: str, code: str, message: str, *,
              detail: str = '', status: str = 'failed', attempt: Optional[int] = None,
              error: Optional[BaseException] = None, next_retry_at: Optional[datetime] = None) -> None:
        context: dict[str, Any] = {'stage': 'send', 'status': status}
        if error is not None:
            context['exception_type'] = type(error).__name__
        if attempt is not None:
            context['attempt'] = attempt
        if next_retry_at is not None:
            context['next_retry_at'] = next_retry_at
        diagnostics.emit(
            'delivery',
            level,
            code,
            message,
            feed_id=item.feed.id,
            target_id=item.sub.user_id,
            detail=detail,
            context=context,
        )

    async def _refresh_subscription(self, item: PendingDelivery) -> db.Sub:
        if item.resolve_subscription is not None:
            try:
                sub = await item.resolve_subscription(item.sub)
                if sub is None:
                    raise ValueError('Subscription is no longer eligible')
                return sub
            except Exception as error:
                raise send_guard.SendStopped() from error
        if isinstance(item.sub, db.Sub):
            fresh_sub = await db.Sub.filter(id=item.sub.id, state=1).select_related('user', 'feed').get_or_none()
            if fresh_sub is None or fresh_sub.user.state < 0 or fresh_sub.feed.state != 1:
                raise send_guard.SendStopped()
            return fresh_sub
        return item.sub

    async def _call_on_blocked(self, item: PendingDelivery, err_msg: str) -> None:
        try:
            await item.on_blocked(item.sub.user_id, err_msg)
        except StopPipeline:
            pass

    def _pop_front(self, state: _TargetState) -> None:
        if state.queue:
            state.queue.popleft()
            self._total = max(0, self._total - 1)

    async def _worker(self, user_id: int) -> None:
        from ._notifier import Notifier, _rpc_detail, report_send_error

        state = self._targets.get(user_id)
        if state is None:
            return
        try:
            loop = asyncio.get_running_loop()
            while not self._closed:
                if not state.queue:
                    break
                item = state.queue[0]
                wait = max(item.due_at, state.cooldown_until) - loop.time()
                if wait > 0:
                    await asyncio.sleep(wait)
                if self._closed or not state.queue:
                    break
                item = state.queue[0]

                try:
                    sub = await self._refresh_subscription(item)
                except send_guard.SendStopped as error:
                    self._pop_front(state)
                    await self._mark_article(item, error.status, error.detail)
                    self._emit(item, 'warning', 'delivery.stopped', error.detail, status=error.status)
                    continue

                try:
                    await env.bot.get_input_entity(user_id)
                except ValueError:
                    self._pop_front(state)
                    await self._mark_article(item, 'failed', '机器人无法访问此接收会话。')
                    self._emit(item, 'error', 'delivery.blocked', '机器人无法向此会话发送消息。',
                               detail='EntityNotFoundError', error=EntityNotFoundError(user_id))
                    await self._call_on_blocked(item, type(EntityNotFoundError).__name__)
                    continue

                partial_state: dict[str, PartialDelivery] = {}
                guard_ctx = (
                    send_guard.enforce(lambda s=sub: item.resolve_subscription(s), user_id)
                    if item.resolve_subscription is not None
                    else nullcontext()
                )
                try:
                    with guard_ctx, server_error_retry_policy(
                        backoff=(),
                        report_exhausted=False,
                        capture_partial=partial_state,
                    ):
                        if item.partial is not None:
                            delivered = await send_remaining_messages(item.partial)
                        else:
                            delivered = await item.post.send_formatted_post_according_to_sub(sub)
                except UserBlockedErrors as e:
                    self._pop_front(state)
                    await self._mark_article(item, 'failed', type(e).__name__)
                    self._emit(item, 'error', 'delivery.blocked', '机器人无法向此会话发送消息。',
                               detail=_rpc_detail(e), error=e)
                    await self._call_on_blocked(item, type(e).__name__)
                except BadRequestError as e:
                    self._pop_front(state)
                    await self._mark_article(item, 'failed', type(e).__name__)
                    if e.message == 'TOPIC_CLOSED':
                        self._emit(item, 'error', 'delivery.blocked', '机器人无法向此会话发送消息。',
                                   detail=_rpc_detail(e), error=e)
                        await self._call_on_blocked(item, e.message)
                    else:
                        self._emit(item, 'error', 'delivery.failed', 'Telegram 推送失败。',
                                   detail=_rpc_detail(e), error=e)
                except send_guard.SendStopped as error:
                    self._pop_front(state)
                    await self._mark_article(item, error.status, error.detail)
                    self._emit(item, 'warning', 'delivery.stopped', error.detail, status=error.status)
                except ServerError as e:
                    if partial_state.get('partial') is not None:
                        item.partial = partial_state['partial']
                    item.attempts += 1
                    if item.attempts < len(self.backoff):
                        delay = self._delay(item.attempts)
                        now = loop.time()
                        item.due_at = now + delay
                        state.cooldown_until = item.due_at
                        next_retry_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
                        self._emit(
                            item,
                            'warning',
                            'delivery.transport_retry',
                            'Telegram 服务异常，正在延迟重试。',
                            status='pending',
                            attempt=item.attempts,
                            error=e,
                            next_retry_at=next_retry_at,
                        )
                        await self._mark_article(item, 'queued', 'Telegram 服务异常，正在延迟重试。')
                        logger.warning(
                            f'Delayed retry {item.attempts}/{len(self.backoff)} failed ({type(e).__name__}) '
                            f'for {getattr(item.post, "link", None)} (user: {user_id}), next retry in {delay:.1f}s'
                        )
                    else:
                        self._pop_front(state)
                        state.cooldown_until = loop.time() + min(self.backoff[0], 60.0)
                        await self._mark_article(item, 'failed', type(e).__name__)
                        self._emit(item, 'error', 'delivery.transport_failed',
                                   'Telegram 延迟重试已达上限，本条消息未完成发送。',
                                   attempt=item.attempts, error=e)
                        self._emit(item, 'error', 'delivery.failed', 'Telegram 推送失败。',
                                   detail=_rpc_detail(e), error=e)
                        logger.error(
                            f'Failed to send {getattr(item.post, "link", None)} '
                            f'(feed: {getattr(item.post, "feed_link", None)}, user: {user_id}) '
                            f'after delayed retries:',
                            exc_info=e,
                        )
                        await report_send_error(item.post, user_id, e)
                except Exception as e:
                    self._pop_front(state)
                    await self._mark_article(item, 'failed', type(e).__name__)
                    self._emit(item, 'error', 'delivery.failed', 'Telegram 推送失败。',
                               detail=_rpc_detail(e), error=e)
                    logger.error(
                        f'Failed to send {getattr(item.post, "link", None)} '
                        f'(feed: {getattr(item.post, "feed_link", None)}, user: {user_id}):',
                        exc_info=e,
                    )
                    await report_send_error(item.post, user_id, e)
                else:
                    self._pop_front(state)
                    state.cooldown_until = 0.0
                    if delivered is True:
                        await metrics.record(delivered=1)
                        await self._mark_article(item, 'sent', '')
                        self._emit(item, 'info', 'delivery.recovered', '延迟重试推送成功。',
                                   status='sent', attempt=item.attempts + 1)
                        if Notifier._user_blocked_counter[user_id]:
                            del Notifier._user_blocked_counter[user_id]
                        logger.info(
                            f'Delayed retry succeeded for {getattr(item.post, "link", None)} '
                            f'(feed: {getattr(item.post, "feed_link", None)}, user: {user_id}, attempt {item.attempts + 1})'
                        )
                    else:
                        await self._mark_article(item, 'unconfirmed', 'Telegram 未确认完整发送。')
                        self._emit(item, 'warning', 'delivery.unconfirmed',
                                   'Telegram 未确认完整发送，不能计为成功推送。', status='unconfirmed')
        finally:
            if self._targets.get(user_id) is state and not state.queue:
                del self._targets[user_id]

    async def close(self) -> None:
        self._closed = True
        tasks = [state.task for state in self._targets.values() if state.task is not None and not state.task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for state in self._targets.values():
            while state.queue:
                item = state.queue.popleft()
                await self._mark_article(item, 'failed', '实例停止，延迟重试已取消，本篇未发送。')
        self._targets.clear()
        self._total = 0

    def reset(self) -> None:
        self._closed = False
        self._targets.clear()
        self._total = 0


delivery_retry_queue = DeliveryRetryQueue()
