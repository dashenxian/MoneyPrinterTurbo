"""Unit tests for the AiToEarn publisher adapter."""

import json
import os
import tempfile
import types
import unittest
import sys


# Allow running tests even in minimal Python environments where optional
# MoneyPrinterTurbo runtime dependencies (loguru, toml, requests) may not be installed.
def _install_minimal_stubs_if_needed():
    if "loguru" not in sys.modules:
        class _DummyLogger:
            def info(self, *a, **kw): pass
            def warning(self, *a, **kw): pass
            def error(self, *a, **kw): pass
            def debug(self, *a, **kw): pass

        mod = types.ModuleType("loguru")
        mod.logger = _DummyLogger()
        sys.modules["loguru"] = mod

    if "requests" not in sys.modules:
        mod = types.ModuleType("requests")

        class RequestException(Exception):
            pass

        class Session:
            pass

        mod.RequestException = RequestException
        mod.Session = Session
        sys.modules["requests"] = mod

    if "app.config" not in sys.modules:
        cfg_pkg = types.ModuleType("app.config")
        cfg_mod = types.ModuleType("app.config.config")
        cfg_mod.app = {}
        cfg_pkg.config = cfg_mod
        sys.modules["app.config"] = cfg_pkg
        sys.modules["app.config.config"] = cfg_mod


_install_minimal_stubs_if_needed()

from app.services.publisher.aitoearn import (  # noqa: E402
    AiToEarnPublisher,
    clean_topics,
    format_body_with_topics,
    infer_region_for_platform,
    normalize_platform,
)
from app.services.publisher.base import PublisherError  # noqa: E402


class _FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        if payload is not None:
            raw = json.dumps(payload).encode("utf-8")
            self.content = raw
            self.text = raw.decode("utf-8")
        else:
            self.content = text.encode("utf-8")
            self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


class _FakeSession:
    def __init__(self):
        self.calls = []
        self.put_calls = []
        self.fail_on_path = None

    def request(self, method, url, headers=None, params=None, json=None, timeout=None):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers or {}),
                "params": params,
                "json": json,
            }
        )
        if self.fail_on_path and self.fail_on_path in url:
            return _FakeResponse(200, {"code": 40101, "message": "Invalid API Key", "data": None})

        region = "cn" if "aitoearn.cn" in url else "global"
        if url.endswith("/assets/uploadSign"):
            fname = (json or {}).get("filename", "file.bin")
            asset_id = f"asset-{region}-{fname}"
            return _FakeResponse(
                200,
                {
                    "code": 0,
                    "message": "ok",
                    "data": {
                        "id": asset_id,
                        "path": f"uploads/{fname}",
                        "url": f"https://cdn.{region}.example.com/uploads/{fname}",
                        "uploadUrl": f"https://r2.{region}.example.com/put/{fname}",
                    },
                },
            )
        if "/assets/" in url and url.endswith("/confirm"):
            return _FakeResponse(200, {"code": 0, "message": "ok", "data": {"status": "confirmed"}})
        if url.endswith("/v2/channels/accounts"):
            if region == "cn":
                items = [{"id": "acc-cn-1", "type": "douyin", "nickname": "抖音主号", "status": 1}]
            else:
                items = [{"id": "acc-gl-1", "type": "tiktok", "nickname": "TikTok Main", "status": 1}]
            return _FakeResponse(200, {"code": 0, "message": "ok", "data": {"list": items, "total": 1}})
        if "/material/group/list/" in url:
            return _FakeResponse(
                200,
                {
                    "code": 0,
                    "message": "ok",
                    "data": {
                        "list": [
                            {"id": f"grp-{region}-default", "name": "默认草稿箱", "isDefault": True}
                        ],
                        "total": 1,
                    },
                },
            )
        if url.endswith("/material") and method == "POST":
            return _FakeResponse(
                200,
                {
                    "code": 0,
                    "message": "ok",
                    "data": {"id": f"draft-{region}-001", "title": (json or {}).get("title")},
                },
            )
        if url.endswith("/v2/channels/publish/flows") and method == "POST":
            return _FakeResponse(
                200,
                {
                    "code": 0,
                    "message": "ok",
                    "data": {"flowId": f"flow-{region}-001", "status": "queued"},
                },
            )
        return _FakeResponse(404, {"code": 404, "message": f"unhandled {method} {url}"})

    def put(self, url, data=None, headers=None, timeout=None):
        body = data.read() if hasattr(data, "read") else data
        self.put_calls.append({"url": url, "size": len(body or b""), "headers": dict(headers or {})})
        return _FakeResponse(200, text="")


