import asyncio
import subprocess
import sys
from datetime import datetime
import pandas as pd
import streamlit as st
from playwright.async_api import async_playwright

from combined_race_analyzer日別 import (
    get_race_list,
    scrape_and_analyze_race,
)

st.set_page_config(page_title="日別レース荒れ度アナライザー", layout="wide")
st.title("日別レース荒れ度アナライザー")

selected_date = st.date_input("対象日付を選択", value=datetime.now())
target_date_str = selected_date.strftime("%Y%m%d")
formatted_date = selected_date.strftime("%Y/%m/%d")


@st.cache_resource
def ensure_chromium_installed():
    subprocess.run(
        [sys.executable, "-m", "playwright", "install", "chromium"],
        check=True,
    )
    return True


async def run_analysis(date_str: str, disp_date: str, progress_bar, status_text, debug_logs):
    status_text.text("Playwright Chromium を確認中...")
    ensure_chromium_installed()

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        context = await browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            locale="ja-JP",
        )
        page = await context.new_page()

        status_text.text(f"{disp_date} のレース一覧を取得中...")
        races = await get_race_list(page, date_str, debug_logs=debug_logs)
        total = len(races)
        status_text.text(f"検出レース数: {total} 件")

        all_results = []
        for idx, race in enumerate(races, start=1):
            status_text.text(f"解析中 ({idx}/{total}): {race.get('場所')} {race.get('R')}R")
            res = await scrape_and_analyze_race(page, race, disp_date)
            all_results.append(res)
            progress_bar.progress(idx / max(total, 1))
            await asyncio.sleep(1.0)

        await browser.close()
    return all_results


if st.button("分析を実行", type="primary"):
    progress_bar = st.progress(0.0)
    status_text = st.empty()
    debug_logs = []

    try:
        results = asyncio.run(
            run_analysis(target_date_str, formatted_date, progress_bar, status_text, debug_logs)
        )
    except Exception as e:
        st.error(f"実行エラー: {e}")
        if debug_logs:
            st.code("\n".join(debug_logs), language="text")
        st.stop()

    if not results:
        st.warning(f"{formatted_date} の対象レースデータが見つかりませんでした。")
        with st.expander("デバッグログを表示", expanded=True):
            st.code("\n".join(debug_logs) if debug_logs else "ログなし", language="text")
        st.stop()

    df = pd.DataFrame(results)
    df["R_num"] = df["R"].str.replace("R", "", regex=False).astype(int)
    df = df.sort_values(by=["場所", "R_num"], ascending=[True, True]).drop(columns=["R_num"])

    tansho_cols = [f"単勝{i}人気" for i in range(1, 19)]
    target_columns = [
        "日付", "場所", "R", "レース名", "発走時刻", "購入時刻",
        "荒れ度", "荒れスコア", "馬番", "人気", "3連複払戻",
    ] + tansho_cols
    df_safe = df.reindex(columns=target_columns)

    status_text.text("完了しました。")
    st.dataframe(df_safe, use_container_width=True)

    tsv_data = df_safe.to_csv(sep="\t", index=False)
    st.subheader("TSV出力（コピー・ダウンロード用）")
    st.code(tsv_data, language="text")
    st.download_button(
        label="TSVファイルをダウンロード",
        data=tsv_data.encode("utf-8-sig"),
        file_name=f"race_analysis_{target_date_str}.tsv",
        mime="text/tab-separated-values",
    )