"""publish_r2's listings through a REAL boto3 client, answered in memory (SeaWise D-449; the re-check reader's S-1).

The main workflow's three R2 publishes list the bucket folder by folder (`remote_files` with `Delimiter="/"`). This is the
one part of the far tier's change on the live main path, and the in-memory FakeBucket of test_publish_r2 is only as good as
its own reading of S3's rules. Here botocore itself builds every ListObjectsV2 request, parses every answer and pages
through them; the answers come from `S3Lists`, which follows AWS's rules for ListObjectsV2: keys in binary order, a key
with the delimiter past the prefix rolled up into one CommonPrefix counted once toward the page, entries interleaved in
order, an empty Contents or CommonPrefixes left out of the XML, `encoding-type=url` honoured.

No network: each request is answered in botocore's `before-send` hook, before it would be sent, to
`https://example.invalid` with dummy keys. Skipped where boto3 is not installed (it is in the R2 jobs and forecast-far.yml;
this module runs in forecast-far.yml's test step, not on the measured radar's path).
"""
import hashlib
import unittest
import urllib.parse
from xml.sax.saxutils import escape

try:
    import boto3
    from botocore.awsrequest import AWSResponse
    from botocore.config import Config
except ImportError:  # pragma: no cover - the R2 jobs and forecast-far.yml install it
    boto3 = None

import publish_r2 as p


class Body:
    def __init__(self, data):
        self.data = data

    def stream(self, **_):
        yield self.data


class S3Lists:
    """ListObjectsV2 over a dict of keys, as S3 answers it; `repeat_folder` re-sends a page's last folder at the top of
    the next page, as R2 did before its 2022-07-01 fix."""

    def __init__(self, keys, page_size=1000, repeat_folder=False):
        self.keys = sorted(keys, key=lambda k: k.encode())
        self.page_size = page_size
        self.repeat_folder = repeat_folder
        self.asked = []                                   # (prefix, delimiter, continuation token) of every request

    def page(self, prefix, delimiter, token, encode):
        entries = []
        for key in (k for k in self.keys if k.startswith(prefix)):
            rest = key[len(prefix):]
            if delimiter and delimiter in rest:
                folder = prefix + rest[:rest.index(delimiter) + len(delimiter)]
                if not entries or entries[-1] != ("P", folder):
                    entries.append(("P", folder))
            else:
                entries.append(("K", key))
        start = int(token) if token else 0
        chunk = entries[start:start + self.page_size]
        more = start + self.page_size < len(entries)
        if self.repeat_folder and start and entries[start - 1][0] == "P":
            chunk = [entries[start - 1]] + chunk
        quote = (lambda s: urllib.parse.quote(s, safe="")) if encode else escape
        xml = ['<?xml version="1.0" encoding="UTF-8"?><ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">',
               f"<Name>b</Name><Prefix>{quote(prefix)}</Prefix><KeyCount>{len(chunk)}</KeyCount>",
               f"<MaxKeys>{self.page_size}</MaxKeys><IsTruncated>{'true' if more else 'false'}</IsTruncated>"]
        if delimiter:
            xml.append(f"<Delimiter>{quote(delimiter)}</Delimiter>")
        if more:
            xml.append(f"<NextContinuationToken>{start + self.page_size}</NextContinuationToken>")
        if encode:
            xml.append("<EncodingType>url</EncodingType>")
        for kind, value in chunk:
            if kind == "K":
                etag = hashlib.md5(value.encode()).hexdigest()
                xml.append(f"<Contents><Key>{quote(value)}</Key><ETag>&quot;{etag}&quot;</ETag><Size>1</Size></Contents>")
            else:
                xml.append(f"<CommonPrefixes><Prefix>{quote(value)}</Prefix></CommonPrefixes>")
        xml.append("</ListBucketResult>")
        return "".join(xml).encode()

    def client(self):
        client = boto3.client("s3", endpoint_url="https://example.invalid", aws_access_key_id="test",
                              aws_secret_access_key="test", region_name="auto",
                              config=Config(retries={"total_max_attempts": 1, "mode": "standard"}))

        def answer(request, **_):
            query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(request.url).query, keep_blank_values=True))
            if request.method != "GET" or query.get("list-type") != "2":
                raise AssertionError(f"only listings are expected here: {request.method} {request.url}")
            self.asked.append((query.get("prefix", ""), query.get("delimiter"), query.get("continuation-token")))
            body = self.page(query.get("prefix", ""), query.get("delimiter"), query.get("continuation-token"),
                             query.get("encoding-type") == "url")
            return AWSResponse(request.url, 200, {"Content-Type": "application/xml"}, Body(body))

        client.meta.events.register("before-send.s3.ListObjectsV2", answer)
        return client


