"""
TikTok 风格弹出式双滚轮时间选择器（小时 00-23 : 分钟 00-59）。

基于 Streamlit 1.66 原生 `st.components.v2.component` + `st.popover` 实现：
- 点击时间按钮弹出悬浮层，包含「时」「分」两列滚轮；
- 鼠标放在数字列上直接滚动滚轮即可逐格切换并自动居中吸附，也支持直接点击数字；
- 当选择日期为「今天」时，自动灰显并跳过已过去的小时/分钟；
- 选中后实时双向回传给 Python，自动同步显示与配置保存。
"""

from datetime import time
from typing import Tuple

import streamlit as st

_WHEEL_HTML = """
<div class="tp-root">
  <div class="tp-header">
    <span class="tp-title">滚动或点击选择时间</span>
    <span class="tp-preview" id="tp-preview">--:--</span>
  </div>
  <div class="tp-wheels-wrap">
    <div class="tp-highlight-bar"></div>
    <div class="tp-col-wrap">
      <div class="tp-col-label">时</div>
      <div class="tp-wheel" id="tp-hour-wheel" aria-label="小时"></div>
    </div>
    <div class="tp-colon">:</div>
    <div class="tp-col-wrap">
      <div class="tp-col-label">分</div>
      <div class="tp-wheel" id="tp-min-wheel" aria-label="分钟"></div>
    </div>
  </div>
  <div class="tp-footer">
    <span class="tp-tz" id="tp-tz"></span>
    <span class="tp-hint">滚轮微调 · 点外部关闭</span>
  </div>
</div>
"""

_WHEEL_CSS = """
.tp-root {
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "PingFang SC", "Microsoft YaHei", sans-serif;
  user-select: none;
  padding: 2px;
  color: var(--st-text-color, #1f2328);
  width: 100%;
  min-width: 236px;
  box-sizing: border-box;
}
.tp-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
  padding: 0 4px;
}
.tp-title {
  font-size: 12px;
  opacity: 0.72;
  white-space: nowrap;
}
.tp-preview {
  font-size: 16px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  color: var(--st-primary-color, #fe2c55);
  white-space: nowrap;
}
.tp-wheels-wrap {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 22px 10px 6px 10px;
  border-radius: 12px;
  background: var(--st-secondary-background-color, rgba(128, 128, 128, 0.08));
}
.tp-highlight-bar {
  position: absolute;
  left: 10px;
  right: 10px;
  top: calc(22px + 72px);
  height: 36px;
  border-radius: 8px;
  background: rgba(254, 44, 85, 0.12);
  border: 1px solid rgba(254, 44, 85, 0.35);
  pointer-events: none;
  box-sizing: border-box;
}
.tp-col-wrap {
  position: relative;
  flex: 1;
  min-width: 72px;
  display: flex;
  flex-direction: column;
  align-items: center;
}
.tp-col-label {
  position: absolute;
  top: -19px;
  font-size: 11px;
  opacity: 0.6;
  pointer-events: none;
}
.tp-colon {
  font-size: 20px;
  font-weight: 700;
  opacity: 0.75;
  margin-top: -2px;
  pointer-events: none;
  flex-shrink: 0;
}
.tp-wheel {
  width: 100%;
  height: 180px;
  overflow-y: auto;
  scroll-snap-type: y mandatory;
  scrollbar-width: none;
  -ms-overflow-style: none;
  position: relative;
  z-index: 2;
  mask-image: linear-gradient(to bottom, transparent 0%, black 26%, black 74%, transparent 100%);
  -webkit-mask-image: linear-gradient(to bottom, transparent 0%, black 26%, black 74%, transparent 100%);
}
.tp-wheel::-webkit-scrollbar {
  display: none;
}
.tp-spacer {
  height: 72px;
  flex-shrink: 0;
}
.tp-item {
  height: 36px;
  line-height: 36px;
  text-align: center;
  font-size: 17px;
  font-variant-numeric: tabular-nums;
  scroll-snap-align: center;
  cursor: pointer;
  opacity: 0.45;
  transition: transform 0.12s ease, opacity 0.12s ease, color 0.12s ease;
}
.tp-item:hover:not(.tp-disabled) {
  opacity: 0.85;
}
.tp-item.tp-selected {
  opacity: 1;
  font-size: 19px;
  font-weight: 700;
  color: var(--st-primary-color, #fe2c55);
}
.tp-item.tp-disabled {
  opacity: 0.18;
  cursor: not-allowed;
  text-decoration: line-through;
}
.tp-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-top: 8px;
  padding: 0 4px;
  font-size: 11px;
  opacity: 0.65;
  white-space: nowrap;
}
"""

