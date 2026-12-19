"""Tests for the ghost_domains wpull plugin. Run with: python3 -m unittest discover -s tests

wpull is stubbed, so these run without it installed."""

import importlib.util
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit

PLUGIN_PATH = Path(__file__).resolve().parent.parent / 'ghost_domains.py'
SOURCE = 'https://ghost.example.com'


def wpull_url_to_dir_parts(url, include_protocol=False, include_hostname=False, alt_char=False):
    """The directory handling of wpull 5.0.3, including its mistake with queries"""
    parts = [urlsplit(url).hostname] if include_hostname else []
    parts.extend(part for part in urlsplit(url).path.split('/') if part)
    if not url.endswith('/') and parts:
        parts.pop()
    return parts


def load_plugin_module(production_domain='https://example.com', alt_domains=''):
    """Load ghost_domains.py with stubbed wpull modules and the given domain configuration"""
    def module(name, **attrs):
        stub = types.ModuleType(name)
        stub.__dict__.update(attrs)
        return stub

    def passthrough_decorator(*_args):
        return lambda func: func

    wpull_path = module('wpull.path', url_to_dir_parts=wpull_url_to_dir_parts)
    stubs = {
        'wpull': module('wpull', url=mock.Mock(), pipeline=mock.Mock(), path=wpull_path),
        'wpull.path': wpull_path,
        'wpull.application': module('wpull.application'),
        'wpull.application.hook': module('wpull.application.hook', Actions=mock.Mock()),
        'wpull.application.plugin': module(
            'wpull.application.plugin', WpullPlugin=object, PluginFunctions=mock.Mock(),
            hook=passthrough_decorator, event=passthrough_decorator),
        'wpull.protocol': module('wpull.protocol'),
        'wpull.protocol.abstract': module('wpull.protocol.abstract'),
        'wpull.protocol.abstract.request': module('wpull.protocol.abstract.request', BaseResponse=object),
        'wpull.pipeline': module('wpull.pipeline'),
        'wpull.pipeline.session': module('wpull.pipeline.session', ItemSession=object),
    }
    env = {'SOURCE_DOMAIN': SOURCE, 'PRODUCTION_DOMAIN': production_domain, 'ALT_DOMAINS': alt_domains, 'FETCH_DOMAIN': ''}
    spec = importlib.util.spec_from_file_location('ghost_domains', PLUGIN_PATH)
    plugin_module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, stubs), mock.patch.dict(os.environ, env):
        spec.loader.exec_module(plugin_module)
    return plugin_module


class FakeBody:
    """Mirrors the parts of wpull's Body that the plugin uses"""

    def __init__(self, file):
        self.file = file
        self._content_data = None

    def content(self):
        if not self._content_data:
            offset = self.file.tell()
            self.file.seek(0)
            self._content_data = self.file.read()
            self.file.seek(offset)
        return self._content_data


class RewriteSavedFileTest(unittest.TestCase):
    def rewrite(self, original, content_type, production_domain='https://example.com'):
        """Run the response hook on a saved file, returning the bytes on disk and the in-memory content"""
        plugin = load_plugin_module(production_domain).GhostDomainsPlugin()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'saved'
            with open(path, 'wb+') as file:
                file.write(original)  # leaves the offset at the end, as a download does
                body = FakeBody(file)
                plugin.handle_response_transformation(types.SimpleNamespace(
                    request=types.SimpleNamespace(url=f'{SOURCE}/'),
                    response=types.SimpleNamespace(body=body, fields={'content-type': content_type})))
            return path.read_bytes(), body.content()

    def check(self, original, expected, content_type, **kwargs):
        saved, content = self.rewrite(original, content_type, **kwargs)
        self.assertEqual(saved, expected)
        self.assertEqual(content, expected)

    def test_shorter_html(self):
        template = ('<html><body><img srcset="{0}/a.png 300w, {0}/b.png 600w">'
                    '<script src="/assets/built/source.js"></script></body></html>\n')
        self.check(template.format(SOURCE).encode(), template.format('').encode(), 'text/html; charset=utf-8')

    def test_shorter_css(self):
        self.check(f'a {{ background: url({SOURCE}/a.png) }}'.encode(),
                   b'a { background: url(/a.png) }', 'text/css')

    def test_shorter_javascript(self):
        self.check(f'const a = "{SOURCE}/a";'.encode(), b'const a = "/a";', 'application/javascript')

    def test_shorter_xml(self):
        template = '<urlset><url><loc>{0}/a/</loc></url><url><loc>{0}/b/</loc></url></urlset>'
        self.check(template.format(SOURCE).encode(), template.format('https://example.com').encode(), 'text/xml')

    def test_longer_xml(self):
        production = 'https://much-longer-name.example.com'
        template = '<urlset><url><loc>{0}/a/</loc></url></urlset>'
        self.check(template.format(SOURCE).encode(), template.format(production).encode(), 'text/xml',
                   production_domain=production)

    def test_unchanged_content_is_left_alone(self):
        original = b'<html><body>No links</body></html>'
        self.check(original, original, 'text/html')


