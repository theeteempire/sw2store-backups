import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from urllib.error import HTTPError
from urllib.request import Request
from scripts import archive_nros as a

PAYLOAD = b"demo-nro"
SHA = hashlib.sha256(PAYLOAD).hexdigest()
ITEM = {"name":"demo", "version":"1", "asset":"demo.nro", "sha256":SHA,
        "download_url":"https://example.test/demo.nro", "icon":"https://example.test/icon.png", "stars":42}
CAT = {"schema_version":1,"count":1,"packages":[ITEM]}
NAME = a.asset_name(ITEM)

def response(content):
    result = Mock()
    result.__enter__ = Mock(return_value=result)
    result.__exit__ = Mock(return_value=False)
    result.headers = {"Content-Length":str(len(content))}
    result.read = io.BytesIO(content).read
    return result

def err(code):
    return HTTPError("https://example.test", code, "test", {}, None)

class ArchiveTests(unittest.TestCase):
    def test_recovers_503(self):
        with patch.object(a.urllib.request, "urlopen", side_effect=[err(503), response(PAYLOAD)]) as fetch, patch.object(a.time,"sleep") as sleep:
            self.assertEqual(a.read_retry(Request("https://example.test")),PAYLOAD)
            self.assertEqual(fetch.call_count,2)
            sleep.assert_called_once()

    def test_non_transient_not_retried(self):
        with patch.object(a.urllib.request,"urlopen",side_effect=err(404)) as fetch:
            with self.assertRaises(HTTPError): a.read_retry(Request("https://example.test"))
            fetch.assert_called_once()

    def test_fallback(self):
        with patch.object(a,"CATALOG_URL",a.DEFAULT_CATALOG), patch.object(a,"read_retry",side_effect=[err(503),json.dumps(CAT).encode()]) as read:
            self.assertEqual(a.load_catalog(),(CAT,True))
            self.assertEqual(read.call_args.args[0].full_url,a.CATALOG_API)

    def test_cache_fail_closed(self):
        with tempfile.TemporaryDirectory() as d, patch.object(a,"CACHE",Path(d)/"cache.json"), patch.object(a,"CATALOG_URL",a.DEFAULT_CATALOG), patch.object(a,"read_retry",side_effect=err(503)), patch.object(a,"TOKEN","fake"), patch.object(a,"REPO","owner/repo"), patch.object(a,"ensure_release") as release:
            a.write_json(a.CACHE,{"source":a.CATALOG_URL,"sha256":a.catalog_hash(CAT),"catalog":CAT,"fetched_at":"test"})
            self.assertEqual(a.load_catalog(),(CAT,False))
            self.assertEqual(a.main(),1)
            release.assert_not_called()
            a.write_json(a.CACHE,{"source":a.CATALOG_URL,"sha256":"bad","catalog":CAT,"fetched_at":"test"})
            with self.assertRaises(RuntimeError): a.load_catalog()

    def test_invalid_catalogs(self):
        for bad in [{"schema_version":1,"count":0,"packages":[]}, {"schema_version":1,"count":2,"packages":[ITEM,ITEM]}, {"schema_version":1,"count":1,"packages":[dict(ITEM,sha256="bad")]}]:
            with self.assertRaises(ValueError): a.validate_catalog(bad)

    def test_existing_asset(self):
        asset={"state":"uploaded","size":len(PAYLOAD),"browser_download_url":"https://example.test/backup"}
        self.assertTrue(a.verified_asset(dict(asset,digest="sha256:"+SHA),SHA))
        self.assertFalse(a.verified_asset(dict(asset,digest="sha256:"+"0"*64),SHA))
        with patch.object(a,"download",return_value=(b"x"*len(PAYLOAD),len(PAYLOAD))):
            self.assertFalse(a.verified_asset(asset,SHA))
        with patch.object(a,"download",return_value=(PAYLOAD,len(PAYLOAD))):
            self.assertTrue(a.verified_asset(asset,SHA))

    def test_size_cap(self):
        with patch.object(a.urllib.request,"urlopen",return_value=response(PAYLOAD)):
            with self.assertRaises(ValueError): a.read_retry(Request("https://example.test"),limit=2)

    def test_prune_protects_current_and_previous(self):
        assets=[{"name":"demo__"+str(i)+"__demo.nro","created_at":str(i),"size":1} for i in range(1,5)]
        with patch.object(a,"KEEP_VERSIONS",2),patch.object(a,"delete_asset") as delete:
            removed=a.prune(assets,{assets[0]["name"]})
            self.assertEqual(removed,[assets[1]])
            delete.assert_called_once_with(assets[1])

    def test_partial_run_no_prune_or_bad_mirror(self):
        bad={"name":NAME,"state":"uploaded","digest":"sha256:"+"0"*64,"size":len(PAYLOAD),"browser_download_url":"https://example.test/backup"}
        with tempfile.TemporaryDirectory() as d, patch.object(a,"MANIFEST",Path(d)/"manifest.json"),patch.object(a,"MIRROR",Path(d)/"catalog.json"),patch.object(a,"CACHE",Path(d)/"cache.json"),patch.object(a,"TOKEN","fake"),patch.object(a,"REPO","owner/repo"),patch.object(a,"load_catalog",return_value=(CAT,True)),patch.object(a,"ensure_release",return_value={"id":1}),patch.object(a,"paged",return_value=[bad]),patch.object(a,"prune") as prune,patch.object(a,"upload") as upload:
            self.assertEqual(a.main(),0)
            prune.assert_not_called()
            upload.assert_not_called()
            self.assertEqual(json.loads(a.MIRROR.read_text())["packages"],[])
            self.assertTrue(json.loads(a.MANIFEST.read_text())["failures"])

    def test_verified_mirror_preserves_metadata(self):
        good={"name":NAME,"state":"uploaded","digest":"sha256:"+SHA,"size":len(PAYLOAD),"browser_download_url":"https://example.test/backup"}
        with tempfile.TemporaryDirectory() as d, patch.object(a,"MANIFEST",Path(d)/"manifest.json"),patch.object(a,"MIRROR",Path(d)/"catalog.json"),patch.object(a,"CACHE",Path(d)/"cache.json"),patch.object(a,"TOKEN","fake"),patch.object(a,"REPO","owner/repo"),patch.object(a,"load_catalog",return_value=(CAT,True)),patch.object(a,"ensure_release",return_value={"id":1}),patch.object(a,"paged",return_value=[good]),patch.object(a,"prune",return_value=[]):
            self.assertEqual(a.main(),0)
            mirrored=json.loads(a.MIRROR.read_text())["packages"][0]
            self.assertEqual(mirrored["stars"],42)
            self.assertEqual(mirrored["icon"],ITEM["icon"])
            self.assertEqual(mirrored["download_url"],good["browser_download_url"])
            self.assertEqual(mirrored["sha256"],SHA)

if __name__=="__main__": unittest.main()
