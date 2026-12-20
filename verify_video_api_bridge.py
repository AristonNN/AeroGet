"""Only loopback HTTP: check HLS API authorization, receipt and routing."""
from http.client import HTTPConnection
import json
import unittest
from myidm.core.local_api import LocalApiServer

TOKEN = "no-real-token-aeroget-test"
ORIGIN = "chrome-extension://"+"a"*32
URL = "https://example.test/sample.m3u8"

class TestVideoAPI(unittest.TestCase):
    def setUp(self):
        self.calls, self.files = [], []
        self.server = LocalApiServer(TOKEN,0,self.file,on_video=self.video)
        self.server.start()
        self.addCleanup(self.server.stop)
    def file(self,payload):
        self.files.append(payload)
        return {"ok":True}
    def video(self,url,request_id):
        self.calls.append((url,request_id))
        if url.endswith("/busy.m3u8"): return 409, {"error":"video-busy"}
        return 202, {"accepted":True}
    def request(self,path,body=None,origin=ORIGIN,token=TOKEN):
        conn=HTTPConnection("127.0.0.1",self.server.port,timeout=4)
        try:
            headers={"X-AeroGet-Token":token}
            if origin is not None:headers["Origin"]=origin
            if body is not None: headers["Content-Type"]="application/json"
            conn.request("GET" if body is None else "POST",path,
                         None if body is None else json.dumps(body),headers)
            resp=conn.getresponse()
            return resp.status,json.loads(resp.read())
        finally:conn.close()
    def test_legacy_routes_and_capability_are_independent(self):
        self.assertEqual(self.request("/ping")[1]["capabilities"],["hls-download-v1","clear-video-mp4-v1"])
        self.assertEqual(self.request("/add",{"url":"https://example.test/file.zip"})[0],200)
        self.assertEqual(len(self.files),1)
        self.server.on_video=None
        self.assertEqual(self.request("/ping")[1]["capabilities"],[])
        self.assertEqual(self.request("/video/add",{"url":URL})[0],404)
        self.assertFalse(self.calls)
    def test_access_requires_origin_token_authorization_and_clean_url(self):
        body={"url":URL,"request_id":"a"*32,"authorized":True}
        self.assertEqual(self.request("/video/add",body,token="wrong")[0],401)
        for origin in ("https://example.test","chrome-extension://short",None):
            self.assertEqual(self.request("/video/add",body,origin=origin)[0],403)
        self.assertEqual(self.request("/video/add",{**body,"authorized":False})[0],403)
        for url in ("file:///x.m3u8",URL+"?token=secret",URL+"#fragment","https://u:p@example.test/a.m3u8","https://example.test/a.webm","https://example.test/a.mp4?token=test"):
            self.assertEqual(self.request("/video/add",{**body,"url":url})[0],400)
        for field in ("cookie","referer","authorization","page_url","user_agent","_operation"):
            self.assertEqual(self.request("/video/add",{**body,field:"must-not-forward"})[0],400)
        self.assertFalse(self.calls)
        self.assertFalse(self.files)
    def test_direct_mp4_routes_only_to_the_video_handler(self):
        url = "https://example.test/a.mp4"
        body={"url":url,"request_id":"c"*32,"authorized":True}
        self.assertEqual(self.request("/video/add",body)[0],202)
        self.assertEqual(self.calls,[(url,"c"*32)])
        self.assertFalse(self.files)
    def test_success_retry_conflict_and_queue_failures(self):
        body={"url":URL,"request_id":"a"*32,"authorized":True}
        status,first=self.request("/video/add",body)
        self.assertEqual(status,202)
        self.assertEqual(first,{"ok":True,"accepted":True,"duplicate":False,"request_id":"a"*32})
        status,retry=self.request("/video/add",body)
        self.assertEqual(status,202)
        self.assertTrue(retry["duplicate"])
        self.assertEqual(self.request("/video/add",{**body,"url":"https://example.test/other.m3u8"})[0],409)
        self.assertEqual(self.calls,[(URL,"a"*32)])
        status,refused=self.request("/video/add",{**body,"url":"https://example.test/busy.m3u8","request_id":"b"*32})
        self.assertEqual(status,409)
        self.assertFalse(refused["ok"])
        self.assertFalse(self.files)

if __name__=="__main__":
    unittest.main(verbosity=2)

