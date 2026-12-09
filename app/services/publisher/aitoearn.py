"""
AiToEarn 独立发布中台客户端与多区域路由器。

对接 yikart/AiToEarn (`aitoearn-server`) 的标准 REST 接口：
- 全局鉴权：`x-api-key` 请求头（AitoearnAuthGuard 原生支持）
- 3 步媒体直传：POST /assets/uploadSign -> PUT uploadUrl -> POST /assets/:id/confirm
- 账号列表：GET /v2/channels/accounts
- 内容管理草稿箱：GET /material/group/list/1/50、POST /material/group、POST /material
- AI 发布排期日历：POST /v2/channels/publish/flows、GET /v2/channels/publish/flows/:flowId
- 发布记录与任务控制：GET /v2/channels/publish/records/:recordId、
  PATCH /v2/channels/publish/tasks/:taskId/publish-at、DELETE /v2/channels/publish/tasks/:taskId
"""

import mimetypes
import os
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import requests
from loguru import logger

from app.config import config
from app.services.publisher.base import (
    BasePublisher,
    DraftGroup,
    PublishAccount,
    PublisherError,
    PublishResult,
    UploadedMedia,
)
from app.services.publisher.cover import extract_video_cover


# 与 AiToEarn libs/common/src/enums/account-type.enum.ts 保持一致
CN_PLATFORMS = {"douyin", "xhs", "wxSph", "KWAI", "wxGzh", "bilibili"}
GLOBAL_PLATFORMS = {
    "youtube",
    "twitter",
    "tiktok",
    "facebook",
    "instagram",
    "threads",
    "pinterest",
    "linkedin",
    "google_business",
}

_PLATFORM_ALIASES = {
    "kwai": "KWAI",
    "kuaishou": "KWAI",
    "rednote": "xhs",
    "xiaohongshu": "xhs",
    "x": "twitter",
    "wechat_channels": "wxSph",
    "wxsph": "wxSph",
    "wechat_official": "wxGzh",
    "wxgzh": "wxGzh",
    "yt": "youtube",
    "ig": "instagram",
    "fb": "facebook",
}


def normalize_platform(platform: str) -> str:
    """将常见平台别名规范为 AiToEarn AccountType 枚举值。"""
    cleaned = (platform or "").strip()
    if not cleaned:
        return ""
    if cleaned in CN_PLATFORMS or cleaned in GLOBAL_PLATFORMS:
        return cleaned
    lowered = cleaned.lower()
    if lowered in _PLATFORM_ALIASES:
        return _PLATFORM_ALIASES[lowered]
    return lowered


def infer_region_for_platform(platform: str) -> str:
    """根据平台推断默认所属区域（cn 或 global）。"""
    normalized = normalize_platform(platform)
    if normalized in CN_PLATFORMS:
        return "cn"
    return "global"


def format_body_with_topics(desc: str, topics: Optional[List[str]] = None) -> str:
    """将正文与话题标签组合为适合排期发布流的 body 文本。"""
    text = (desc or "").strip()
    tags = []
    for raw_tag in topics or []:
        cleaned = str(raw_tag).strip().lstrip("#").strip()
        if cleaned and f"#{cleaned}" not in text:
            tags.append(f"#{cleaned}")
    if not tags:
        return text
    tag_line = " ".join(tags)
    return f"{text}\n\n{tag_line}" if text else tag_line


def clean_topics(topics: Optional[List[str]] = None) -> List[str]:
    """清理话题标签，去除前导 # 与空白。"""
    result: List[str] = []
    seen = set()
    for raw_tag in topics or []:
        cleaned = str(raw_tag).strip().lstrip("#").strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result


def _extract_validation_errors(node: Any, prefix: str = "") -> List[str]:
    """递归提取 AiToEarn Zod 校验返回中的字段级错误信息。"""
    messages: List[str] = []
    if not isinstance(node, dict):
        return messages
    for err in node.get("errors") or []:
        if isinstance(err, str) and err.strip():
            messages.append(f"{prefix}: {err}" if prefix else err)
    props = node.get("properties")
    if isinstance(props, dict):
        for field, child in props.items():
            child_prefix = f"{prefix}.{field}" if prefix else str(field)
            messages.extend(_extract_validation_errors(child, child_prefix))
    items = node.get("items")
    if isinstance(items, list):
        for idx, child in enumerate(items):
            child_prefix = f"{prefix}[{idx}]"
            messages.extend(_extract_validation_errors(child, child_prefix))
    return messages


