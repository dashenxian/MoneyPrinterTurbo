import os
from typing import Literal

from fastapi import Depends, Query, Request

from app.controllers import base
from app.controllers.v1.base import new_router
from app.models.exception import HttpException
from app.models.publish_schema import (
    PublishGenericResponse,
    PublishMetadataBatchRequest,
    PublishToAiToEarnRequest,
    UpdatePublishAtRequest,
)
from app.services import llm
from app.services import state as sm
from app.services.publisher import PublisherError, aitoearn_publisher
from app.utils import utils

router = new_router(dependencies=[Depends(base.verify_token)])


def _resolve_task_video_and_context(
    task_id: str | None, video_path: str | None
) -> tuple[str, dict]:
    task_info = {}
    if task_id:
        task_info = sm.state.get_task(task_id) or {}
        if not video_path:
            videos = task_info.get("videos") or []
            for candidate in videos:
                if candidate and os.path.isfile(candidate):
                    video_path = candidate
                    break
    if not video_path or not os.path.isfile(video_path):
        raise HttpException(
            task_id=task_id or "",
            status_code=400,
            message="video_path is required or task_id has no available video file",
        )
    return video_path, task_info


@router.get(
    "/publish/aitoearn/config-status",
    response_model=PublishGenericResponse,
    summary="Get AiToEarn publisher configuration status",
)
def get_aitoearn_config_status(request: Request):
    return utils.get_response(200, aitoearn_publisher.get_config_status())


@router.get(
    "/publish/aitoearn/accounts",
    response_model=PublishGenericResponse,
    summary="List authorized social media accounts in AiToEarn",
)
def list_aitoearn_accounts(
    request: Request,
    region: Literal["auto", "default", "cn", "global"] = Query(default="auto"),
):
    try:
        accounts = aitoearn_publisher.list_accounts(region=region)
        return utils.get_response(
            200,
            {
                "accounts": [acc.to_dict() for acc in accounts],
                "total": len(accounts),
            },
        )
    except PublisherError as exc:
        raise HttpException(
            task_id=base.get_task_id(request),
            status_code=502,
            message=str(exc),
        )


@router.get(
    "/publish/aitoearn/draft-groups",
    response_model=PublishGenericResponse,
    summary="List draft groups in AiToEarn Content Management",
)
def list_aitoearn_draft_groups(
    request: Request,
    region: Literal["auto", "default", "cn", "global"] = Query(default="auto"),
):
    try:
        groups = aitoearn_publisher.list_draft_groups(region=region)
        return utils.get_response(
            200,
            {
                "groups": [g.to_dict() for g in groups],
                "total": len(groups),
            },
        )
    except PublisherError as exc:
        raise HttpException(
            task_id=base.get_task_id(request),
            status_code=502,
            message=str(exc),
        )


@router.post(
    "/publish/aitoearn/metadata",
    response_model=PublishGenericResponse,
    summary="Generate platform-specific social metadata for AiToEarn targets",
)
def generate_batch_publish_metadata(
    request: Request, body: PublishMetadataBatchRequest
):
    subject = body.video_subject
    script = body.video_script
    if body.task_id:
        task_info = sm.state.get_task(body.task_id) or {}
        if not subject:
            subject = str(task_info.get("video_subject") or "")
        if not script:
            script = str(task_info.get("script") or "")

    if not subject and not script:
        raise HttpException(
            task_id=body.task_id or base.get_task_id(request),
            status_code=400,
            message="video_subject, video_script, or a valid task_id is required",
        )

    results = {}
    for platform in body.platforms:
        meta = llm.generate_social_metadata(
            video_subject=subject or script[:60],
            video_script=script,
            language=body.language,
            platform=platform,
        )
        results[platform] = {
            "title": meta.get("title", ""),
            "desc": meta.get("caption", ""),
            "topics": meta.get("hashtags", []),
        }
    return utils.get_response(200, {"metadata": results})


