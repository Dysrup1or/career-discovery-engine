"""Validate Greenhouse public job-board snapshots without executing content."""
from html.parser import HTMLParser
from urllib.parse import urlsplit


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'):
            self.hidden += 1
        elif tag in ('p', 'br', 'li', 'div'):
            self.parts.append(' ')

    def handle_endtag(self, tag):
        if tag in ('script', 'style') and self.hidden:
            self.hidden -= 1
        elif tag in ('p', 'li', 'div'):
            self.parts.append(' ')

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def normalize_snapshot(payload):
    """Reject malformed or incomplete feeds before any reconciliation."""
    if not isinstance(payload, dict) or not isinstance(payload.get('meta'), dict) or not isinstance(payload.get('jobs'), list):
        raise ValueError('invalid response schema')
    total = payload['meta'].get('total')
    jobs = payload['jobs']
    if type(total) is not int or total != len(jobs):
        raise ValueError('snapshot count mismatch')
    result, seen = [], set()
    for job in jobs:
        if not isinstance(job, dict) or type(job.get('id')) is not int or job['id'] <= 0:
            raise ValueError('invalid posting id')
        key = str(job['id'])
        title, url, content, location = (job.get('title'), job.get('absolute_url'), job.get('content'), job.get('location'))
        if key in seen or not isinstance(title, str) or not title.strip() or len(title) > 1000 or not isinstance(content, str) or len(content) > 1000000 or not isinstance(location, dict) or not isinstance(location.get('name'), str):
            raise ValueError('invalid or duplicate posting')
        if not isinstance(url, str) or len(url) > 2048:
            raise ValueError('invalid posting URL')
        try:
            parsed = urlsplit(url)
            port = parsed.port
        except ValueError as exc:
            raise ValueError('invalid posting URL') from exc
        if parsed.scheme != 'https' or parsed.hostname not in ('boards.greenhouse.io', 'job-boards.greenhouse.io') or parsed.username or parsed.password or port not in (None, 443):
            raise ValueError('unexpected posting URL host')
        parser = _Text()
        parser.feed(content)
        result.append({'external_id': key, 'title': title.strip(), 'url': url,
                       'description': ' '.join(''.join(parser.parts).split()), 'location': location['name']})
        seen.add(key)
    return result
