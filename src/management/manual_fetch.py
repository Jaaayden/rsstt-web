"""Bounded, explicit administrator checks using the running bot's pipeline."""
import asyncio
import logging
import secrets
import time
import re
from collections import OrderedDict
from datetime import datetime, timezone

from aiohttp import web as http

from .. import db, web
from ..monitor._monitor import Monitor, _fetch_failure
from ..parsing.post import get_post_from_entry
from .service import Problem
from . import permissions, send_guard

logger = logging.getLogger('RSStT.management.manual_fetch')

ACTIVE_LIMIT = 3
HISTORY_LIMIT = 100
HISTORY_SECONDS = 15 * 60
TASK_TIMEOUT = 120
BATCH_LIMIT = 100
BATCH_HISTORY = 10
BATCH_RETRY = (('MANUAL_FETCH_LIMIT', 'MANUAL_FETCH_BUSY'), 90)  # codes worth waiting for, seconds to keep trying
MODES = ('updates', 'test_latest')
MODE_PERMISSIONS = {'updates': 'fetch:run', 'test_latest': 'delivery:test'}
DEPARTED = ('left', 'banned', 'disabled')


class ManualFetch:
    def __init__(self, service, *, snapshot=False):
        self.service = service
        self.store = service.store
        self.snapshot = snapshot
        self.jobs = OrderedDict()
        self.tasks = {}
        self.feed_jobs = {}
        self.batches = OrderedDict()
        self.batch_task = None
        self.initial_tasks = set()
        self.closed = False
        self.lock = asyncio.Lock()

    def _prune(self):
        now = time.monotonic()
        for ident, job in tuple(self.jobs.items()):
            if ident not in self.tasks and (now - job['_updated'] > HISTORY_SECONDS or len(self.jobs) > HISTORY_LIMIT):
                self.jobs.pop(ident)
                if self.feed_jobs.get(job['feed_id']) == ident:
                    self.feed_jobs.pop(job['feed_id'], None)

    @staticmethod
    def public(job):
        return {key: value for key, value in job.items() if not key.startswith('_')}

    async def eligible(self, feed_id):
        departed = await self.store.departed_ids()
        return await db.Sub.filter(feed_id=feed_id, state=1).exclude(user__state=-1).exclude(
            user_id__in=departed).select_related('feed', 'user')

    @staticmethod
    def owner(principal):
        return principal['id'] if principal.get('kind') == 'token' else None

    async def authorize(self, principal, mode, *, initial=False):
        if principal.get('kind') == 'token':
            principal = await self.store.refresh_principal(principal)
            if principal is None:
                raise Problem('令牌已失效。', 401, code='UNAUTHENTICATED')
        capability = ('subscriptions:write' if initial and principal.get('capabilities') is None
                      else MODE_PERMISSIONS[mode])
        permissions.require(principal, capability)
        return principal

    async def check_scope(self, principal, feed_id, target_id, mode):
        self.service.allowed(principal, target_id)
        self.service.allowed_feed(principal, int(feed_id))
        if mode == 'updates':
            await permissions.check_shared(principal, feed_id)

    async def check_job_scope(self, principal, job, mode):
        await self.check_scope(principal, job['feed_id'], job.get('target_id', job.get('_target_id')), mode)
        for feed_id in tuple(job.get('_scope_feeds', ())):
            if feed_id != int(job['feed_id']):
                self.service.allowed_feed(principal, feed_id)
                await permissions.check_shared(principal, feed_id)
        for target_id in tuple(job.get('_scope_targets', ())):
            self.service.allowed(principal, target_id)

    async def subscription(self, ident, principal, *, active=True):
        sub = await self.service.subscription(ident, principal)
        if sub.user.state == -1:
            raise Problem('该会话已被封禁，无法抓取或测试推送。请先解除封禁。', 409,
                          code='MANUAL_FETCH_BANNED')
        target = (await self.store.target_map([sub.user_id])).get(str(sub.user_id), {})
        if target.get('membership') in DEPARTED:
            raise Problem('机器人已退出或无法服务这个会话，不能执行抓取或测试推送。', 409,
                          code='MANUAL_FETCH_DEPARTED')
        if active and sub.state != 1:
            raise Problem('此订阅已暂停，请先恢复订阅，再执行抓取或测试推送。', 409,
                          code='MANUAL_FETCH_PAUSED')
        if active and sub.feed.state != 1:
            raise Problem('此订阅源已停用，请先恢复订阅源，再执行抓取或测试推送。', 409,
                          code='MANUAL_FETCH_INACTIVE')
        return sub

    async def describe(self, ident, principal):
        sub = await self.service.subscription(ident, principal)
        reason, code = None, None
        try:
            self.offline_check()
            await self.subscription(ident, principal)
        except Problem as error:
            reason, code = error.message, error.code
        modes = list(MODES)
        if principal.get('kind') == 'token':
            modes = [mode for mode in modes if MODE_PERMISSIONS[mode] in (principal.get('capabilities') or ())]
            recipients = 1 if 'test_latest' in modes else 0
            if 'updates' in modes:
                try:
                    eligible = await self.eligible(sub.feed_id)
                    await permissions.check_shared(principal, sub.feed_id)
                    for recipient in eligible:
                        self.service.allowed(principal, recipient.user_id)
                except Problem as error:
                    modes.remove('updates')
                    if not modes:
                        reason, code = error.message, error.code
                else:
                    recipients = len(eligible)
        else:
            recipients = len(await self.eligible(sub.feed_id))
        return dict(available=reason is None and bool(modes), reason=reason, code=code,
                    simulated=self.service.demo, modes=modes, feed_id=str(sub.feed_id),
                    target_id=str(sub.user_id), affected_recipients=recipients)

    def offline_check(self):
        if self.snapshot:
            raise Problem('真实数据离线预览不执行 RSS 抓取或 Telegram 推送，请在联网测试实例中使用。', 409,
                          code='MANUAL_FETCH_OFFLINE')
        if self.closed:
            raise Problem('实例正在停止，无法创建新的抓取任务。', 409, code='MANUAL_FETCH_STOPPING')

    async def submit(self, ident, principal, values, *, initial=False):
        async with self.lock:
            return await self._submit(ident, principal, values, initial=initial)

    async def _submit(self, ident, principal, values, *, initial=False):
        self.offline_check()
        if set(values) != {'mode', 'confirm'} or values.get('mode') not in MODES or values.get('confirm') is not True:
            raise Problem('请选择抓取方式，并明确确认推送范围。', code='MANUAL_FETCH_CONFIRM_REQUIRED')
        mode = values['mode']
        principal = await self.authorize(principal, mode, initial=initial)
        sub = await self.subscription(ident, principal)
        await self.check_scope(principal, sub.feed_id, sub.user_id, mode)
        self._prune()
        feed_id = str(sub.feed_id)
        existing = self.jobs.get(self.feed_jobs.get(feed_id))
        if existing and (existing['id'] in self.tasks or time.monotonic() - existing['_updated'] < 2):
            if (existing['mode'] == mode and existing['subscription_id'] == str(sub.id)
                    and existing['_owner'] == self.owner(principal)):
                await self.check_job_scope(principal, existing, mode)
                return self.public(existing)
            raise Problem('这个订阅源已有手动任务，请等待当前任务完成。', 409, code='MANUAL_FETCH_BUSY')
        if len(self.tasks) >= ACTIVE_LIMIT:
            raise Problem('正在处理的手动任务较多，请等待已有任务完成后重试。', 429,
                          code='MANUAL_FETCH_LIMIT')
        monitor = Monitor.get_instance()
        if monitor.manual_busy(sub.feed_id):
            raise Problem('这个订阅源正在抓取，请等待当前任务完成后重试。', 409,
                          code='MANUAL_FETCH_BUSY')
        recipients = await self.eligible(sub.feed_id) if mode == 'updates' else [sub]
        if principal.get('kind') == 'token':
            for recipient in recipients:
                self.service.allowed(principal, recipient.user_id)
        job = dict(id=secrets.token_hex(12), status='queued', mode=mode, feed_id=feed_id,
                   subscription_id=str(sub.id), target_id=str(sub.user_id), simulated=self.service.demo,
                   affected_recipients=len(recipients), result=None, error=None, code=None,
                   _updated=time.monotonic(), _initial=initial, _owner=self.owner(principal),
                   _scope_feeds={sub.feed_id}, _scope_targets={str(s.user_id) for s in recipients})
        # No await between registration and task creation: repeated submissions
        # observe the same job before any transport can start.
        self.jobs[job['id']] = job
        self.feed_jobs[feed_id] = job['id']
        self.tasks[job['id']] = asyncio.create_task(self._run(job, principal, monitor))
        self._prune()
        await self.log(job, 'manual.requested', '已提交手动抓取任务。')
        return self.public(job)

    def get(self, ident):
        self._prune()
        job = self.jobs.get(ident)
        if job is None:
            raise Problem('找不到手动抓取任务，可能已超过记录保留时间。', 404,
                          code='MANUAL_FETCH_JOB_NOT_FOUND')
        return self.public(job)

    async def get_for(self, ident, principal):
        result = self.get(ident)
        if principal.get('kind') == 'token':
            job = self.jobs[ident]
            if job['_owner'] != self.owner(principal):
                raise Problem('找不到手动抓取任务，可能已超过记录保留时间。', 404,
                              code='MANUAL_FETCH_JOB_NOT_FOUND')
            principal = await self.authorize(principal, job['mode'])
            await self.check_job_scope(principal, job, job['mode'])
        return result

    async def submit_batch(self, ids, principal):
        async with self.lock:
            return await self._submit_batch(ids, principal)

    async def _submit_batch(self, ids, principal):
        """Fetch several feeds one after another, the same way the single "fetch now" does."""
        self.offline_check()
        if not isinstance(ids, list) or not 1 <= len(ids) <= BATCH_LIMIT:
            raise Problem(f'每次可抓取 1–{BATCH_LIMIT} 个订阅。')
        principal = await self.authorize(principal, 'updates')
        if self.batch_task and not self.batch_task.done():
            raise Problem('已有批量抓取正在进行，请等待它完成。', 409, code='MANUAL_FETCH_BUSY')
        # Authorise the whole selection first; one job per feed, since a fetch serves every chat of that feed.
        subs = [await self.service.subscription(ident, principal) for ident in dict.fromkeys(ids)]
        per_feed = {}
        for sub in subs:
            await self.check_scope(principal, sub.feed_id, sub.user_id, 'updates')
            per_feed.setdefault(sub.feed_id, sub)
        items = [dict(subscription_id=str(sub.id), feed_id=str(feed_id), status='queued', error=None, code=None,
                      new_entries=None, _target_id=str(sub.user_id)) for feed_id, sub in per_feed.items()]
        batch = dict(id=secrets.token_hex(12), status='running', total=len(items), items=items,
                     counts=dict(completed=0, failed=0, skipped=0), _updated=time.monotonic(),
                     _owner=self.owner(principal))
        self.batches[batch['id']] = batch
        while len(self.batches) > BATCH_HISTORY:
            self.batches.popitem(last=False)
        self.batch_task = asyncio.create_task(self._run_batch(batch, principal))
        return self.public_batch(batch)

    @staticmethod
    def public_batch(batch):
        return {**{key: value for key, value in batch.items() if not key.startswith('_')},
                'items': [ManualFetch.public(item) for item in batch['items']], 'counts': dict(batch['counts'])}

    def get_batch(self, ident):
        batch = self.batches.get(ident)
        if batch is None:
            raise Problem('找不到批量抓取任务，可能已超过记录保留时间。', 404, code='MANUAL_FETCH_JOB_NOT_FOUND')
        return self.public_batch(batch)

    async def get_batch_for(self, ident, principal):
        result = self.get_batch(ident)
        if principal.get('kind') == 'token':
            batch = self.batches[ident]
            if batch['_owner'] != self.owner(principal):
                raise Problem('找不到批量抓取任务，可能已超过记录保留时间。', 404,
                              code='MANUAL_FETCH_JOB_NOT_FOUND')
            principal = await self.authorize(principal, 'updates')
            for item in batch['items']:
                await self.check_job_scope(principal, item, 'updates')
        return result

    async def _run_batch(self, batch, principal):
        try:
            for item in batch['items']:
                item['status'] = 'running'
                try:
                    job = await self._submit_waiting(item['subscription_id'], principal)
                    task = self.tasks.get(job['id'])
                    if task:
                        await asyncio.wait({task})
                    job = self.jobs.get(job['id'], job)
                    for key in ('_scope_feeds', '_scope_targets'):
                        if key in job:
                            item[key] = job[key]
                    if job['status'] == 'completed':
                        item.update(status='completed', new_entries=(job.get('result') or {}).get('new_entries'))
                    else:
                        item.update(status='failed', error=job.get('error'), code=job.get('code'))
                except Problem as error:
                    # Paused, banned, departed ... : nothing to fetch for this one.
                    item.update(status='skipped', error=error.message, code=error.code)
                except asyncio.CancelledError:
                    item.update(status='failed', error='实例停止，批量抓取已中断。', code='MANUAL_FETCH_CANCELLED')
                    raise
                except Exception:
                    item.update(status='failed', error='抓取未完成，请查看抓取日志。', code='MANUAL_FETCH_FAILED')
                batch['counts'][item['status']] += 1
                batch['_updated'] = time.monotonic()
            batch['status'] = 'completed'
        except asyncio.CancelledError:
            batch['status'] = 'failed'
            for item in batch['items']:
                if item['status'] in ('queued', 'running'):
                    item.update(status='failed', error='实例停止，批量抓取已中断。', code='MANUAL_FETCH_CANCELLED')
            raise
        finally:
            batch['_updated'] = time.monotonic()

    def check_new(self, sub_ids, principal):
        """Check just-subscribed feeds once right away, so their log and recent articles are not empty until the next round."""
        if not sub_ids or self.snapshot or self.closed or self.service.demo:
            return
        task = asyncio.create_task(self._check_new(list(sub_ids), principal))
        self.initial_tasks.add(task)
        task.add_done_callback(self.initial_tasks.discard)

    async def _check_new(self, sub_ids, principal):
        for ident in sub_ids:
            try:
                job = await self._submit_waiting(ident, principal, initial=True)
                task = self.tasks.get(job['id'])
                if task:
                    await asyncio.wait({task})
            except Problem:
                continue  # paused, banned, left ...: the scheduled run takes over
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning(f'First check of subscription {ident} did not run', exc_info=True)

    async def _submit_waiting(self, ident, principal, *, initial=False):
        codes, seconds = BATCH_RETRY
        deadline = time.monotonic() + seconds
        while True:
            try:
                return await self.submit(ident, principal, dict(mode='updates', confirm=True), initial=initial)
            except Problem as error:
                if error.code not in codes or time.monotonic() > deadline:
                    raise
            await asyncio.sleep(1)

    async def log(self, job, code, message, *, error=None):
        if job.get('_initial') and not error:
            return  # the first check after subscribing is routine; its result is in the fetch records
        context = {'stage': 'manual', 'status': job['status']}
        if error:
            context['exception_type'] = type(error).__name__
        await self.store.diagnostics.record('fetch', 'error' if error else 'info', code, message,
                                            feed_id=job['feed_id'], target_id=job['target_id'], context=context)

    async def _run(self, job, principal, monitor):
        job['status'] = 'running'
        try:
            async with monitor.manual_slot(int(job['feed_id'])):
                job['result'] = await asyncio.wait_for(self.execute(job, principal, monitor), TASK_TIMEOUT)
            job['status'] = 'completed'
            await self.log(job, 'manual.completed', '手动抓取检查已完成。')
        except asyncio.CancelledError as error:
            job.update(status='failed', code='MANUAL_FETCH_CANCELLED',
                       error='实例停止，手动任务已中断；如已开始发送，请到目标会话确认送达情况。')
            await self.log(job, 'manual.cancelled', '实例停止，手动抓取任务已中断。', error=error)
            raise
        except Problem as error:
            job.update(status='failed', code=error.code or 'MANUAL_FETCH_FAILED', error=error.message)
            await self.log(job, 'manual.failed', '手动抓取或测试推送未完成。', error=error)
        except asyncio.TimeoutError as error:
            job.update(status='failed', code='MANUAL_FETCH_TIMEOUT',
                       error='手动任务超时；如已开始发送，请到目标会话和运行日志确认结果。')
            await self.log(job, 'manual.failed', '手动抓取或测试推送超时。', error=error)
        except Exception as error:
            job.update(status='failed', code='MANUAL_FETCH_FAILED',
                       error='手动抓取或测试推送未完成，请查看抓取日志及相关运行日志。')
            await self.log(job, 'manual.failed', '手动抓取或测试推送未完成。', error=error)
        finally:
            job['_updated'] = time.monotonic()
            self.tasks.pop(job['id'], None)

    async def execute(self, job, principal, monitor):
        mode = job['mode']
        initial = job.get('_initial', False)
        principal = await self.authorize(principal, mode, initial=initial)
        token = principal.get('kind') == 'token'
        if token and 'feed_id' in job and 'target_id' in job:
            await self.check_job_scope(principal, job, mode)
        sub = await self.subscription(job['subscription_id'], principal)
        if token and (job.get('feed_id', str(sub.feed_id)) != str(sub.feed_id)
                      or job.get('target_id', str(sub.user_id)) != str(sub.user_id)):
            permissions.deny_scope()
        await self.check_scope(principal, sub.feed_id, sub.user_id, mode)
        if self.service.demo:
            await asyncio.sleep(0)
            return dict(outcome='simulated', new_entries=0, push_status='simulated',
                        affected_recipients=job['affected_recipients'])
        if mode == 'updates':
            result = {}
            headers = await self.headers(sub.feed.link)

            async def authorize_feed(feed_id):
                current = await self.authorize(principal, mode, initial=initial)
                await self.check_scope(current, sub.feed_id, sub.user_id, mode)
                if feed_id != sub.feed_id:
                    await permissions.check_shared(current, feed_id)
                for target_id in job.get('_scope_targets', ()):
                    self.service.allowed(current, target_id)
                job.setdefault('_scope_feeds', set()).add(feed_id)
                return current

            async def scoped_eligible(feed_id):
                current = await authorize_feed(feed_id)
                subs = await self.eligible(feed_id)
                for recipient in subs:
                    self.service.allowed(current, recipient.user_id)
                job.setdefault('_scope_targets', set()).update(str(recipient.user_id) for recipient in subs)
                return subs

            async def resolve(pending, *, active=True):
                current = await authorize_feed(pending.feed_id) if token else principal
                latest = await self.subscription(pending.id, current, active=active)
                if token and (latest.feed_id != pending.feed_id or latest.user_id != pending.user_id):
                    permissions.deny_scope()
                return latest

            monitor._stat.start()
            try:
                await monitor._do_monitor_a_feed(sub.feed, datetime.now(timezone.utc), force=True,
                    subscription_provider=scoped_eligible if token else self.eligible,
                    result=result, request_headers=headers,
                    article_journal=getattr(self.store, 'articles', False), article_source='manual',
                    authorize_feed=authorize_feed if token else None, resolve_subscription=resolve,
                    resolve_deactivated_subscription=lambda pending: resolve(pending, active=False))
            finally:
                monitor._stat.finish()
            if result.get('outcome') in ('failed', 'deactivation_requested', 'exception'):
                raise Problem('抓取失败，请打开抓取日志查看 HTTP 状态、异常原因和重试安排。',
                              code='MANUAL_FETCH_FAILED')
            if result.get('outcome') == 'rate_limited':
                raise Problem('接收会话当前均受 Telegram 限流，未执行本次抓取；请等待限流结束后重试。',
                              code='MANUAL_FETCH_RATE_LIMITED')
            if result.get('outcome') == 'skipped':
                raise Problem('当前没有可以接收推送的启用订阅，未执行本次抓取。',
                              code='MANUAL_FETCH_NO_RECIPIENTS')
            return result
        return await self.test_latest(sub, job, principal)

    async def headers(self, url):
        # Read this instance's override directly; no process-global store is
        # installed by app creation in tests or offline previews.
        rows = await self.store.rows('SELECT user_agent FROM feed_fetch_options WHERE url=?', (url,))
        return {'User-Agent': rows[0]['user_agent']} if rows else {}

    async def test_latest(self, sub, job, principal):
        async def resolve(*, active=True):
            current = await self.authorize(principal, 'test_latest')
            if not active and current.get('kind') != 'token':
                return sub
            if current.get('kind') == 'token':
                await self.check_scope(current, sub.feed_id, sub.user_id, 'test_latest')
            selected = (await self.subscription(sub.id, current) if active else
                        await self.service.subscription(sub.id, current))
            if current.get('kind') == 'token' and (selected.feed_id != sub.feed_id or selected.user_id != sub.user_id):
                permissions.deny_scope()
            return selected

        headers = await self.headers(sub.feed.link)
        await resolve(active=False)
        started = time.monotonic()
        wf = await web.feed_get(sub.feed.link, headers=headers, verbose=False)
        await resolve(active=False)
        context = {'stage': 'request', 'duration_ms': round((time.monotonic() - started) * 1000)}
        if isinstance(wf.status, int) and 100 <= wf.status <= 599:
            context['http_status'] = wf.status
        if wf.rss_d is None:
            detail, extra = _fetch_failure(wf)
            await self.store.diagnostics.record('fetch', 'error', 'fetch.failed', '订阅源抓取失败。',
                feed_id=sub.feed_id, detail=detail, context={**context, **extra})
            raise Problem('抓取失败，请打开抓取日志查看错误原因。', code='MANUAL_FETCH_FAILED')
        journal = getattr(self.store, 'articles', None)
        if journal:
            await journal.capture(sub.feed_id, wf.rss_d.entries)
        await self.store.diagnostics.record('fetch', 'info', 'manual.test_fetched', '测试抓取已完成。',
                                            feed_id=sub.feed_id, target_id=sub.user_id, context=context)
        if not wf.rss_d.entries:
            raise Problem('该订阅源当前没有文章，无法测试推送最新一篇。', code='MANUAL_FETCH_EMPTY')
        entry = wf.rss_d.entries[0]
        await resolve(active=False)
        return await self.deliver(sub, entry, resolve, source='test')

    async def deliver(self, sub, entry, resolve, *, source):
        journal = getattr(self.store, 'articles', None)
        outcome = {'status': 'failed', 'detail': '手动推送未完成。'}
        if journal:
            await journal.mark(sub.feed_id, entry, sub.user_id, 'queued', source=source)
        try:
            await self.service.gateway.inspect(sub.user_id)
            try:
                post = await get_post_from_entry(entry, sub.feed.title, sub.feed.link)
            except Exception as error:
                await self.delivery_error(sub, 'delivery.parse_failed', '文章解析失败，未能生成推送内容。', error, 'parse')
                raise
            # A pause or ban while fetching/formatting takes effect before send.
            sub = await resolve()
            outcome.update(status='unconfirmed', detail='Telegram 未确认完整发送。')
            try:
                with send_guard.enforce(resolve, sub.user_id):
                    confirmed = await post.send_formatted_post_according_to_sub(sub)
            except send_guard.SendStopped as error:
                outcome.update(status=error.status, detail=error.detail)
                raise Problem(error.detail, code='MANUAL_PUSH_STOPPED') from error
            except Exception as error:
                outcome.update(status='failed', detail=type(error).__name__)
                await self.delivery_error(sub, 'delivery.failed', 'Telegram 推送失败。', error, 'send')
                raise
            if confirmed is not True:
                await self.store.diagnostics.record('delivery', 'warning', 'delivery.unconfirmed',
                    'Telegram 未确认完整发送，不能计为成功推送。', feed_id=sub.feed_id, target_id=sub.user_id,
                    context={'stage':'send', 'status':'unconfirmed'})
                raise Problem('Telegram 未确认完整发送，请到目标会话和运行日志确认结果。',
                              code='MANUAL_PUSH_UNCONFIRMED')
            outcome.update(status='sent', detail='')
            from . import metrics
            await metrics.record(delivered=1)
            await self.store.diagnostics.record('delivery', 'info', 'manual.test_delivered' if source == 'test' else 'delivery.replayed',
                                                '测试文章已确认推送。' if source == 'test' else '拦截文章已确认补发。',
                                                feed_id=sub.feed_id, target_id=sub.user_id,
                                                context={'stage': 'send', 'status': 'sent'})
            return dict(outcome='test_delivered', new_entries=0, push_status='confirmed', affected_recipients=1)
        except asyncio.CancelledError:
            if outcome['status'] != 'sent':
                outcome['detail'] = '手动推送已中断，请到目标会话确认送达情况。'
            raise
        except Exception as error:
            if outcome['status'] == 'failed':
                outcome['detail'] = error.message if isinstance(error, Problem) else type(error).__name__
            raise
        finally:
            if journal:
                await journal.mark(sub.feed_id, entry, sub.user_id, outcome['status'],
                                   detail=outcome['detail'], source=source)

    async def delivery_error(self, sub, code, message, error, stage):
        detail = type(error).__name__
        rpc = getattr(error, 'message', None)
        if isinstance(rpc, str) and re.fullmatch(r'[A-Z][A-Z0-9_]{0,79}', rpc):
            detail += '; ' + rpc
        await self.store.diagnostics.record('delivery', 'error', code, message,
            feed_id=sub.feed_id, target_id=sub.user_id, detail=detail,
            context={'stage':stage, 'status':'failed', 'exception_type':type(error).__name__})

    async def close(self):
        self.closed = True
        pending = [self.batch_task] if self.batch_task and not self.batch_task.done() else []
        pending += list(self.initial_tasks)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        tasks = dict(self.tasks)
        if tasks:
            Monitor.get_instance().stop_manual_resubmission(
                int(self.jobs[ident]['feed_id']) for ident in tasks if ident in self.jobs)
        for task in tasks.values():
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks.values(), return_exceptions=True)
        # A task cancelled before its coroutine first runs has no finally block.
        for ident in tasks:
            job = self.jobs.get(ident)
            if job and job['status'] in ('queued', 'running'):
                job.update(status='failed', code='MANUAL_FETCH_CANCELLED',
                           error='实例停止，手动任务已中断；如已开始发送，请到目标会话确认送达情况。',
                           _updated=time.monotonic())
            self.tasks.pop(ident, None)