# A bucket shaped like the live one, small: root forecast frames, the main folders, the regional and far tiers, and the
# odd keys S3 allows (a leading, doubled or trailing slash, a root key named like a folder, characters that need encoding).
KEYS = (["manifest.json"] + [f"a-refc-{m:04d}-20261204T1300Z.png" for m in range(15, 540, 15)]
        + [f"observed/n-20261204T{h:02d}00Z-r1.png" for h in range(12)] + ["observed/manifest.json"]
        + ["nowcast/manifest.json", "nowcast/n-0010.png", "wind/manifest.json", "wind/w-0060.png",
           "cloud/manifest.json", "cloud/c-0060.png", "lightning/index.json", "lightning/a.json"]
        + [f"forecast-regional/r-{i}.png" for i in range(9)] + ["forecast-regional/manifest.json"]
        + [f"forecast-far/{d}x-{i}.png" for d in ("", "regional/", "wind/", "cloud/") for i in range(5)]
        + ["forecast-far", "forecasting.png", "/lead.json", "a//b", "x/", "sp ace/é+%41.png"])
IGNORES = ((), ("forecast-regional/",), ("forecast-regional/", "forecast-far/"), ("forecast-far/wind/",),
           ("forecast",), ("/",), ("x/",), ("",))


@unittest.skipUnless(boto3, "boto3 is not installed here")
class RealClientListingTests(unittest.TestCase):

    def test_folder_by_folder_answers_as_the_full_listing_at_every_page_size(self):
        for size in (1, 2, 3, 7, 1000):
            lists = S3Lists(KEYS, page_size=size)
            client = lists.client()
            for ignore in IGNORES:
                self.assertEqual(p.remote_files(client, "b", "", ignore), p.listed(client, "b", "", ignore),
                                 (size, ignore))
            self.assertEqual(p.remote_files(client, "b", "forecast-far/", ()),
                             p.listed(client, "b", "forecast-far/", ()), size)

    def test_the_ignored_tiers_are_never_asked_for(self):
        lists = S3Lists(KEYS, page_size=3)
        got = p.remote_files(lists.client(), "b", "", ("forecast-regional/", "forecast-far/"))
        self.assertFalse([k for k in got if k.startswith(("forecast-regional/", "forecast-far/"))])
        self.assertIn("forecast-far", got, "a root key that only shares the name stays")
        self.assertFalse([pre for pre, _, _ in lists.asked if pre.startswith(("forecast-regional/", "forecast-far/"))])
        self.assertIn(("", "/", None), lists.asked)

    def test_an_empty_bucket_and_pages_with_only_keys_or_only_folders(self):
        for keys in ([], ["only.json"], ["f/g"], [f"k{i}.png" for i in range(5)] + ["z/1", "z/2"]):
            client = S3Lists(keys, page_size=2).client()
            self.assertEqual(p.remote_files(client, "b", "", ("forecast-far/",)),
                             p.listed(client, "b", "", ("forecast-far/",)), keys)

    def test_a_folder_repeated_across_pages_is_listed_once(self):
        lists = S3Lists(KEYS, page_size=2, repeat_folder=True)
        client = lists.client()
        got = p.remote_files(client, "b", "", ("forecast-far/",))
        self.assertEqual(got, p.listed(S3Lists(KEYS).client(), "b", "", ("forecast-far/",)))
        started = [pre for pre, delimiter, token in lists.asked if pre and delimiter is None and token is None]
        self.assertTrue(started)
        self.assertEqual(len(started), len(set(started)), "each folder's listing started once")


if __name__ == "__main__":
    unittest.main()