_WHEEL_JS = """
export default function(component) {
  const { data, parentElement, setStateValue } = component;
  const ITEM_H = 36;
  const hourWheel = parentElement.querySelector('#tp-hour-wheel');
  const minWheel = parentElement.querySelector('#tp-min-wheel');
  const previewEl = parentElement.querySelector('#tp-preview');
  const tzEl = parentElement.querySelector('#tp-tz');

  const cfg = data || {};
  const minHour = Number.isInteger(cfg.min_hour) ? cfg.min_hour : 0;
  const minMinuteForMinHour = Number.isInteger(cfg.min_minute) ? cfg.min_minute : 0;
  let curHour = Number.isInteger(cfg.hour) ? cfg.hour : 0;
  let curMin = Number.isInteger(cfg.minute) ? cfg.minute : 0;
  if (tzEl) tzEl.textContent = cfg.tz_label || '';

  const pad2 = (n) => String(n).padStart(2, '0');

  const clampTime = (h, m) => {
    h = Math.max(0, Math.min(23, h));
    m = Math.max(0, Math.min(59, m));
    if (h < minHour) {
      h = minHour;
      m = Math.max(m, minMinuteForMinHour);
    } else if (h === minHour && m < minMinuteForMinHour) {
      m = minMinuteForMinHour;
    }
    return [h, m];
  };

  [curHour, curMin] = clampTime(curHour, curMin);

  const buildWheel = (wheelEl, count, isDisabledFn, onClickVal) => {
    wheelEl.innerHTML = '';
    const topSpacer = document.createElement('div');
    topSpacer.className = 'tp-spacer';
    wheelEl.appendChild(topSpacer);

    for (let i = 0; i < count; i++) {
      const el = document.createElement('div');
      el.className = 'tp-item';
      el.dataset.val = String(i);
      el.textContent = pad2(i);
      if (isDisabledFn(i)) {
        el.classList.add('tp-disabled');
      }
      el.addEventListener('click', () => {
        if (!el.classList.contains('tp-disabled')) {
          onClickVal(i);
        }
      });
      wheelEl.appendChild(el);
    }

    const botSpacer = document.createElement('div');
    botSpacer.className = 'tp-spacer';
    wheelEl.appendChild(botSpacer);
  };

  const refreshMinuteDisabled = () => {
    const items = minWheel.querySelectorAll('.tp-item');
    items.forEach((el) => {
      const v = Number(el.dataset.val);
      const disabled = curHour < minHour || (curHour === minHour && v < minMinuteForMinHour);
      el.classList.toggle('tp-disabled', disabled);
    });
  };

  const updateVisualSelection = () => {
    hourWheel.querySelectorAll('.tp-item').forEach((el) => {
      el.classList.toggle('tp-selected', Number(el.dataset.val) === curHour);
    });
    minWheel.querySelectorAll('.tp-item').forEach((el) => {
      el.classList.toggle('tp-selected', Number(el.dataset.val) === curMin);
    });
    if (previewEl) {
      previewEl.textContent = `${pad2(curHour)}:${pad2(curMin)}`;
    }
  };

  let emitTimer = null;
  let lastEmitted = `${pad2(curHour)}:${pad2(curMin)}`;
  const emitValue = (immediate = false) => {
    const formatted = `${pad2(curHour)}:${pad2(curMin)}`;
    if (formatted === lastEmitted) return;
    if (emitTimer) clearTimeout(emitTimer);
    const send = () => {
      lastEmitted = formatted;
      setStateValue('selected_time', formatted);
    };
    if (immediate) {
      send();
    } else {
      emitTimer = setTimeout(send, 180);
    }
  };

  const scrollToVal = (wheelEl, val, smooth = true) => {
    wheelEl.scrollTo({
      top: val * ITEM_H,
      behavior: smooth ? 'smooth' : 'auto',
    });
  };

  const applySelection = (h, m, smooth = true, immediateEmit = false) => {
    const [ch, cm] = clampTime(h, m);
    const hourChanged = ch !== curHour;
    curHour = ch;
    curMin = cm;
    if (hourChanged) refreshMinuteDisabled();
    scrollToVal(hourWheel, curHour, smooth);
    scrollToVal(minWheel, curMin, smooth);
    updateVisualSelection();
    emitValue(immediateEmit);
  };

  buildWheel(
    hourWheel,
    24,
    (h) => h < minHour,
    (h) => applySelection(h, curMin, true, true)
  );
  buildWheel(
    minWheel,
    60,
    (m) => curHour < minHour || (curHour === minHour && m < minMinuteForMinHour),
    (m) => applySelection(curHour, m, true, true)
  );

  // Initial scroll position without animation
  scrollToVal(hourWheel, curHour, false);
  scrollToVal(minWheel, curMin, false);
  updateVisualSelection();

  // Mouse wheel stepping directly over each number column (TikTok style)
  let hourWheelLock = 0;
  hourWheel.addEventListener('wheel', (e) => {
    e.preventDefault();
    e.stopPropagation();
    const now = performance.now();
    if (now - hourWheelLock < 55) return;
    hourWheelLock = now;
    const step = e.deltaY > 0 ? 1 : -1;
    applySelection(curHour + step, curMin, true, false);
  }, { passive: false });

  let minWheelLock = 0;
  minWheel.addEventListener('wheel', (e) => {
    e.preventDefault();
    e.stopPropagation();
    const now = performance.now();
    if (now - minWheelLock < 45) return;
    minWheelLock = now;
    const step = e.deltaY > 0 ? 1 : -1;
    applySelection(curHour, curMin + step, true, false);
  }, { passive: false });

  // Support touch/trackpad scrollbar drag snapping
  let scrollSyncTimer = null;
  const onNativeScroll = (isHour) => {
    if (scrollSyncTimer) clearTimeout(scrollSyncTimer);
    scrollSyncTimer = setTimeout(() => {
      const idx = Math.round((isHour ? hourWheel.scrollTop : minWheel.scrollTop) / ITEM_H);
      if (isHour) {
        if (idx !== curHour) applySelection(idx, curMin, true, false);
      } else {
        if (idx !== curMin) applySelection(curHour, idx, true, false);
      }
    }, 120);
  };
  hourWheel.addEventListener('scroll', () => onNativeScroll(true), { passive: true });
  minWheel.addEventListener('scroll', () => onNativeScroll(false), { passive: true });

  return () => {
    if (emitTimer) clearTimeout(emitTimer);
    if (scrollSyncTimer) clearTimeout(scrollSyncTimer);
  };
}
"""