class TestAiToEarnPublisher(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.video_path = os.path.join(self.tmpdir.name, "demo.mp4")
        self.cover_path = os.path.join(self.tmpdir.name, "demo_cover.jpg")
        with open(self.video_path, "wb") as f:
            f.write(b"\x00\x00\x00\x18ftypmp42demo-video-bytes")
        with open(self.cover_path, "wb") as f:
            f.write(b"\xff\xd8\xff\xe0demo-cover-bytes")

        self.dual_settings = {
            "aitoearn_enabled": True,
            "aitoearn_api_base_url": "https://aitoearn.ai/api",
            "aitoearn_web_url": "https://aitoearn.ai",
            "aitoearn_api_key": "ai_global_key",
            "aitoearn_cn_api_base_url": "https://aitoearn.cn/api",
            "aitoearn_cn_web_url": "https://aitoearn.cn",
            "aitoearn_cn_api_key": "ai_cn_key",
        }

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_platform_normalization_and_region_inference(self):
        self.assertEqual(normalize_platform("kwai"), "KWAI")
        self.assertEqual(normalize_platform("rednote"), "xhs")
        self.assertEqual(normalize_platform("xiaohongshu"), "xhs")
        self.assertEqual(normalize_platform("x"), "twitter")
        self.assertEqual(normalize_platform("wechat_channels"), "wxSph")
        self.assertEqual(infer_region_for_platform("douyin"), "cn")
        self.assertEqual(infer_region_for_platform("bilibili"), "cn")
        self.assertEqual(infer_region_for_platform("tiktok"), "global")
        self.assertEqual(infer_region_for_platform("youtube"), "global")

    def test_topic_helpers(self):
        self.assertEqual(clean_topics(["#AI", " 效率 ", "AI", ""]), ["AI", "效率"])
        self.assertEqual(
            format_body_with_topics("Hello world", ["#AI", "Shorts"]),
            "Hello world\n\n#AI #Shorts",
        )

    def test_list_accounts_merges_dual_regions(self):
        session = _FakeSession()
        pub = AiToEarnPublisher(settings=self.dual_settings, session=session)
        accounts = pub.list_accounts()
        self.assertEqual(len(accounts), 2)
        regions = {a.region for a in accounts}
        self.assertEqual(regions, {"global", "cn"})
        # Verify x-api-key headers match each region
        auth_pairs = {(c["url"], c["headers"]["x-api-key"]) for c in session.calls}
        self.assertIn(("https://aitoearn.ai/api/v2/channels/accounts", "ai_global_key"), auth_pairs)
        self.assertIn(("https://aitoearn.cn/api/v2/channels/accounts", "ai_cn_key"), auth_pairs)

    def test_push_draft_uploads_video_and_cover_then_creates_material(self):
        session = _FakeSession()
        pub = AiToEarnPublisher(settings=self.dual_settings, session=session)
        res = pub.push_draft(
            video_path=self.video_path,
            cover_path=self.cover_path,
            title="AI 效率神器",
            desc="一分钟了解自动化工作流",
            topics=["#AI", "自动化"],
            region="cn",
        )
        self.assertTrue(res.success)
        self.assertEqual(res.mode, "draft")
        self.assertEqual(res.region, "cn")
        self.assertEqual(res.draft_id, "draft-cn-001")
        self.assertEqual(res.group_id, "grp-cn-default")
        self.assertEqual(res.review_url, "https://aitoearn.cn/material")
        self.assertEqual(len(session.put_calls), 2)  # video + cover

        material_call = [c for c in session.calls if c["url"].endswith("/material")][0]
        self.assertEqual(material_call["headers"]["x-api-key"], "ai_cn_key")
        body = material_call["json"]
        self.assertEqual(body["groupId"], "grp-cn-default")
        self.assertEqual(body["type"], "video")
        self.assertEqual(body["topics"], ["AI", "自动化"])
        self.assertEqual(body["mediaList"][0]["type"], "video")
        self.assertTrue(body["coverUrl"].endswith("demo_cover.jpg"))

    def test_push_schedule_splits_cn_and_global_targets_automatically(self):
        session = _FakeSession()
        pub = AiToEarnPublisher(settings=self.dual_settings, session=session)
        results = pub.push_schedule(
            video_path=self.video_path,
            cover_path=self.cover_path,
            publish_at="2026-12-10T18:00:00+08:00",
            title="Default Title",
            desc="Default Desc",
            topics=["AI"],
            task_id="mpt-task-99",
            items=[
                {
                    "account_id": "acc-cn-1",
                    "platform": "douyin",
                    "title": "抖音专属标题",
                    "topics": ["抖音热门"],
                },
                {
                    "account_id": "acc-gl-1",
                    "platform": "tiktok",
                    "title": "TikTok Hook",
                    "topics": ["TikTokAI"],
                },
            ],
        )
        self.assertEqual(len(results), 2)
        by_region = {r.region: r for r in results}
        self.assertEqual(by_region["cn"].flow_id, "flow-cn-001")
        self.assertEqual(by_region["cn"].draft_id, "draft-cn-001")
        self.assertEqual(by_region["global"].flow_id, "flow-global-001")
        self.assertEqual(by_region["global"].draft_id, "draft-global-001")

        flow_calls = [c for c in session.calls if c["url"].endswith("/v2/channels/publish/flows")]
        self.assertEqual(len(flow_calls), 2)
        cn_flow = [c for c in flow_calls if "aitoearn.cn" in c["url"]][0]["json"]
        self.assertNotIn("taskId", cn_flow["context"])
        self.assertEqual(cn_flow["context"]["materialId"], "draft-cn-001")
        self.assertEqual(cn_flow["items"][0]["accountId"], "acc-cn-1")
        self.assertEqual(cn_flow["items"][0]["platform"], "douyin")
        self.assertEqual(cn_flow["items"][0]["overrides"]["title"], "抖音专属标题")

    def test_push_immediate_and_auto_publish_video(self):
        session = _FakeSession()
        settings = {
            **self.dual_settings,
            "aitoearn_default_mode": "immediate",
            "aitoearn_auto_publish": True,
            "aitoearn_default_accounts": [
                {"account_id": "acc-gl-1", "platform": "tiktok", "region": "global"}
            ],
        }
        pub = AiToEarnPublisher(settings=settings, session=session)
        results = pub.auto_publish_video(
            video_path=self.video_path,
            title="Auto Immediate",
            desc="Test immediate publish",
            topics=["AI"],
            task_id="mpt-auto-1",
        )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].mode, "immediate")
        self.assertEqual(results[0].flow_id, "flow-global-001")

    def test_business_error_raises_publisher_error(self):
        session = _FakeSession()
        session.fail_on_path = "/v2/channels/accounts"
        pub = AiToEarnPublisher(settings=self.dual_settings, session=session)
        with self.assertRaises(PublisherError) as ctx:
            pub.list_accounts(region="global")
        self.assertIn("40101", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