class HtmlTransformTest(unittest.TestCase):
    def transform(self, html, **kwargs):
        return load_plugin_module(**kwargs).GhostDomainsPlugin()._transform_html_content(html)

    def test_absolute_url_tags_use_production(self):
        for template in (
            '<link rel="canonical" href="{}/about/">',
            '<link href="{}/about/" rel="canonical">',
            '<link rel="canonical" href="{}">',
            '<link rel="alternate" type="application/rss+xml" title="It\'s a feed" href="{}/rss/">',
            '<meta property="og:url" content="{}/about/">',
            '<meta property="og:image" content="{}/content/images/a.png">',
            '<meta name="twitter:image" content="{}/content/images/a.png">',
            '<meta property="og:description" content="It\'s at {}. Go there">',
        ):
            for source in (SOURCE, 'http://ghost.example.com', '//ghost.example.com'):
                with self.subTest(template=template, source=source):
                    self.assertEqual(self.transform(template.format(source)), template.format('https://example.com'))

    def test_every_json_ld_url_is_replaced(self):
        template = ('<script type="application/ld+json">\n{{"url": "{0}/a/",\n "logo": {{"url": "{0}/b.png"}},\n'
                    ' "mainEntityOfPage": "{0}/a/"}}\n</script>')
        self.assertEqual(self.transform(template.format(SOURCE)), template.format('https://example.com'))

    def test_alt_domain(self):
        self.assertEqual(
            self.transform('<link rel="canonical" href="https://old.example.org/a/">', alt_domains='https://old.example.org'),
            '<link rel="canonical" href="https://example.com/a/">')

    def test_other_content_is_left_alone(self):
        for html in (
            f'<a href="{SOURCE}/about/">About</a>',
            f'<script>const a = "{SOURCE}/a";</script>',
            '<link rel="canonical" href="https://ghost.example.com.au/a/">',
            '<link rel="canonical" href="https://other.example.net/a/">',
            f'<link rel="canonical" href="https://other.example.net/a/"><a href="{SOURCE}/b/">b</a>',
        ):
            with self.subTest(html=html):
                self.assertEqual(self.transform(html), html)


class DirectoryPartsTest(unittest.TestCase):
    def test_query_does_not_change_the_directory(self):
        url_to_dir_parts = load_plugin_module().url_to_dir_parts
        for url, expected in (
            ('/privacy/', ['privacy']),
            ('/privacy/?ref=x', ['privacy']),
            ('/tag/news/?ref=x', ['tag', 'news']),
            ('/?ref=x', []),
            ('/privacy?ref=x', []),
            ('/assets/built/screen.css?v=1', ['assets', 'built']),
            ('/assets/built/screen.css?from=/a/', ['assets', 'built']),
        ):
            with self.subTest(url=url):
                self.assertEqual(url_to_dir_parts(SOURCE + url), expected)

    def test_other_arguments_are_passed_on(self):
        self.assertEqual(load_plugin_module().url_to_dir_parts(f'{SOURCE}/a/?ref=x', include_hostname=True),
                         ['ghost.example.com', 'a'])


if __name__ == '__main__':
    unittest.main()
