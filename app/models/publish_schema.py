from typing import Any, List, Literal, Optional

from pydantic import BaseModel, Field

from app.models.schema import BaseResponse


class PublishTargetItem(BaseModel):
    account_id: str = Field(..., description="AiToEarn 绑定的平台账号 ID")
    platform: str = Field(
        ...,
        description="AiToEarn AccountType 枚举值，如 douyin, xhs, bilibili, KWAI, wxSph, tiktok, youtube, instagram, twitter",
    )
    region: Optional[Literal["default", "cn", "global"]] = Field(
        default=None,
        description="目标 AiToEarn 实例区域；为空时按平台自动路由",
    )
    title: Optional[str] = Field(default=None, description="该平台覆盖标题")
    desc: Optional[str] = Field(default=None, description="该平台覆盖正文/描述")
    topics: Optional[List[str]] = Field(default=None, description="该平台覆盖话题标签")
    option: Optional[dict[str, Any]] = Field(
        default=None, description="AiToEarn 平台专属发布选项"
    )


class PublishToAiToEarnRequest(BaseModel):
    task_id: Optional[str] = Field(
        default=None,
        description="MoneyPrinterTurbo 视频任务 ID；提供后自动解析成片路径与文案",
    )
    video_path: Optional[str] = Field(
        default=None,
        description="本地视频文件绝对路径（当不传 task_id 时必填）",
    )
    cover_path: Optional[str] = Field(
        default=None,
        description="本地封面图路径；为空时自动通过 FFmpeg 从视频抽帧生成",
    )
    mode: Literal["immediate", "schedule", "draft"] = Field(
        default="immediate",
        description="推送模式：immediate=马上发布；schedule=定时发布；draft=仅存草稿箱",
    )
    region: Literal["auto", "default", "cn", "global"] = Field(
        default="auto",
        description="目标区域：auto 按平台/已配置端点自动路由",
    )
    group_id: Optional[str] = Field(
        default=None,
        description="草稿箱分组 ID；为空时自动获取默认草稿分组",
    )
    publish_at: Optional[str] = Field(
        default=None,
        description="排期发布时间（ISO-8601，如 2026-12-10T18:00:00+08:00），mode=schedule 时必填",
    )
    title: str = Field(default="", description="默认作品标题")
    desc: str = Field(default="", description="默认作品描述/正文")
    topics: List[str] = Field(default_factory=list, description="默认话题标签列表")
    items: List[PublishTargetItem] = Field(
        default_factory=list,
        description="目标发布账号列表（mode=schedule 时至少 1 项；mode=draft 时可选）",
    )
    also_save_draft: bool = Field(
        default=True,
        description="mode=schedule 时是否同时保存一份到草稿箱并关联 materialId",
    )


class PublishMetadataBatchRequest(BaseModel):
    task_id: Optional[str] = Field(default=None, description="MoneyPrinterTurbo 任务 ID")
    video_subject: str = Field(default="", description="视频主题")
    video_script: str = Field(default="", description="视频脚本")
    language: str = Field(default="zh-CN", description="文案语言")
    platforms: List[str] = Field(
        default_factory=lambda: ["douyin", "xhs", "tiktok", "youtube"],
        description="需要生成差异化文案的目标平台列表",
    )


class UpdatePublishAtRequest(BaseModel):
    publish_at: str = Field(..., description="新的排期发布时间（ISO-8601）")
    region: Literal["default", "cn", "global"] = Field(default="default")


class PublishGenericResponse(BaseResponse):
    data: Any = None
