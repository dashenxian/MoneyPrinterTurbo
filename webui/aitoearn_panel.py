"""AiToEarn 独立发布中台在 MoneyPrinterTurbo Streamlit WebUI 中的一站式配置与发布面板。"""

from datetime import datetime, timedelta
from typing import Callable, List, Tuple

import streamlit as st
from loguru import logger

from app.services import llm
from app.services.publisher import PublisherError, aitoearn_publisher
from webui.wheel_time_picker import wheel_time_picker

_WEEKDAY_CN = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def _format_relative_future(target_dt: datetime, now_dt: datetime) -> str:
    delta_min = max(1, int((target_dt - now_dt).total_seconds() // 60))
    if delta_min < 60:
        return f"约 {delta_min} 分钟后"
    hours, mins = divmod(delta_min, 60)
    if hours < 24:
        return f"约 {hours} 小时 {mins} 分钟后" if mins else f"约 {hours} 小时后"
    days, rem_hours = divmod(hours, 24)
    return f"约 {days} 天 {rem_hours} 小时后" if rem_hours else f"约 {days} 天后"


def _render_future_datetime_selector(
    *,
    key_prefix: str,
    saved_iso: str = "",
) -> Tuple[datetime, bool]:
    """渲染统一的「日历日期 + TikTok 风格双滚轮时间」未来时间选择器（自动跟随本机时区）。"""
    local_now, tz_label = _get_local_now_and_tz_label()
    earliest_valid = (local_now + timedelta(minutes=1)).replace(second=0, microsecond=0)
    default_dt = _default_future_datetime(saved_iso)

    short_tz = tz_label.split(" ")[0]
    col_date, col_time = st.columns(2, vertical_alignment="bottom")
    with col_date:
        st.markdown(
            "<div style='font-size:0.875rem; line-height:1.5; margin:0;'>定时发布日期</div>",
            unsafe_allow_html=True,
        )
        sched_date = st.date_input(
            "定时发布日期",
            value=default_dt.date(),
            min_value=earliest_valid.date(),
            label_visibility="collapsed",
            key=f"{key_prefix}_date",
        )

    is_today = sched_date == earliest_valid.date()
    min_h = earliest_valid.hour if is_today else 0
    min_m = earliest_valid.minute if is_today else 0

    with col_time:
        sched_time = wheel_time_picker(
            f"定时发布时间 ({short_tz})",
            value=default_dt.time().replace(second=0, microsecond=0),
            key=f"{key_prefix}_wheel",
            min_hour=min_h,
            min_minute=min_m,
            tz_label=tz_label,
        )

    chosen_dt = datetime.combine(sched_date, sched_time, tzinfo=local_now.tzinfo)
    is_valid = chosen_dt > local_now
    if is_valid:
        wd = _WEEKDAY_CN[chosen_dt.weekday()]
        rel = _format_relative_future(chosen_dt, local_now)
        st.caption(
            f"📅 将定于：**{chosen_dt.strftime('%Y-%m-%d')}（{wd}）"
            f"{chosen_dt.strftime('%H:%M')}** [{tz_label} · {rel}]"
        )
    else:
        st.warning("定时发布时间必须晚于当前本地时间，请滚动选择未来的时间点。")
    return chosen_dt, is_valid

_MODE_LABELS = {
    "immediate": "⚡ 马上发布（提交后立刻发布到所选平台）",
    "schedule": "⏰ 定时发布（选择未来时间点自动发布）",
    "draft": "📝 仅存草稿箱（暂不发布，留待审核）",
}
_MODE_ORDER = ["immediate", "schedule", "draft"]


def _get_local_now_and_tz_label() -> Tuple[datetime, str]:
    """获取本地电脑当前带时区的时间与可读时区标签。"""
    local_now = datetime.now().astimezone()
    offset = local_now.utcoffset() or timedelta(0)
    total_minutes = int(offset.total_seconds() // 60)
    sign = "+" if total_minutes >= 0 else "-"
    abs_minutes = abs(total_minutes)
    hours, minutes = divmod(abs_minutes, 60)
    utc_offset = f"UTC{sign}{hours:02d}:{minutes:02d}"
    tz_name = local_now.tzname() or ""
    label = f"{utc_offset} ({tz_name})" if tz_name and tz_name != utc_offset else utc_offset
    return local_now, label


def _default_future_datetime(saved_iso: str = "") -> datetime:
    """解析已保存的未来发布时间；若为空或已过期，默认取本地当前时间 + 1 小时。"""
    local_now, _ = _get_local_now_and_tz_label()
    fallback = (local_now + timedelta(hours=1)).replace(second=0, microsecond=0)
    if not saved_iso:
        return fallback
    try:
        parsed = datetime.fromisoformat(saved_iso)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=local_now.tzinfo)
        else:
            parsed = parsed.astimezone(local_now.tzinfo)
        return parsed if parsed > local_now else fallback
    except ValueError:
        return fallback


def _format_account_label(acc: dict) -> str:
    region = acc.get("region") or "global"
    platform = acc.get("platform") or "unknown"
    nickname = acc.get("nickname") or acc.get("account_id") or acc.get("id") or ""
    acc_id = acc.get("account_id") or acc.get("id") or ""
    short_id = str(acc_id)[-6:] if len(str(acc_id)) > 6 else str(acc_id)
    return f"[{region}] {platform} · {nickname} ({short_id})"


def _normalize_saved_account(acc: dict) -> dict:
    return {
        "account_id": str(acc.get("account_id") or acc.get("id") or ""),
        "platform": str(acc.get("platform") or ""),
        "region": str(acc.get("region") or "global"),
        "nickname": str(acc.get("nickname") or ""),
    }


def _fetch_accounts_into_session(cache_key: str, force: bool = False) -> List[dict]:
    if not force and cache_key in st.session_state:
        return st.session_state[cache_key]
    try:
        accounts = [a.to_dict() for a in aitoearn_publisher.list_accounts()]
        st.session_state[cache_key] = accounts
        return accounts
    except PublisherError as exc:
        if force:
            st.error(f"拉取已绑定平台账号失败：{exc}")
        return st.session_state.get(cache_key, [])


def _persist_config_quietly() -> None:
    try:
        from app.config import config

        config.save_config()
    except Exception as exc:
        logger.warning(f"failed to save config.toml: {exc}")


def render_aitoearn_settings(
    app_settings: dict,
    save_settings_change: Callable,
    set_runtime_config: Callable,
) -> None:
    """在 Publish 设置面板顶部渲染 AiToEarn 一站式发布配置（无需来回切换平台）。"""
    st.subheader("AiToEarn 多平台发布设置（推荐）")
    st.caption(
        "在 MoneyPrinterTurbo 内直接设置默认发布平台、马上发布 / 定时发布时间与自动发布策略，"
        "无需来回切换到 AiToEarn 网页端操作。"
    )

    enabled_saved = bool(app_settings.get("aitoearn_enabled", False))
    aitoearn_enabled = st.checkbox(
        "启用 AiToEarn 多平台发布",
        value=enabled_saved,
        key="aitoearn_enabled_checkbox",
        on_change=save_settings_change,
        args=("app", "aitoearn_enabled", "aitoearn_enabled_checkbox", lambda v: v),
    )
    if aitoearn_enabled != enabled_saved:
        set_runtime_config("app", "aitoearn_enabled", aitoearn_enabled)

    # 1. 连接配置（海外/默认 + 可选国内）
    with st.expander(
        "1. 连接与 API Key 配置（海外/默认 & 国内）",
        expanded=not bool(app_settings.get("aitoearn_api_key")),
    ):
        api_base = st.text_input(
            "AiToEarn API 地址（海外 / 默认自托管）",
            value=app_settings.get("aitoearn_api_base_url", "https://aitoearn.ai/api"),
            help="官方海外版填 https://aitoearn.ai/api；自托管填 http://<host>:8000 或网关 /api 地址",
            key="aitoearn_api_base_url_input",
            on_change=save_settings_change,
            args=("app", "aitoearn_api_base_url", "aitoearn_api_base_url_input", lambda v: v.strip()),
        )
        if api_base.strip() != app_settings.get("aitoearn_api_base_url", ""):
            set_runtime_config("app", "aitoearn_api_base_url", api_base.strip())

        web_url = st.text_input(
            "AiToEarn Web 地址（可选，用于快捷链接）",
            value=app_settings.get("aitoearn_web_url", "https://aitoearn.ai"),
            key="aitoearn_web_url_input",
            on_change=save_settings_change,
            args=("app", "aitoearn_web_url", "aitoearn_web_url_input", lambda v: v.strip()),
        )
        if web_url.strip() != app_settings.get("aitoearn_web_url", ""):
            set_runtime_config("app", "aitoearn_web_url", web_url.strip())

        api_key = st.text_input(
            "AiToEarn API Key (x-api-key)",
            value=app_settings.get("aitoearn_api_key", ""),
            type="password",
            help="在 AiToEarn 左下角 🔑 菜单中创建 API Key",
            key="aitoearn_api_key_input",
            on_change=save_settings_change,
            args=("app", "aitoearn_api_key", "aitoearn_api_key_input", lambda v: v.strip()),
        )
        if api_key.strip() != app_settings.get("aitoearn_api_key", ""):
            set_runtime_config("app", "aitoearn_api_key", api_key.strip())

        st.markdown("**国内站点配置（可选，同时分发抖音/小红书/B站/快手/视频号时填写）**")
        cn_api_base = st.text_input(
            "国内 AiToEarn API 地址",
            value=app_settings.get("aitoearn_cn_api_base_url", ""),
            placeholder="https://aitoearn.cn/api",
            key="aitoearn_cn_api_base_url_input",
            on_change=save_settings_change,
            args=("app", "aitoearn_cn_api_base_url", "aitoearn_cn_api_base_url_input", lambda v: v.strip()),
        )
        if cn_api_base.strip() != app_settings.get("aitoearn_cn_api_base_url", ""):
            set_runtime_config("app", "aitoearn_cn_api_base_url", cn_api_base.strip())

        cn_web_url = st.text_input(
            "国内 AiToEarn Web 地址",
            value=app_settings.get("aitoearn_cn_web_url", ""),
            placeholder="https://aitoearn.cn",
            key="aitoearn_cn_web_url_input",
            on_change=save_settings_change,
            args=("app", "aitoearn_cn_web_url", "aitoearn_cn_web_url_input", lambda v: v.strip()),
        )
        if cn_web_url.strip() != app_settings.get("aitoearn_cn_web_url", ""):
            set_runtime_config("app", "aitoearn_cn_web_url", cn_web_url.strip())

        cn_api_key = st.text_input(
            "国内 AiToEarn API Key (x-api-key)",
            value=app_settings.get("aitoearn_cn_api_key", ""),
            type="password",
            key="aitoearn_cn_api_key_input",
            on_change=save_settings_change,
            args=("app", "aitoearn_cn_api_key", "aitoearn_cn_api_key_input", lambda v: v.strip()),
        )
        if cn_api_key.strip() != app_settings.get("aitoearn_cn_api_key", ""):
            set_runtime_config("app", "aitoearn_cn_api_key", cn_api_key.strip())

    # 2. 发布策略与默认平台账号（直接在 MPT 里配好）
    st.markdown("**2. 默认发布策略与目标平台（在 MPT 内直接控制）**")

    saved_mode = str(app_settings.get("aitoearn_default_mode", "immediate"))
    if saved_mode not in _MODE_ORDER:
        saved_mode = "immediate"

    selected_mode = st.selectbox(
        "默认发布方式",
        options=_MODE_ORDER,
        index=_MODE_ORDER.index(saved_mode),
        format_func=lambda m: _MODE_LABELS[m],
        key="aitoearn_default_mode_selectbox",
        on_change=save_settings_change,
        args=("app", "aitoearn_default_mode", "aitoearn_default_mode_selectbox", lambda v: v),
    )
    if selected_mode != saved_mode:
        set_runtime_config("app", "aitoearn_default_mode", selected_mode)

    if selected_mode == "schedule":
        saved_iso = str(app_settings.get("aitoearn_schedule_at", "") or "")
        chosen_dt, is_valid = _render_future_datetime_selector(
            key_prefix="aitoearn_settings_schedule",
            saved_iso=saved_iso,
        )
        if is_valid:
            chosen_iso = chosen_dt.isoformat()
            if chosen_iso != saved_iso:
                set_runtime_config("app", "aitoearn_schedule_at", chosen_iso)
                _persist_config_quietly()

    auto_pub_saved = bool(
        app_settings.get("aitoearn_auto_publish", False)
        or app_settings.get("aitoearn_auto_push_draft", False)
    )
    auto_pub = st.checkbox(
        "视频生成完成后自动按上述策略与平台发布（全自动无人值守）",
        value=auto_pub_saved,
        key="aitoearn_auto_publish_checkbox",
        on_change=save_settings_change,
        args=("app", "aitoearn_auto_publish", "aitoearn_auto_publish_checkbox", lambda v: v),
    )
    if auto_pub != auto_pub_saved:
        set_runtime_config("app", "aitoearn_auto_publish", auto_pub)
        set_runtime_config("app", "aitoearn_auto_push_draft", False)

    # 拉取并选择默认发布平台账号
    col_btn, _ = st.columns([2, 3])
    with col_btn:
        if st.button(
            "🔄 拉取 / 刷新已绑定平台账号",
            key="aitoearn_settings_refresh_acc_btn",
            use_container_width=True,
        ):
            fetched = _fetch_accounts_into_session("aitoearn_settings_accounts", force=True)
            if fetched:
                st.success(f"连接成功！共拉取到 {len(fetched)} 个已绑定平台账号。")
            else:
                st.warning("连接成功，但暂未发现已绑定的平台账号，请先在 AiToEarn「我的频道」绑定至少一个账号。")

    saved_defaults = [
        _normalize_saved_account(a)
        for a in (app_settings.get("aitoearn_default_accounts") or [])
        if isinstance(a, dict) and (a.get("account_id") or a.get("id"))
    ]
    cached_accounts = st.session_state.get("aitoearn_settings_accounts")
    if cached_accounts is None and aitoearn_publisher.is_configured():
        cached_accounts = _fetch_accounts_into_session("aitoearn_settings_accounts", force=False)
    cached_accounts = cached_accounts or []

    merged_by_id = {}
    for acc in cached_accounts:
        norm = _normalize_saved_account(acc)
        if norm["account_id"]:
            merged_by_id[norm["account_id"]] = norm
    for acc in saved_defaults:
        if acc["account_id"] and acc["account_id"] not in merged_by_id:
            merged_by_id[acc["account_id"]] = acc

    if merged_by_id:
        label_to_acc = {_format_account_label(a): a for a in merged_by_id.values()}
        saved_ids = {a["account_id"] for a in saved_defaults}
        default_labels = [
            lbl for lbl, acc in label_to_acc.items() if acc["account_id"] in saved_ids
        ]
        chosen_labels = st.multiselect(
            "默认发布的平台账号（可多选，国内外平台自动分流）",
            options=list(label_to_acc.keys()),
            default=default_labels,
            key="aitoearn_default_accounts_multiselect",
        )
        new_default_accounts = [label_to_acc[lbl] for lbl in chosen_labels]
        if new_default_accounts != saved_defaults:
            set_runtime_config("app", "aitoearn_default_accounts", new_default_accounts)
            _persist_config_quietly()
    else:
        st.info("填好上方 API Key 后，点击「拉取 / 刷新已绑定平台账号」，即可直接在这里勾选默认发布平台。")


def render_aitoearn_push_panel(task_id: str, task: dict, available_videos: list) -> None:
    """在视频生成结果下方渲染一站式多平台发布面板（马上发布 / 定时发布 / 草稿箱 + 原地查状态）。"""
    if not available_videos or not aitoearn_publisher.is_configured():
        return

    with st.expander("🚀 一键多平台发布（AiToEarn · 无需切换平台）", expanded=True):
        video_options = {
            f"视频 {idx + 1} ({path.split('/')[-1].split(chr(92))[-1]})": path
            for idx, path in available_videos
        }
        selected_label = st.selectbox(
            "选择要发布的成片",
            options=list(video_options.keys()),
            key=f"a2e_video_select_{task_id}",
        )
        selected_video_path = video_options[selected_label]

        default_mode = aitoearn_publisher.default_mode
        mode_index = _MODE_ORDER.index(default_mode) if default_mode in _MODE_ORDER else 0
        mode = st.radio(
            "发布方式",
            options=_MODE_ORDER,
            index=mode_index,
            format_func=lambda m: _MODE_LABELS[m],
            horizontal=True,
            key=f"a2e_mode_radio_{task_id}",
        )

        default_title = str(task.get("video_subject") or "")
        default_desc = str(task.get("script") or "")[:400]
        title_key = f"a2e_title_{task_id}"
        desc_key = f"a2e_desc_{task_id}"
        topics_key = f"a2e_topics_{task_id}"

        col_meta_1, col_meta_2 = st.columns([3, 1])
        with col_meta_1:
            title_val = st.text_input(
                "作品标题",
                value=st.session_state.get(title_key, default_title),
                key=title_key,
            )
        with col_meta_2:
            st.write("")
            if st.button("✨ AI 生成文案", key=f"a2e_gen_meta_{task_id}", use_container_width=True):
                try:
                    meta = llm.generate_social_metadata(
                        video_subject=default_title or "短视频",
                        video_script=str(task.get("script") or ""),
                    )
                    st.session_state[title_key] = meta.get("title", default_title)
                    st.session_state[desc_key] = meta.get("caption", default_desc)
                    st.session_state[topics_key] = ", ".join(meta.get("hashtags", []))
                    st.rerun()
                except Exception as exc:
                    st.warning(f"生成文案失败：{exc}")

        desc_val = st.text_area(
            "作品描述 / 正文",
            value=st.session_state.get(desc_key, default_desc),
            height=80,
            key=desc_key,
        )
        topics_raw = st.text_input(
            "话题标签（逗号分隔，无需 #）",
            value=st.session_state.get(topics_key, ""),
            key=topics_key,
        )
        topics = [
            t.strip().lstrip("#")
            for t in topics_raw.replace("，", ",").split(",")
            if t.strip()
        ]

        selected_items = []
        publish_at_iso = None
        schedule_time_valid = True
        selected_region = "auto"

        if mode == "draft":
            regions = list(aitoearn_publisher.get_endpoints().keys())
            if len(regions) > 1:
                selected_region = st.selectbox(
                    "目标区域草稿箱",
                    options=regions,
                    key=f"a2e_draft_region_{task_id}",
                )
        else:
            accounts_cache_key = "aitoearn_settings_accounts"
            _, col_acc_btn = st.columns([3, 1])
            with col_acc_btn:
                if st.button("🔄 刷新账号", key=f"a2e_refresh_acc_{task_id}", use_container_width=True):
                    _fetch_accounts_into_session(accounts_cache_key, force=True)

            cached_accounts = _fetch_accounts_into_session(accounts_cache_key, force=False)
            saved_defaults = [
                _normalize_saved_account(a)
                for a in aitoearn_publisher.default_accounts
                if isinstance(a, dict) and (a.get("account_id") or a.get("id"))
            ]

            merged_by_id = {}
            for acc in cached_accounts:
                norm = _normalize_saved_account(acc)
                if norm["account_id"]:
                    merged_by_id[norm["account_id"]] = norm
            for acc in saved_defaults:
                if acc["account_id"] and acc["account_id"] not in merged_by_id:
                    merged_by_id[acc["account_id"]] = acc

            if merged_by_id:
                acc_map = {_format_account_label(a): a for a in merged_by_id.values()}
                saved_ids = {a["account_id"] for a in saved_defaults}
                default_labels = [
                    lbl for lbl, acc in acc_map.items() if acc["account_id"] in saved_ids
                ]
                if not default_labels and len(acc_map) == 1:
                    default_labels = list(acc_map.keys())

                chosen_labels = st.multiselect(
                    "选择发布平台账号（已自动带入默认设置）",
                    options=list(acc_map.keys()),
                    default=default_labels,
                    key=f"a2e_acc_multi_{task_id}",
                )
                for lbl in chosen_labels:
                    acc = acc_map[lbl]
                    selected_items.append(
                        {
                            "account_id": acc["account_id"],
                            "platform": acc["platform"],
                            "region": acc["region"],
                        }
                    )
            else:
                st.warning("暂未拉取到已绑定频道，请点击右侧「🔄 刷新账号」或检查 API Key 配置。")

            if mode == "schedule":
                chosen_dt, schedule_time_valid = _render_future_datetime_selector(
                    key_prefix=f"a2e_sched_{task_id}",
                    saved_iso=aitoearn_publisher.schedule_at,
                )
                publish_at_iso = chosen_dt.isoformat()

        btn_text = {
            "immediate": "⚡ 马上发布到所选平台",
            "schedule": "⏰ 提交定时发布排期",
            "draft": "📝 保存到草稿箱",
        }[mode]

        last_results_key = f"a2e_last_results_{task_id}"
        if st.button(
            btn_text,
            type="primary",
            key=f"a2e_push_btn_{task_id}",
            use_container_width=True,
            disabled=(mode == "schedule" and not schedule_time_valid),
        ):
            with st.spinner("正在上传视频、封面并提交发布任务..."):
                try:
                    if mode == "draft":
                        res = aitoearn_publisher.push_draft(
                            video_path=selected_video_path,
                            title=title_val,
                            desc=desc_val,
                            topics=topics,
                            region=selected_region,
                        )
                        results = [res]
                    elif mode == "immediate":
                        results = aitoearn_publisher.push_immediate(
                            video_path=selected_video_path,
                            items=selected_items,
                            title=title_val,
                            desc=desc_val,
                            topics=topics,
                            task_id=task_id,
                            also_save_draft=False,
                        )
                    else:
                        results = aitoearn_publisher.push_schedule(
                            video_path=selected_video_path,
                            publish_at=publish_at_iso,
                            items=selected_items,
                            title=title_val,
                            desc=desc_val,
                            topics=topics,
                            task_id=task_id,
                            also_save_draft=True,
                        )
                    st.session_state[last_results_key] = [r.to_dict() for r in results]
                except PublisherError as exc:
                    logger.error(f"AiToEarn publish failed: {exc}")
                    st.error(f"发布提交失败：{exc}")

        saved_results = st.session_state.get(last_results_key) or []
        if saved_results:
            st.divider()
            for idx, item in enumerate(saved_results):
                region = item.get("region", "global")
                flow_id = item.get("flow_id")
                draft_id = item.get("draft_id")
                res_mode = item.get("mode", mode)
                if res_mode == "immediate":
                    st.success(f"⚡ [{region}] 已提交马上发布！任务流 ID: `{flow_id}`")
                elif res_mode == "schedule":
                    st.success(f"⏰ [{region}] 已加入定时排期！任务流 ID: `{flow_id}`")
                else:
                    st.success(f"📝 [{region}] 已保存到草稿箱！草稿 ID: `{draft_id}`")

                if flow_id:
                    if st.button(
                        f"🔍 在当前页面刷新发布状态 ({region})",
                        key=f"a2e_check_flow_{task_id}_{idx}",
                    ):
                        try:
                            flow_detail = aitoearn_publisher.get_flow(flow_id, region=region)
                            tasks_list = flow_detail.get("tasks") or []
                            if tasks_list:
                                for t in tasks_list:
                                    plat = t.get("platform", "")
                                    status = t.get("status", "")
                                    work_link = t.get("workLink") or ""
                                    err = t.get("errorMsg") or ""
                                    line = f"- **{plat}** | 状态: `{status}`"
                                    if work_link:
                                        line += f" | [查看作品]({work_link})"
                                    if err:
                                        line += f" | 错误: `{err}`"
                                    st.markdown(line)
                            else:
                                st.json(flow_detail)
                        except PublisherError as exc:
                            st.warning(f"查询状态失败：{exc}")