def _format_aitoearn_error(code: Any, message: str, payload: dict) -> str:
    data = payload.get("data")
    details: List[str] = []
    if isinstance(data, dict):
        if "errors" in data:
            details.extend(_extract_validation_errors(data["errors"]))
        elif isinstance(data.get("issues"), list):
            for issue in data["issues"]:
                if isinstance(issue, dict) and issue.get("message"):
                    details.append(str(issue["message"]))
    base_msg = f"AiToEarn 业务错误 [{code}]: {message}"
    if details:
        return f"{base_msg} ({'; '.join(details[:5])})"
    return base_msg


@dataclass
class AiToEarnEndpointConfig:
    region: str
    api_base_url: str
    web_url: str
    api_key: str
    timeout_seconds: int = 120

    @property
    def configured(self) -> bool:
        return bool(self.api_base_url.strip() and self.api_key.strip())


class AiToEarnClient:
    """单个 AiToEarn 实例（自托管或官方站点）的 HTTP 客户端。"""

    def __init__(
        self,
        endpoint: AiToEarnEndpointConfig,
        session: Optional[requests.Session] = None,
    ):
        self.endpoint = endpoint
        self.base_url = endpoint.api_base_url.rstrip("/")
        self.web_url = endpoint.web_url.rstrip("/")
        self.api_key = endpoint.api_key.strip()
        self.timeout = max(5, int(endpoint.timeout_seconds or 120))
        self._session = session or requests.Session()

    def _headers(self) -> Dict[str, str]:
        return {
            "x-api-key": self.api_key,
            "Accept": "application/json",
        }

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[dict] = None,
        json_body: Optional[dict] = None,
    ) -> Any:
        url = f"{self.base_url}/{path.lstrip('/')}"
        try:
            resp = self._session.request(
                method=method.upper(),
                url=url,
                headers=self._headers(),
                params=params,
                json=json_body,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise PublisherError(f"AiToEarn 请求失败 ({method} {url}): {exc}") from exc

        if resp.status_code >= 400:
            detail = ""
            try:
                payload = resp.json()
                detail = payload.get("message") or str(payload)
            except Exception:
                detail = resp.text[:300]
            raise PublisherError(
                f"AiToEarn HTTP {resp.status_code} ({method} {path}): {detail}",
                code=resp.status_code,
                details=detail,
            )

        if not resp.content:
            return None

        try:
            payload = resp.json()
        except ValueError as exc:
            raise PublisherError(
                f"AiToEarn 返回了非 JSON 响应 ({method} {path}): {resp.text[:200]}"
            ) from exc

        # AiToEarn CommonResponse<T>: { code: 0, message: "...", data: T }
        if isinstance(payload, dict) and "code" in payload:
            code = payload.get("code")
            if code != 0:
                raise PublisherError(
                    _format_aitoearn_error(
                        code, str(payload.get("message", "unknown error")), payload
                    ),
                    code=code,
                    details=payload,
                )
            return payload.get("data")

        return payload

    def upload_file(self, file_path: str, asset_type: str = "publishMedia") -> UploadedMedia:
        """执行 AiToEarn 标准 3 步预签名直传：uploadSign -> PUT -> confirm。"""
        if not file_path or not os.path.isfile(file_path):
            raise PublisherError(f"待上传文件不存在: {file_path}")

        filename = os.path.basename(file_path)
        size = os.path.getsize(file_path)
        content_type, _ = mimetypes.guess_type(filename)
        if not content_type:
            content_type = "video/mp4" if filename.lower().endswith(".mp4") else "application/octet-stream"

        sign_data = self._request(
            "POST",
            "/assets/uploadSign",
            json_body={
                "filename": filename,
                "type": asset_type,
                "size": size,
            },
        )
        if not isinstance(sign_data, dict) or not sign_data.get("uploadUrl"):
            raise PublisherError(f"AiToEarn uploadSign 未返回有效 uploadUrl: {sign_data}")

        asset_id = str(sign_data.get("id", ""))
        upload_url = sign_data["uploadUrl"]
        asset_url = sign_data.get("url") or sign_data.get("path") or ""
        asset_path = sign_data.get("path") or ""

        try:
            with open(file_path, "rb") as f:
                put_resp = self._session.put(
                    upload_url,
                    data=f,
                    headers={"Content-Type": content_type},
                    timeout=max(self.timeout, 300),
                )
        except requests.RequestException as exc:
            raise PublisherError(f"上传媒体字节流到存储失败 ({filename}): {exc}") from exc

        if put_resp.status_code >= 400:
            raise PublisherError(
                f"上传媒体字节流被拒绝 HTTP {put_resp.status_code}: {put_resp.text[:300]}",
                code=put_resp.status_code,
            )

        if asset_id:
            confirm_data = self._request("POST", f"/assets/{asset_id}/confirm", json_body={})
            if isinstance(confirm_data, dict) and confirm_data.get("url") and not asset_url:
                asset_url = confirm_data["url"]

        return UploadedMedia(
            asset_id=asset_id,
            path=asset_path,
            url=asset_url,
            content_type=content_type,
            size=size,
        )

    def list_accounts(self) -> List[PublishAccount]:
        """拉取当前 AiToEarn 实例下已绑定的渠道账号列表。"""
        data = self._request("GET", "/v2/channels/accounts")
        if isinstance(data, dict):
            raw_list = data.get("list") or data.get("items") or []
        elif isinstance(data, list):
            raw_list = data
        else:
            raw_list = []

        accounts: List[PublishAccount] = []
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            acc_id = str(item.get("id") or item.get("_id") or "")
            if not acc_id:
                continue
            accounts.append(
                PublishAccount(
                    id=acc_id,
                    platform=str(item.get("type") or item.get("platform") or ""),
                    nickname=str(
                        item.get("nickname")
                        or item.get("account")
                        or item.get("name")
                        or acc_id
                    ),
                    avatar=str(item.get("avatar") or ""),
                    status=item.get("status"),
                    region=self.endpoint.region,
                    raw=item,
                )
            )
        return accounts

    def list_draft_groups(self, page_no: int = 1, page_size: int = 50) -> List[DraftGroup]:
        """拉取内容管理草稿分组列表（服务端会自动确保默认分组存在）。"""
        data = self._request("GET", f"/material/group/list/{page_no}/{page_size}")
        raw_list = data.get("list", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
        groups: List[DraftGroup] = []
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            gid = str(item.get("id") or item.get("_id") or "")
            if not gid:
                continue
            groups.append(
                DraftGroup(
                    id=gid,
                    name=str(item.get("name") or item.get("title") or "Default"),
                    is_default=bool(item.get("isDefault", False)),
                    region=self.endpoint.region,
                    raw=item,
                )
            )
        return groups

    def resolve_default_group_id(self, preferred_group_id: Optional[str] = None) -> str:
        """解析草稿分组 ID：优先显式传入 -> 默认分组 -> 第一个分组。"""
        if preferred_group_id:
            return preferred_group_id
        groups = self.list_draft_groups()
        if not groups:
            raise PublisherError("AiToEarn 未返回任何草稿分组，请先在内容管理中创建草稿箱分组")
        for g in groups:
            if g.is_default:
                return g.id
        return groups[0].id

    def create_draft(
        self,
        *,
        group_id: str,
        title: str,
        video_url: str,
        desc: str = "",
        topics: Optional[List[str]] = None,
        cover_url: Optional[str] = None,
        option: Optional[dict] = None,
    ) -> dict:
        """在 AiToEarn 内容管理草稿箱中创建视频草稿（POST /material）。"""
        media_item: dict[str, Any] = {
            "url": video_url,
            "type": "video",
        }
        if cover_url:
            media_item["thumbUrl"] = cover_url

        payload: dict[str, Any] = {
            "groupId": group_id,
            "type": "video",
            "title": (title or "Untitled Video")[:200],
            "desc": desc or "",
            "topics": clean_topics(topics),
            "mediaList": [media_item],
        }
        if cover_url:
            payload["coverUrl"] = cover_url
        if option:
            payload["option"] = option

        res = self._request("POST", "/material", json_body=payload)
        return res if isinstance(res, dict) else {"raw": res}

    def create_publish_flow(
        self,
        *,
        publish_at: str,
        title: str,
        body: str,
        video_url: str,
        items: List[dict],
        cover_url: Optional[str] = None,
        context: Optional[dict] = None,
    ) -> dict:
        """在 AiToEarn AI发布排期日历中创建多平台排期流（POST /v2/channels/publish/flows）。"""
        content: dict[str, Any] = {
            "title": title or "",
            "body": body or "",
            "media": [{"url": video_url}],
        }
        if cover_url:
            content["cover"] = {"url": cover_url}

        payload: dict[str, Any] = {
            "content": content,
            "publishAt": publish_at,
            "items": items,
        }
        if context:
            clean_ctx = {k: v for k, v in context.items() if v is not None and v != ""}
            if clean_ctx:
                payload["context"] = clean_ctx

        res = self._request("POST", "/v2/channels/publish/flows", json_body=payload)
        return res if isinstance(res, dict) else {"raw": res}

    def get_flow(self, flow_id: str) -> dict:
        res = self._request("GET", f"/v2/channels/publish/flows/{flow_id}")
        return res if isinstance(res, dict) else {"raw": res}

    def get_record(self, record_id: str) -> dict:
        res = self._request("GET", f"/v2/channels/publish/records/{record_id}")
        return res if isinstance(res, dict) else {"raw": res}

    def update_task_publish_at(self, task_id: str, publish_at: str) -> dict:
        res = self._request(
            "PATCH",
            f"/v2/channels/publish/tasks/{task_id}/publish-at",
            json_body={"publishAt": publish_at},
        )
        return res if isinstance(res, dict) else {"raw": res}

    def cancel_task(self, task_id: str) -> dict:
        res = self._request("DELETE", f"/v2/channels/publish/tasks/{task_id}")
        return res if isinstance(res, dict) else {"raw": res}

    def build_review_url(self, mode: str) -> str:
        if not self.web_url:
            return ""
        if mode == "draft":
            return f"{self.web_url}/material"
        return f"{self.web_url}/accounts"


class AiToEarnPublisher(BasePublisher):
    """
    MoneyPrinterTurbo 对接 AiToEarn 的发布门面。

    原生支持双区域配置：
    - 默认/海外端点：`aitoearn_api_base_url` + `aitoearn_api_key`
    - 可选国内端点：`aitoearn_cn_api_base_url` + `aitoearn_cn_api_key`
    若只配置了一个端点，所有请求自动走该端点；
    若同时配置了国内和海外两个端点，则自动按平台将国内/海外账号路由到各自实例。
    """

    def __init__(
        self,
        settings: Optional[dict] = None,
        session: Optional[requests.Session] = None,
    ):
        self._settings = settings
        self._session = session

    def _app_settings(self) -> dict:
        return config.app if self._settings is None else self._settings

    @property
    def enabled(self) -> bool:
        return bool(self._app_settings().get("aitoearn_enabled", False))

    @property
    def auto_push_draft(self) -> bool:
        return bool(self._app_settings().get("aitoearn_auto_push_draft", False))

    @property
    def auto_publish(self) -> bool:
        return bool(
            self._app_settings().get("aitoearn_auto_publish", False)
            or self.auto_push_draft
        )

    @property
    def default_mode(self) -> str:
        mode = str(self._app_settings().get("aitoearn_default_mode", "immediate")).strip().lower()
        return mode if mode in {"immediate", "schedule", "draft"} else "immediate"

    @property
    def default_accounts(self) -> List[dict]:
        raw = self._app_settings().get("aitoearn_default_accounts", [])
        return raw if isinstance(raw, list) else []

    @property
    def schedule_at(self) -> str:
        return str(self._app_settings().get("aitoearn_schedule_at", "") or "").strip()

    @property
    def default_group_id(self) -> str:
        return str(self._app_settings().get("aitoearn_default_group_id", "") or "").strip()

    def get_endpoints(self) -> Dict[str, AiToEarnEndpointConfig]:
        s = self._app_settings()
        timeout = int(s.get("aitoearn_timeout_seconds", 120) or 120)
        endpoints: Dict[str, AiToEarnEndpointConfig] = {}

        default_ep = AiToEarnEndpointConfig(
            region="global",
            api_base_url=str(s.get("aitoearn_api_base_url", "") or "").strip(),
            web_url=str(s.get("aitoearn_web_url", "") or "").strip(),
            api_key=str(s.get("aitoearn_api_key", "") or "").strip(),
            timeout_seconds=timeout,
        )
        if default_ep.configured:
            endpoints["global"] = default_ep

        cn_ep = AiToEarnEndpointConfig(
            region="cn",
            api_base_url=str(s.get("aitoearn_cn_api_base_url", "") or "").strip(),
            web_url=str(s.get("aitoearn_cn_web_url", "") or "").strip(),
            api_key=str(s.get("aitoearn_cn_api_key", "") or "").strip(),
            timeout_seconds=timeout,
        )
        if cn_ep.configured:
            endpoints["cn"] = cn_ep

        return endpoints

    def is_configured(self) -> bool:
        return self.enabled and bool(self.get_endpoints())

    def get_config_status(self) -> dict:
        endpoints = self.get_endpoints()
        return {
            "enabled": self.enabled,
            "configured": self.is_configured(),
            "auto_publish": self.auto_publish,
            "auto_push_draft": self.auto_push_draft,
            "default_mode": self.default_mode,
            "schedule_at": self.schedule_at,
            "default_accounts": self.default_accounts,
            "regions": {
                region: {
                    "api_base_url": ep.api_base_url,
                    "web_url": ep.web_url,
                    "configured": ep.configured,
                }
                for region, ep in endpoints.items()
            },
        }

    def _get_client(self, region: str = "auto", platform: Optional[str] = None) -> AiToEarnClient:
        endpoints = self.get_endpoints()
        if not endpoints:
            raise PublisherError(
                "AiToEarn 尚未配置：请在设置或 config.toml 中启用并填写 aitoearn_api_base_url 与 aitoearn_api_key"
            )

        target = region
        if target in {"auto", "default", ""}:
            if platform:
                inferred = infer_region_for_platform(platform)
                if inferred in endpoints:
                    target = inferred
            if target not in endpoints:
                target = "global" if "global" in endpoints else next(iter(endpoints.keys()))
        elif target not in endpoints:
            # 若只配置了单实例，则降级回退到唯一可用实例
            if len(endpoints) == 1:
                target = next(iter(endpoints.keys()))
            else:
                raise PublisherError(f"未配置区域 '{region}' 对应的 AiToEarn 端点")

        return AiToEarnClient(endpoints[target], session=self._session)

    def _resolve_cover(self, video_path: str, cover_path: Optional[str]) -> Optional[str]:
        if cover_path and os.path.isfile(cover_path):
            return cover_path
        return extract_video_cover(video_path)

    def list_accounts(self, region: str = "auto") -> List[PublishAccount]:
        endpoints = self.get_endpoints()
        if not endpoints:
            raise PublisherError("AiToEarn 尚未配置任何可用端点")

        if region in {"cn", "global"} and region in endpoints:
            return self._get_client(region).list_accounts()

        all_accounts: List[PublishAccount] = []
        errors: List[str] = []
        for reg_key in endpoints:
            try:
                all_accounts.extend(self._get_client(reg_key).list_accounts())
            except PublisherError as exc:
                logger.warning(f"拉取 AiToEarn [{reg_key}] 账号失败: {exc}")
                errors.append(f"[{reg_key}] {exc}")

        if not all_accounts and errors:
            raise PublisherError("; ".join(errors))
        return all_accounts

    def list_draft_groups(self, region: str = "auto") -> List[DraftGroup]:
        endpoints = self.get_endpoints()
        if not endpoints:
            raise PublisherError("AiToEarn 尚未配置任何可用端点")

        if region in {"cn", "global"} and region in endpoints:
            return self._get_client(region).list_draft_groups()

        all_groups: List[DraftGroup] = []
        errors: List[str] = []
        for reg_key in endpoints:
            try:
                all_groups.extend(self._get_client(reg_key).list_draft_groups())
            except PublisherError as exc:
                logger.warning(f"拉取 AiToEarn [{reg_key}] 草稿分组失败: {exc}")
                errors.append(f"[{reg_key}] {exc}")

        if not all_groups and errors:
            raise PublisherError("; ".join(errors))
        return all_groups

    def upload_media(self, file_path: str, region: str = "default") -> UploadedMedia:
        client = self._get_client(region)
        return client.upload_file(file_path, asset_type="publishMedia")

    def push_draft(
        self,
        video_path: str,
        title: str,
        desc: str = "",
        topics: Optional[List[str]] = None,
        cover_path: Optional[str] = None,
        group_id: Optional[str] = None,
        region: str = "auto",
    ) -> PublishResult:
        """上传视频与封面，并写入 AiToEarn 内容管理草稿箱供人工审核。"""
        client = self._get_client(region)
        actual_region = client.endpoint.region

        logger.info(f"Uploading video to AiToEarn [{actual_region}] draft box: {video_path}")
        video_media = client.upload_file(video_path, asset_type="publishMedia")

        cover_url = ""
        resolved_cover = self._resolve_cover(video_path, cover_path)
        if resolved_cover:
            try:
                cover_media = client.upload_file(resolved_cover, asset_type="videoThumbnail")
                cover_url = cover_media.url
            except PublisherError as exc:
                logger.warning(f"封面上传失败（不影响视频草稿创建）: {exc}")

        target_group_id = client.resolve_default_group_id(group_id or self.default_group_id or None)
        draft_res = client.create_draft(
            group_id=target_group_id,
            title=title or os.path.splitext(os.path.basename(video_path))[0],
            desc=desc,
            topics=topics,
            video_url=video_media.url,
            cover_url=cover_url or None,
        )
        draft_id = str(draft_res.get("id") or draft_res.get("_id") or "")

        return PublishResult(
            success=True,
            mode="draft",
            region=actual_region,
            video_url=video_media.url,
            cover_url=cover_url,
            draft_id=draft_id,
            group_id=target_group_id,
            review_url=client.build_review_url("draft"),
            raw=draft_res,
        )

    def push_immediate(
        self,
        video_path: str,
        items: List[dict],
        title: str = "",
        desc: str = "",
        topics: Optional[List[str]] = None,
        cover_path: Optional[str] = None,
        task_id: Optional[str] = None,
        also_save_draft: bool = False,
        group_id: Optional[str] = None,
        region: str = "auto",
    ) -> List[PublishResult]:
        """马上发布：以当前 UTC 时间直接提交多平台发布流，立即进入执行队列。"""
        now_iso = datetime.now(timezone.utc).isoformat()
        results = self.push_schedule(
            video_path=video_path,
            publish_at=now_iso,
            items=items,
            title=title,
            desc=desc,
            topics=topics,
            cover_path=cover_path,
            task_id=task_id,
            also_save_draft=also_save_draft,
            group_id=group_id,
            region=region,
        )
        for item in results:
            item.mode = "immediate"
        return results

    def auto_publish_video(
        self,
        video_path: str,
        title: str = "",
        desc: str = "",
        topics: Optional[List[str]] = None,
        task_id: Optional[str] = None,
    ) -> List[PublishResult]:
        """按 MPT 设置面板中保存的默认发布方式（马上发布 / 定时发布 / 存草稿箱）与默认平台账号自动执行。"""
        mode = self.default_mode
        items = self.default_accounts
        if mode == "draft" or not items:
            if mode != "draft" and not items:
                logger.warning(
                    "aitoearn_default_accounts is empty; falling back to draft box for auto publish"
                )
            return [
                self.push_draft(
                    video_path=video_path,
                    title=title,
                    desc=desc,
                    topics=topics,
                )
            ]
        if mode == "immediate":
            return self.push_immediate(
                video_path=video_path,
                items=items,
                title=title,
                desc=desc,
                topics=topics,
                task_id=task_id,
                also_save_draft=False,
            )
        publish_at = self.schedule_at
        use_fallback = True
        if publish_at:
            try:
                parsed = datetime.fromisoformat(publish_at)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=datetime.now().astimezone().tzinfo)
                if parsed > datetime.now(timezone.utc):
                    publish_at = parsed.isoformat()
                    use_fallback = False
            except ValueError:
                pass
        if use_fallback:
            publish_at = (
                datetime.now().astimezone() + timedelta(hours=1)
            ).replace(second=0, microsecond=0).isoformat()
        return self.push_schedule(
            video_path=video_path,
            publish_at=publish_at,
            items=items,
            title=title,
            desc=desc,
            topics=topics,
            task_id=task_id,
            also_save_draft=True,
        )

    def push_schedule(
        self,
        video_path: str,
        publish_at: str,
        items: List[dict],
        title: str = "",
        desc: str = "",
        topics: Optional[List[str]] = None,
        cover_path: Optional[str] = None,
        task_id: Optional[str] = None,
        also_save_draft: bool = True,
        group_id: Optional[str] = None,
        region: str = "auto",
    ) -> List[PublishResult]:
        """
        上传视频与封面，并写入 AiToEarn AI发布排期日历。
        当 items 同时包含国内与海外平台账号、且配置了双区域端点时，自动按区域分组分别上传并创建排期流。
        """
        if not publish_at:
            raise PublisherError("排期模式 (mode=schedule) 必须提供 publish_at")
        if not items:
            raise PublisherError("排期模式 (mode=schedule) 至少需要选择一个目标平台账号")

        endpoints = self.get_endpoints()
        if not endpoints:
            raise PublisherError("AiToEarn 尚未配置任何可用端点")

        # 按区域分组发布项
        grouped_items: Dict[str, List[dict]] = defaultdict(list)
        for item in items:
            platform = normalize_platform(item.get("platform", ""))
            item_region = item.get("region")
            if not item_region:
                if region in {"cn", "global"} and region in endpoints:
                    item_region = region
                else:
                    inferred = infer_region_for_platform(platform)
                    item_region = inferred if inferred in endpoints else (
                        "global" if "global" in endpoints else next(iter(endpoints.keys()))
                    )
            elif item_region not in endpoints:
                item_region = next(iter(endpoints.keys()))

            flow_item: dict[str, Any] = {
                "accountId": str(item["account_id"]),
                "platform": platform,
            }
            if item.get("option"):
                flow_item["option"] = item["option"]

            overrides: dict[str, Any] = {}
            if item.get("title"):
                overrides["title"] = item["title"]
            if item.get("desc") or item.get("topics"):
                overrides["body"] = format_body_with_topics(
                    item.get("desc") if item.get("desc") is not None else desc,
                    item.get("topics") if item.get("topics") is not None else topics,
                )
            if overrides:
                flow_item["overrides"] = overrides

            grouped_items[item_region].append(flow_item)

        resolved_cover = self._resolve_cover(video_path, cover_path)
        shared_body = format_body_with_topics(desc, topics)
        results: List[PublishResult] = []

        for reg_key, flow_items in grouped_items.items():
            client = self._get_client(reg_key)
            logger.info(
                f"Uploading video to AiToEarn [{reg_key}] schedule calendar ({len(flow_items)} targets)"
            )
            video_media = client.upload_file(video_path, asset_type="publishMedia")

            cover_url = ""
            if resolved_cover:
                try:
                    cover_media = client.upload_file(resolved_cover, asset_type="videoThumbnail")
                    cover_url = cover_media.url
                except PublisherError as exc:
                    logger.warning(f"封面上传失败（不影响排期创建）: {exc}")

            draft_id = None
            target_group_id = None
            if also_save_draft:
                try:
                    target_group_id = client.resolve_default_group_id(
                        group_id or self.default_group_id or None
                    )
                    draft_res = client.create_draft(
                        group_id=target_group_id,
                        title=title or os.path.splitext(os.path.basename(video_path))[0],
                        desc=desc,
                        topics=topics,
                        video_url=video_media.url,
                        cover_url=cover_url or None,
                    )
                    draft_id = str(draft_res.get("id") or draft_res.get("_id") or "")
                except PublisherError as exc:
                    logger.warning(f"同步保存草稿箱失败（继续创建排期任务）: {exc}")

            flow_res = client.create_publish_flow(
                publish_at=publish_at,
                title=title,
                body=shared_body,
                video_url=video_media.url,
                cover_url=cover_url or None,
                items=flow_items,
                context={
                    # 注意：AiToEarn 的 context.taskId 要求为 AiToEarn 内部 MongoDB ObjectId，
                    # 不能传 MoneyPrinterTurbo 的 UUID，这里只传 AiToEarn 自身生成的草稿 ID。
                    "materialGroupId": target_group_id,
                    "materialId": draft_id,
                },
            )
            flow_id = str(flow_res.get("flowId") or flow_res.get("id") or "")
            results.append(
                PublishResult(
                    success=True,
                    mode="schedule",
                    region=reg_key,
                    video_url=video_media.url,
                    cover_url=cover_url,
                    draft_id=draft_id,
                    group_id=target_group_id,
                    flow_id=flow_id,
                    review_url=client.build_review_url("schedule"),
                    raw=flow_res,
                )
            )

        return results

    def get_flow(self, flow_id: str, region: str = "default") -> dict:
        return self._get_client(region).get_flow(flow_id)

    def get_record(self, record_id: str, region: str = "default") -> dict:
        return self._get_client(region).get_record(record_id)

    def update_task_publish_at(
        self, task_id: str, publish_at: str, region: str = "default"
    ) -> dict:
        return self._get_client(region).update_task_publish_at(task_id, publish_at)

    def cancel_task(self, task_id: str, region: str = "default") -> dict:
        return self._get_client(region).cancel_task(task_id)


aitoearn_publisher = AiToEarnPublisher()