_wheel_time_component = st.components.v2.component(
    "mpt_wheel_time_picker",
    html=_WHEEL_HTML,
    css=_WHEEL_CSS,
    js=_WHEEL_JS,
    isolate_styles=True,
)


def wheel_time_picker(
    label: str,
    value: time,
    *,
    key: str,
    min_hour: int = 0,
    min_minute: int = 0,
    tz_label: str = "",
) -> time:
    """
    渲染弹出式双滚轮时间选择器（00-23 : 00-59）。
    返回一个带选定 hour/minute 的 `datetime.time` 对象。
    """
    comp_key = f"{key}_wheel_comp"
    state_key = f"{key}_value"
    if state_key not in st.session_state:
        st.session_state[state_key] = (value.hour, value.minute)

    # 先从组件状态预同步，确保 popover 按钮标题在同一次 rerun 内立即显示最新时间
    existing_comp_state = st.session_state.get(comp_key)
    pre_selected = None
    if isinstance(existing_comp_state, dict):
        pre_selected = existing_comp_state.get("selected_time")
    elif existing_comp_state is not None:
        pre_selected = getattr(existing_comp_state, "selected_time", None)
    if isinstance(pre_selected, str) and ":" in pre_selected:
        try:
            ph, pm = pre_selected.split(":", 1)
            st.session_state[state_key] = (
                max(0, min(23, int(ph))),
                max(0, min(59, int(pm))),
            )
        except ValueError:
            pass

    cur_h, cur_m = st.session_state[state_key]

    # 若日期切到今天导致已存时间早于最小允许时间，自动前推到最小有效未来时间
    if cur_h < min_hour or (cur_h == min_hour and cur_m < min_minute):
        cur_h, cur_m = min_hour, min_minute
        st.session_state[state_key] = (cur_h, cur_m)

    if label:
        st.markdown(
            f"<div style='font-size:0.875rem; line-height:1.5; margin:0;'>{label}</div>",
            unsafe_allow_html=True,
        )
    short_tz = tz_label.split(" ")[0] if tz_label else ""
    with st.popover(f"🕐 {cur_h:02d}:{cur_m:02d}", use_container_width=True):
        st.markdown(
            """
            <style>
            div[data-testid="stPopoverBody"]:has(.tp-popover-scope) {
                width: 280px !important;
                min-width: 280px !important;
                max-width: 280px !important;
                padding: 12px 14px !important;
            }
            </style>
            <div class='tp-popover-scope' style='display:none;'></div>
            """,
            unsafe_allow_html=True,
        )
        result = _wheel_time_component(
            key=comp_key,
            data={
                "hour": cur_h,
                "minute": cur_m,
                "min_hour": min_hour,
                "min_minute": min_minute,
                "tz_label": short_tz,
            },
            on_selected_time_change=lambda: None,
        )
        selected_str = getattr(result, "selected_time", None)
        if isinstance(selected_str, str) and ":" in selected_str:
            try:
                h_str, m_str = selected_str.split(":", 1)
                new_h = max(0, min(23, int(h_str)))
                new_m = max(0, min(59, int(m_str)))
                if new_h < min_hour or (new_h == min_hour and new_m < min_minute):
                    new_h, new_m = min_hour, min_minute
                if (new_h, new_m) != (cur_h, cur_m):
                    st.session_state[state_key] = (new_h, new_m)
                    cur_h, cur_m = new_h, new_m
            except ValueError:
                pass

    return time(hour=cur_h, minute=cur_m)
