"""发布平台抽象基类与通用数据结构。"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, List, Optional


class PublisherError(RuntimeError):
    """发布平台调用异常。"""

    def __init__(self, message: str, code: Optional[int] = None, details: Any = None):
        super().__init__(message)
        self.code = code
        self.details = details


@dataclass
class UploadedMedia:
    asset_id: str
    path: str
    url: str
    content_type: str = ""
    size: int = 0


@dataclass
class PublishAccount:
    id: str
    platform: str
    nickname: str = ""
    avatar: str = ""
    status: Any = None
    region: str = "default"
    raw: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "platform": self.platform,
            "nickname": self.nickname,
            "avatar": self.avatar,
            "status": self.status,
            "region": self.region,
        }


@dataclass
class DraftGroup:
    id: str
    name: str
    is_default: bool = False
    region: str = "default"
    raw: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "is_default": self.is_default,
            "region": self.region,
        }


@dataclass
class PublishResult:
    success: bool
    mode: str
    region: str
    video_url: str = ""
    cover_url: str = ""
    draft_id: Optional[str] = None
    group_id: Optional[str] = None
    flow_id: Optional[str] = None
    review_url: str = ""
    raw: Any = None
    error: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "success": self.success,
            "mode": self.mode,
            "region": self.region,
            "video_url": self.video_url,
            "cover_url": self.cover_url,
            "draft_id": self.draft_id,
            "group_id": self.group_id,
            "flow_id": self.flow_id,
            "review_url": self.review_url,
            "error": self.error,
            "raw": self.raw,
        }


class BasePublisher(ABC):
    """第三方/独立发布中台抽象接口。"""

    @abstractmethod
    def is_configured(self) -> bool:
        raise NotImplementedError

    @abstractmethod
    def list_accounts(self, region: str = "auto") -> List[PublishAccount]:
        raise NotImplementedError

    @abstractmethod
    def upload_media(self, file_path: str, region: str = "default") -> UploadedMedia:
        raise NotImplementedError

    @abstractmethod
    def push_draft(
        self,
        video_path: str,
        title: str,
        desc: str = "",
        topics: Optional[List[str]] = None,
        cover_path: Optional[str] = None,
        group_id: Optional[str] = None,
        region: str = "default",
    ) -> PublishResult:
        raise NotImplementedError

    @abstractmethod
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
        raise NotImplementedError
