"""Streamlit widgets shared by workbench pages."""

import streamlit as st

from ..recordings import capture_mode


def capture_selector(store, key="capture_choice", closed=True, mode=None):
    captures = store.captures()
    if closed:
        captures = [c for c in captures if c["metadata"].get("status") in ("stopped", "error") and not c["error"]]
    if mode is not None:
        captures = [c for c in captures if capture_mode(c["metadata"]) == mode]
    if not captures:
        st.info("暂无可用采集。请先采集、导入，或在数据页创建合成示例。")
        return None
    return st.selectbox("采集记录", [c["key"] for c in captures], key=key)
