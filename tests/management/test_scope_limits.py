"""A token's feed and chat scopes intersect, including indirect batch actions."""
import pytest
from lxml import etree

from src import db
from src.management.service import Service


async def scoped(ctx, *capabilities, targets=('-1001', '2')):
    _, secret = await ctx.store.issue('Scope', 'token', 'read', targets=targets, feeds=[ctx.feed.id],
                                      capabilities=['subscriptions:read', *capabilities])
    return {'Authorization': 'Bearer ' + secret}


async def outside(ctx):
    feed = await db.Feed.create(title='Other feed', link='https://other.example/rss', error_count=10)
    await db.Sub.create(user_id=2, feed=feed)
    return await db.Sub.create(user_id=ctx.sub.user_id, feed=feed)


async def test_scoped_target_visibility_and_counts(context):
    await outside(context)
    await db.Sub.filter(id=context.sub.id).update(state=0)
    service = Service(context.store, context.gateway)
    principal = {'targets': ['-1001', '2'], 'feeds': [context.feed.id]}

    # -1002 subscribes to the right feed but falls outside the chat grant.
    # 2 is authorized but subscribes only to a feed outside the grant.
    result = await service.targets(principal, {'size': '1'})
    assert result['total'] == 1
    row, = result['items']
    assert row['id'] == '-1001'
    assert (row['subscriptions'], row['active_subscriptions'], row['attention']) == (1, 0, 0)
    assert (await service.targets(principal, {'visibility': 'active'}))['total'] == 0
    assert (await service.targets(principal, {'visibility': 'inactive'}))['total'] == 1
    assert (await service.targets(principal, {'q': 'Target 2'}))['total'] == 0
    principal['targets'] = None
    assert (await service.targets(principal, {}))['total'] == 2
    assert (await service.targets(principal, {'visibility': 'active'}))['total'] == 1


async def test_reading_and_exporting_both_apply_the_intersection(context):
    other = await outside(context)
    headers = await scoped(context, 'targets:read')
    client = context.client

    async def get(path):
        return await client.get('/api/' + path, headers=headers)

    subs = await (await get('subscriptions')).json()
    assert subs['total'] == 1 and [s['id'] for s in subs['items']] == [context.sub.id]
    assert (await (await get('subscriptions?attention=1')).json())['total'] == 0
    assert (await get(f'subscriptions/{other.id}')).status == 404
    assert (await get(f'subscriptions/opml?ids={context.sub.id},{other.id}')).status == 404
    for path in ('subscriptions/opml', 'subscriptions/opml?target=-1001', 'targets/-1001/opml'):
        response = await get(path)
        assert response.status == 200
        assert etree.fromstring(await response.read()).xpath('.//outline/@xmlUrl') == [context.feed.link]
    for path in ('subscriptions?target=-1002', 'targets/-1002/opml', f'feeds/{other.feed_id}/recipients'):
        response = await get(path)
        assert response.status == 403 and (await response.json())['code'] == 'SCOPE_DENIED'
    assert (await get('targets/2/opml')).status == 404
    recipients = await (await get(f'feeds/{context.feed.id}/recipients')).json()
    assert [s['target'] for s in recipients['items']] == ['-1001']


async def test_mixed_selection_and_indirect_writes_are_checked_before_mutation(context):
    other = await outside(context)
    client = context.client
    headers = await scoped(context, 'subscriptions:write', 'subscriptions:delete', 'recipients:replace')
    before = await db.Sub.all().order_by('id').values()
    for foreign in (other, context.other):
        assert (await client.patch(f'/api/subscriptions/{foreign.id}', headers=headers, json={'state': 0})).status == 404
        assert (await client.delete(f'/api/subscriptions/{foreign.id}', headers=headers)).status == 404
        response = await client.post('/api/subscriptions/batch', headers=headers, json={
            'action': 'settings', 'ids': [context.sub.id, foreign.id], 'changes': {'title': 'Changed'}})
        assert response.status == 404
    for change in ({'remove_recipients': ['-1002']}, {'add_recipients': ['-1002']},
                   {'user_agent': 'Custom'}, {'proxy': 'direct'}):
        response = await client.post('/api/subscriptions/batch', headers=headers, json={
            'action': 'settings', 'ids': [context.sub.id], 'changes': {'title': 'Changed', **change}})
        assert response.status == 403
    assert await db.Sub.all().order_by('id').values() == before


@pytest.mark.parametrize('granted, missing', [
    ('subscriptions:delete', 'recipients:replace'),
    ('recipients:replace', 'subscriptions:delete'),
])
async def test_removing_recipients_in_batch_requires_both_permissions(context, granted, missing):
    headers = await scoped(context, 'subscriptions:write', granted)
    response = await context.client.post('/api/subscriptions/batch', headers=headers, json={
        'action': 'settings', 'ids': [context.sub.id],
        'changes': {'title': 'Changed', 'remove_recipients': ['-1001']}})
    assert response.status == 403
    result = await response.json()
    assert result['code'] == 'INSUFFICIENT_PERMISSION' and result['required_permission'] == missing
    assert (await db.Sub.get(id=context.sub.id)).title is None


async def test_append_replace_and_removal_apply_only_to_authorized_relations(context):
    other = await outside(context)
    path = f'/api/feeds/{context.feed.id}/recipients'
    client = context.client
    headers = await scoped(context, 'subscriptions:write')
    refused = await client.put(path, headers=headers, json={'mode': 'replace', 'targets': []})
    assert refused.status == 403 and (await refused.json())['required_permission'] == 'recipients:replace'
    assert (await client.put(path, headers=headers, json={'mode': 'append', 'targets': ['2']})).status == 200
    assert await db.Sub.filter(feed_id=context.feed.id, user_id=2).exists()
    replace = await scoped(context, 'subscriptions:write', 'recipients:replace')
    response = await client.put(path, headers=replace, json={'mode': 'replace', 'targets': ['-1001']})
    assert response.status == 200
    assert [row['target'] for row in (await response.json())['items']] == ['-1001']
    assert not await db.Sub.filter(feed_id=context.feed.id, user_id=2).exists()
    remove = await scoped(context, 'subscriptions:write', 'recipients:replace', 'subscriptions:delete')
    response = await client.post('/api/subscriptions/batch', headers=remove, json={
        'action': 'settings', 'ids': [context.sub.id], 'changes': {'remove_recipients': ['-1001']}})
    assert (await response.json())['results'][0]['ok']
    assert not await db.Sub.filter(id=context.sub.id).exists()
    assert await db.Sub.filter(id=context.other.id).exists()
    assert await db.Sub.filter(feed_id=other.feed_id).count() == 2


async def test_resuming_a_subscription_cannot_rewrite_chat_metadata(context):
    headers = await scoped(context, 'subscriptions:write')
    await db.Sub.filter(id=context.sub.id).update(state=0)
    before = await context.store.target_map([-1001])
    path = f'/api/subscriptions/{context.sub.id}'
    context.gateway.denied = True
    assert (await context.client.patch(path, headers=headers, json={'state': 1})).status == 409
    assert (await db.Sub.get(id=context.sub.id)).state == 0
    context.gateway.denied = False
    assert (await context.client.patch(path, headers=headers, json={'state': 1})).status == 200
    assert await context.store.target_map([-1001]) == before