@router.post(
    "/publish/aitoearn/push",
    response_model=PublishGenericResponse,
    summary="Push generated video to AiToEarn Draft Box or Publishing Calendar",
)
def push_to_aitoearn(request: Request, body: PublishToAiToEarnRequest):
    if not aitoearn_publisher.is_configured():
        raise HttpException(
            task_id=body.task_id or base.get_task_id(request),
            status_code=400,
            message="AiToEarn publisher is not enabled or configured",
        )

    video_path, task_info = _resolve_task_video_and_context(
        body.task_id, body.video_path
    )
    title = body.title or str(task_info.get("video_subject") or "")
    desc = body.desc or str(task_info.get("script") or "")[:500]

    try:
        if body.mode == "draft":
            res = aitoearn_publisher.push_draft(
                video_path=video_path,
                title=title,
                desc=desc,
                topics=body.topics,
                cover_path=body.cover_path,
                group_id=body.group_id,
                region=body.region,
            )
            return utils.get_response(200, {"results": [res.to_dict()]})

        target_items = (
            [item.model_dump() for item in body.items]
            if body.items
            else aitoearn_publisher.default_accounts
        )
        if not target_items:
            raise HttpException(
                task_id=body.task_id or base.get_task_id(request),
                status_code=400,
                message="items (target accounts) is required or configure aitoearn_default_accounts first",
            )

        if body.mode == "immediate":
            results = aitoearn_publisher.push_immediate(
                video_path=video_path,
                items=target_items,
                title=title,
                desc=desc,
                topics=body.topics,
                cover_path=body.cover_path,
                task_id=body.task_id,
                also_save_draft=body.also_save_draft,
                group_id=body.group_id,
                region=body.region,
            )
            return utils.get_response(
                200, {"results": [item.to_dict() for item in results]}
            )

        if not body.publish_at:
            raise HttpException(
                task_id=body.task_id or base.get_task_id(request),
                status_code=400,
                message="publish_at is required when mode is 'schedule'",
            )

        results = aitoearn_publisher.push_schedule(
            video_path=video_path,
            publish_at=body.publish_at,
            items=target_items,
            title=title,
            desc=desc,
            topics=body.topics,
            cover_path=body.cover_path,
            task_id=body.task_id,
            also_save_draft=body.also_save_draft,
            group_id=body.group_id,
            region=body.region,
        )
        return utils.get_response(
            200, {"results": [item.to_dict() for item in results]}
        )
    except PublisherError as exc:
        raise HttpException(
            task_id=body.task_id or base.get_task_id(request),
            status_code=502,
            message=str(exc),
        )


@router.get(
    "/publish/aitoearn/flows/{flow_id}",
    response_model=PublishGenericResponse,
    summary="Query AiToEarn publish flow status",
)
def get_aitoearn_flow(
    request: Request,
    flow_id: str,
    region: Literal["default", "cn", "global"] = Query(default="default"),
):
    try:
        return utils.get_response(
            200, aitoearn_publisher.get_flow(flow_id=flow_id, region=region)
        )
    except PublisherError as exc:
        raise HttpException(
            task_id=base.get_task_id(request), status_code=502, message=str(exc)
        )


@router.get(
    "/publish/aitoearn/records/{record_id}",
    response_model=PublishGenericResponse,
    summary="Query AiToEarn publish record detail",
)
def get_aitoearn_record(
    request: Request,
    record_id: str,
    region: Literal["default", "cn", "global"] = Query(default="default"),
):
    try:
        return utils.get_response(
            200, aitoearn_publisher.get_record(record_id=record_id, region=region)
        )
    except PublisherError as exc:
        raise HttpException(
            task_id=base.get_task_id(request), status_code=502, message=str(exc)
        )


@router.patch(
    "/publish/aitoearn/tasks/{task_id}/publish-at",
    response_model=PublishGenericResponse,
    summary="Update scheduled publish time of an AiToEarn task",
)
def update_aitoearn_task_publish_at(
    request: Request, task_id: str, body: UpdatePublishAtRequest
):
    try:
        return utils.get_response(
            200,
            aitoearn_publisher.update_task_publish_at(
                task_id=task_id, publish_at=body.publish_at, region=body.region
            ),
        )
    except PublisherError as exc:
        raise HttpException(
            task_id=base.get_task_id(request), status_code=502, message=str(exc)
        )


@router.delete(
    "/publish/aitoearn/tasks/{task_id}",
    response_model=PublishGenericResponse,
    summary="Cancel an AiToEarn scheduled publish task",
)
def cancel_aitoearn_task(
    request: Request,
    task_id: str,
    region: Literal["default", "cn", "global"] = Query(default="default"),
):
    try:
        return utils.get_response(
            200, aitoearn_publisher.cancel_task(task_id=task_id, region=region)
        )
    except PublisherError as exc:
        raise HttpException(
            task_id=base.get_task_id(request), status_code=502, message=str(exc)
        )
