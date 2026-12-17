import asyncio
import os
import sys
import tempfile

import feedparser
import pytest

if 'src.env' not in sys.modules:
    _CONFIG = tempfile.TemporaryDirectory(prefix='rsstt-parsing-tests-')
    os.environ.update(TOKEN='test', MANAGER='1', MULTIPROCESSING='0')
    _argv = sys.argv
    sys.argv = [sys.argv[0], '-c', _CONFIG.name]
    import src.env  # noqa: F401,E402
    sys.argv = _argv

from src import env  # noqa: E402
from src.parsing.post import get_post_from_entry  # noqa: E402
from src.parsing.post_formatter import (  # noqa: E402
    COMPLETELY_DISABLE,
    FEED_TITLE_AND_LINK,
    FEED_TITLE_AND_LINK_AS_POST_TITLE,
    FLOWERSS,
    NO_FEED_TITLE_BUT_TEXT_LINK,
    PostFormatter,
)
from src.parsing.utils import parse_entry  # noqa: E402


@pytest.fixture(autouse=True)
async def bind_event_loop(monkeypatch):
    monkeypatch.setattr(env, 'loop', asyncio.get_running_loop())


async def test_parse_entry_extracts_source_title_rss_and_atom():
    rss = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Bundle Feed</title><link>https://example.com/</link><description>d</description>
<item>
  <title>Post One</title>
  <link>https://example.com/post/1</link>
  <guid isPermaLink="false">id-1</guid>
  <description>Hello world</description>
  <source url="https://source.example.com/">&lt;b&gt;Dept&lt;/b&gt;-News &amp; Updates</source>
  <category>Dept-News</category>
</item>
</channel></rss>"""
    atom = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <id>urn:example:bundle:1</id><title>Bundle Feed</title><updated>2026-01-01T00:00:00Z</updated>
  <entry>
    <id>urn:example:item:1</id><title>Post One</title>
    <link rel="alternate" type="text/html" href="https://example.com/post/1"/>
    <updated>2026-01-01T00:00:00Z</updated>
    <content type="html">Hello world</content>
    <source><id>urn:example:feed:1</id><title type="text">Source-A</title><link rel="alternate" href="https://source.example.com/"/></source>
    <category term="Source-A"/>
  </entry>
</feed>"""
    plain = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Normal</title><link>https://example.com/</link><description>d</description>
<item><title>Post Two</title><link>https://example.com/post/2</link><description>Body</description><source url="https://source.example.com/">   </source></item>
</channel></rss>"""

    rss_parsed = await parse_entry(feedparser.parse(rss).entries[0], 'https://example.com/bundle.xml')
    assert rss_parsed.source_title == 'Dept-News & Updates'

    atom_parsed = await parse_entry(feedparser.parse(atom).entries[0], 'https://example.com/bundle.atom')
    assert atom_parsed.source_title == 'Source-A'

    blank_parsed = await parse_entry(feedparser.parse(plain).entries[0], 'https://example.com/rss.xml')
    assert blank_parsed.source_title is None


async def test_post_formatter_prefers_source_title_and_respects_display_via():
    fmt = PostFormatter(
        html='<p>Summary</p>',
        title='Article Title',
        feed_title='Bundle Feed',
        link='https://example.com/post/1',
        source_title='Source-A',
    )

    default_res = await fmt.get_formatted_post(sub_title='Custom Bundle Title', display_via=FEED_TITLE_AND_LINK, display_entry_tags=-1)
    assert default_res is not None
    html_default, _, _ = default_res
    assert 'via <a href="https://example.com/post/1">Source-A</a>' in html_default
    assert '#' not in html_default
    assert 'Bundle Feed' not in html_default

    no_via_res = await fmt.get_formatted_post(display_via=COMPLETELY_DISABLE)
    assert no_via_res is not None
    assert 'via' not in no_via_res[0] and 'Source-A' not in no_via_res[0]

    text_link_res = await fmt.get_formatted_post(display_via=NO_FEED_TITLE_BUT_TEXT_LINK)
    assert text_link_res is not None
    assert '<a href="https://example.com/post/1">source</a>' in text_link_res[0]
    assert 'Source-A' not in text_link_res[0]

    title_link_res = await fmt.get_formatted_post(display_via=FEED_TITLE_AND_LINK_AS_POST_TITLE)
    assert title_link_res is not None
    assert '<a href="https://example.com/post/1">Article Title</a>' in title_link_res[0]
    assert '\n\nvia Source-A' in title_link_res[0]

    flowerss_res = await fmt.get_formatted_post(style=FLOWERSS, display_via=FEED_TITLE_AND_LINK)
    assert flowerss_res is not None
    assert flowerss_res[0].startswith('<b>Source-A</b>\n')

    fallback_fmt = PostFormatter(
        html='<p>Summary</p>',
        title='Article Title',
        feed_title='Original Feed',
        link='https://example.com/post/2',
    )
    fallback_default = await fallback_fmt.get_formatted_post()
    assert fallback_default is not None
    assert 'via <a href="https://example.com/post/2">Original Feed</a>' in fallback_default[0]

    fallback_custom = await fallback_fmt.get_formatted_post(sub_title='Custom Sub')
    assert fallback_custom is not None
    assert 'via <a href="https://example.com/post/2">Custom Sub</a>' in fallback_custom[0]


async def test_bundle_xml_end_to_end_formats_via_source_without_tags():
    rss = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Policy Bundle</title><link>https://example.com/</link><description>d</description>
<item>
  <title>Notice 2026</title>
  <link>https://dept.example.com/notices/1</link>
  <guid isPermaLink="false">notice-1</guid>
  <description>Full text summary</description>
  <source url="https://dept.example.com/">Commission-News</source>
  <category>Commission-News</category>
</item>
</channel></rss>"""
    atom = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <id>urn:example:bundle:2</id><title>Policy Bundle</title><updated>2026-01-01T00:00:00Z</updated>
  <entry>
    <id>urn:example:item:2</id><title>Notice Atom</title>
    <link rel="alternate" type="text/html" href="https://dept.example.com/notices/2"/>
    <updated>2026-01-01T00:00:00Z</updated>
    <content type="html">Atom summary</content>
    <source><id>urn:example:feed:2</id><title type="text">Commission-Updates</title><link rel="alternate" href="https://dept.example.com/"/></source>
    <category term="Commission-Updates"/>
  </entry>
</feed>"""

    rss_doc = feedparser.parse(rss)
    post_rss = await get_post_from_entry(rss_doc.entries[0], rss_doc.feed.title, 'https://example.com/bundle.xml')
    out_rss = await post_rss.post_formatter.get_formatted_post(display_entry_tags=-1)
    assert out_rss is not None
    assert out_rss[0].endswith('via <a href="https://dept.example.com/notices/1">Commission-News</a>')
    assert '#' not in out_rss[0]

    atom_doc = feedparser.parse(atom)
    post_atom = await get_post_from_entry(atom_doc.entries[0], atom_doc.feed.title, 'https://example.com/bundle.atom')
    out_atom = await post_atom.post_formatter.get_formatted_post(display_entry_tags=-1)
    assert out_atom is not None
    assert out_atom[0].endswith('via <a href="https://dept.example.com/notices/2">Commission-Updates</a>')
    assert '#' not in out_atom[0]