def install(routes, service, admin, body, *, snapshot=False):
    manager = ManualFetch(service, snapshot=bool(snapshot))
    service.new_feed_check = manager.check_new

    @routes.get('/api/subscriptions/{id}/fetch-now')
    async def describe(request):
        admin(request)
        return http.json_response(await manager.describe(request.match_info['id'], request['principal']))

    @routes.post('/api/subscriptions/{id}/fetch-now')
    async def submit(request):
        admin(request)
        job = await manager.submit(request.match_info['id'], request['principal'], await body(request))
        return http.json_response(job, status=202)

    @routes.post('/api/subscriptions/fetch-now/batch')
    async def submit_batch(request):
        admin(request)
        values = await body(request)
        if set(values) != {'ids', 'confirm'} or values.get('confirm') is not True:
            raise Problem('请明确确认推送范围。', code='MANUAL_FETCH_CONFIRM_REQUIRED')
        return http.json_response(await manager.submit_batch(values['ids'], request['principal']), status=202)

    @routes.get('/api/fetch-batches/{id}')
    async def batch_status(request):
        admin(request)
        return http.json_response(await manager.get_batch_for(request.match_info['id'], request['principal']))

    @routes.get('/api/fetch-jobs/{id}')
    async def status(request):
        admin(request)
        return http.json_response(await manager.get_for(request.match_info['id'], request['principal']))

    return manager
