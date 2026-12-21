"""Operational history for administrators and authorized log readers."""
import asyncio
from aiohttp import web

from .. import db
from .diagnostics import RecordScope, text
from .service import Problem, integer


def install(routes, service, admin):
    journal = service.store.diagnostics

    async def names(result):
        feed_ids = {int(item['feed_id']) for item in result['items'] if item['feed_id'] is not None}
        target_ids = {item['target_id'] for item in result['items'] if item.get('target_id') is not None}
        feeds, targets = await asyncio.gather(
            db.Feed.filter(id__in=feed_ids).values('id', 'title'), service.store.target_map(target_ids))
        feed_titles = {str(feed['id']): feed['title'] for feed in feeds}
        for item in result['items']:
            title = feed_titles.get(item['feed_id'])
            item['feed_title'] = text(title, 400) if title is not None else None
            target = targets.get(item.get('target_id'))
            if 'target_id' in item:
                item['target_title'] = text(target['title'], 400) if target is not None else None
        return result

    async def records(request, *, runs=False):
        admin(request)
        scope = await RecordScope.resolve(service, request['principal'])
        read = journal.runs if runs else journal.history
        if 'id' not in request.match_info:
            return web.json_response(await names(await read(request.query, scope=scope)))
        feed_id = integer(request.match_info['id'], '订阅源 ID', 1, 2 ** 63 - 1)
        scope.check_feed(feed_id)
        feed = await db.Feed.get_or_none(id=feed_id)
        if feed is None:
            raise Problem('订阅源不存在，可能已被删除。', 404)
        query = dict(request.query)
        if not runs and 'feed_id' in query and query['feed_id'] != str(feed_id):
            raise Problem('日志筛选的订阅源与当前订阅源不一致。')
        query['feed_id'] = str(feed_id)
        result = await names(await read(query, scope=scope))
        title = text(feed.title, 400) if feed.title and request['principal']['kind'] == 'token' else feed.title
        result['feed'] = dict(id=str(feed.id), title=title, errors=feed.error_count, state=feed.state,
                              next_check_time=feed.next_check_time.isoformat() if feed.next_check_time else None)
        if runs:
            result['feed']['interval'] = feed.interval
        return web.json_response(result)

    @routes.get('/api/diagnostics')
    @routes.get('/api/feeds/{id}/diagnostics')
    async def history(request):
        return await records(request)

    @routes.get('/api/fetch-runs')
    @routes.get('/api/feeds/{id}/fetch-runs')
    async def runs(request):
        return await records(request, runs=True)
