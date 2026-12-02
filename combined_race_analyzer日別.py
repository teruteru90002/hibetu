# ============================================================
# combined_race_analyzer日別.py (完全版・JS描画待機＆db.netkeibaフォールバック対応)
# ============================================================
import sys
import re
import asyncio
from datetime import datetime, timedelta
import requests
import pandas as pd
from bs4 import BeautifulSoup
from playwright.async_api import async_playwright
from typing import List, Dict

PLACE_CODE_MAP = {
    "01": "札幌", "02": "函館", "03": "福島", "04": "新潟", "05": "東京",
    "06": "中山", "07": "中京", "08": "京都", "09": "阪神", "10": "小倉"
}

# ============================================================
# スコアベースの荒れ度算出ロジック
# ============================================================
def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    """0～1の範囲に収める"""
    return max(low, min(high, value))

def calc_support_rates(odds: List[float]) -> List[float]:
    """
    単勝オッズから正規化した支持率を計算する。
    odds は人気順（低オッズ→高オッズ）で渡す。
    """
    inverse = [1.0 / x for x in odds if x > 0]
    total = sum(inverse)
    if total == 0:
        return [0.0 for _ in odds]
    return [x / total for x in inverse]

def calculate_race_features(odds: List[float]) -> Dict:
    """
    全出走馬の単勝オッズから特徴量を作る。
    """
    odds = sorted(odds)
    if len(odds) < 5:
        raise ValueError("最低5頭分の単勝オッズが必要です")
    support = calc_support_rates(odds)
    
    odds_1 = odds[0]
    odds_2 = odds[1]
    odds_3 = odds[2]
    odds_5 = odds[4]
    
    ratio_2_1 = odds_2 / odds_1 if odds_1 > 0 else 0
    ratio_3_1 = odds_3 / odds_1 if odds_1 > 0 else 0
    ratio_5_1 = odds_5 / odds_1 if odds_1 > 0 else 0
    
    support_1 = support[0] if len(support) > 0 else 0
    support_top2 = sum(support[:2])
    support_top3 = sum(support[:3])
    support_top5 = sum(support[:5])
    
    count_under5 = sum(x < 5 for x in odds)
    count_5_10 = sum(5 <= x < 10 for x in odds)
    count_10_20 = sum(10 <= x < 20 for x in odds)
    count_20_50 = sum(20 <= x < 50 for x in odds)
    count_over50 = sum(x >= 50 for x in odds)
    
    return {
        "出走頭数": len(odds),
        "1番人気オッズ": odds_1,
        "2番人気オッズ": odds_2,
        "3番人気オッズ": odds_3,
        "5番人気オッズ": odds_5,
        "2人気_1人気比": ratio_2_1,
        "3人気_1人気比": ratio_3_1,
        "5人気_1人気比": ratio_5_1,
        "1番人気支持率": support_1,
        "上位2頭支持率": support_top2,
        "上位3頭支持率": support_top3,
        "上位5頭支持率": support_top5,
        "5倍未満頭数": count_under5,
        "5_10倍頭数": count_5_10,
        "10_20倍頭数": count_10_20,
        "20_50倍頭数": count_20_50,
        "50倍以上頭数": count_over50,
    }

def calculate_rough_score(features: Dict) -> Dict:
    """
    特徴量から0～100の荒れスコアを計算する。
    数字が大きいほど荒れる想定。
    """
    score_odds1 = clamp((features["1番人気オッズ"] - 1.5) / (6.0 - 1.5))
    score_odds2 = clamp((features["2番人気オッズ"] - 3.0) / (10.0 - 3.0))
    score_odds3 = clamp((features["3番人気オッズ"] - 4.0) / (15.0 - 4.0))
    score_odds5 = clamp((features["5番人気オッズ"] - 6.0) / (25.0 - 6.0))
    odds_score = (
        score_odds1 * 8 +
        score_odds2 * 5 +
        score_odds3 * 4 +
        score_odds5 * 3
    )
    
    ratio21_score = 1 - clamp((features["2人気_1人気比"] - 1.0) / 2.0)
    ratio31_score = 1 - clamp((features["3人気_1人気比"] - 1.0) / 3.0)
    ratio51_score = 1 - clamp((features["5人気_1人気比"] - 1.0) / 5.0)
    ratio_score = (
        ratio21_score * 8 +
        ratio31_score * 7 +
        ratio51_score * 5
    )
    
    support1 = features["1番人気支持率"]
    support1_score = (1 - clamp((support1 - 0.15) / (0.40 - 0.15))) * 15
    
    top2_score = (1 - clamp((features["上位2頭支持率"] - 0.30) / (0.65 - 0.30)))
    top3_score = (1 - clamp((features["上位3頭支持率"] - 0.40) / (0.75 - 0.40)))
    top5_score = (1 - clamp((features["上位5頭支持率"] - 0.55) / (0.90 - 0.55)))
    concentration_score = (
        top2_score * 6 +
        top3_score * 8 +
        top5_score * 6
    )
    
    n = features["出走頭数"]
    if n > 0:
        middle_ratio = (
            features["5_10倍頭数"] +
            features["10_20倍頭数"] +
            features["20_50倍頭数"]
        ) / n
        favorite_ratio = features["5倍未満頭数"] / n
    else:
        middle_ratio = 0
        favorite_ratio = 0
        
    distribution_score = (
        clamp(middle_ratio / 0.60) * 15 +
        clamp((0.30 - favorite_ratio) / 0.30) * 5
    )
    
    horse_count_score = clamp((features["出走頭数"] - 10) / 8) * 5
    
    total_score = (
        odds_score +
        ratio_score +
        support1_score +
        concentration_score +
        distribution_score +
        horse_count_score
    )
    total_score = round(total_score, 1)
    
    if total_score < 30:
        category = "堅"
    elif total_score < 50:
        category = "並"
    elif total_score < 60:
        category = "小荒"
    elif total_score < 70:
        category = "中荒"
    else:
        category = "大荒"
        
    return {
        "荒れスコア": total_score,
        "荒れ度": category,
        "上位人気オッズ点": round(odds_score, 1),
        "オッズ比点": round(ratio_score, 1),
        "1番人気支持率点": round(support1_score, 1),
        "支持集中度点": round(concentration_score, 1),
        "オッズ分布点": round(distribution_score, 1),
        "出走頭数点": round(horse_count_score, 1),
    }

def analyze_race(odds: List[float]) -> Dict:
    features = calculate_race_features(odds)
    result = calculate_rough_score(features)
    return {
        **features,
        **result
    }

# ============================================================
# レース名・発走時刻・購入時刻の整形ヘルパー
# ============================================================
def clean_race_name(raw_name: str, race_no: int) -> str:
    if not raw_name:
        return "-"
    s = re.sub(r"[\s\u3000]+", " ", raw_name).strip()
    s = re.sub(rf"^0?{race_no}R\s*", "", s)
    s = re.sub(r"\d{1,2}:\d{2}発走.*$", "", s).strip()
    return s if s else "-"

def extract_start_time(text: str) -> str:
    if not text:
        return "-"
    m = re.search(r"([01]?\d|2[0-3]):([0-5]\d)", text)
    if m:
        hour = int(m.group(1))
        minute = m.group(2)
        return f"{hour:02d}:{minute}"
    return "-"

def calc_purchase_time(start_time: str, minutes_before: int = 10) -> str:
    if not start_time or start_time == "-":
        return "-"
    try:
        dt = datetime.strptime(start_time, "%H:%M") - timedelta(minutes=minutes_before)
        return dt.strftime("%H:%M")
    except ValueError:
        return "-"

# ============================================================
# レース一覧取得（レース名・発走時刻も取得 + requests対応）
# ============================================================
def get_race_list(date_str, debug_logs=None):
    races = {}
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        "Referer": "https://race.netkeiba.com/top/"
    }

    url_db = f"https://db.netkeiba.com/race/list/{date_str}/"
    try:
        resp = requests.get(url_db, headers=headers, timeout=20)
        resp.encoding = resp.apparent_encoding or "EUC-JP"
        content = resp.text
        if debug_logs is not None:
            debug_logs.append(f"db.netkeiba: status={resp.status_code}, len={len(content)}")
        soup = BeautifulSoup(content, "html.parser")
        for a in soup.find_all("a", href=re.compile(r"/race/\d{12}/")):
            href = a.get("href", "")
            match = re.search(r"/race/(\d{12})/", href)
            if match:
                race_id = match.group(1)
                p_code = race_id[4:6]
                if p_code in PLACE_CODE_MAP:
                    race_no = int(race_id[10:12])
                    if 1 <= race_no <= 12:
                        parent = a.find_parent(["li", "tr", "div", "dl"])
                        parent_text = parent.get_text(" ", strip=True) if parent else ""
                        link_text = a.get_text(" ", strip=True)

                        race_name = clean_race_name(link_text, race_no)
                        if race_name == "-" and parent:
                            name_el = parent.select_one(".RaceName, .race_name, a[title]")
                            if name_el:
                                candidate = name_el.get("title") or name_el.get_text(" ", strip=True)
                                race_name = clean_race_name(candidate, race_no)

                        start_time = extract_start_time(parent_text)
                        if start_time == "-":
                            start_time = extract_start_time(link_text)

                        if race_id not in races:
                            races[race_id] = {
                                "race_id": race_id,
                                "場所": PLACE_CODE_MAP[p_code],
                                "R": race_no,
                                "レース名": race_name,
                                "発走時刻": start_time,
                            }
                        else:
                            if races[race_id]["レース名"] == "-" and race_name != "-":
                                races[race_id]["レース名"] = race_name
                            if races[race_id]["発走時刻"] == "-" and start_time != "-":
                                races[race_id]["発走時刻"] = start_time
    except Exception as e:
        if debug_logs is not None:
            debug_logs.append(f"db.netkeiba error: {e}")

    url_race = f"https://race.netkeiba.com/top/race_list.html?kaisai_date={date_str}"
    try:
        resp = requests.get(url_race, headers=headers, timeout=20)
        resp.encoding = resp.apparent_encoding or "EUC-JP"
        content = resp.text
        if debug_logs is not None:
            debug_logs.append(f"race.netkeiba: status={resp.status_code}, len={len(content)}")
        soup = BeautifulSoup(content, "html.parser")
        for a in soup.find_all("a", href=re.compile(r"race_id=\d{12}")):
            href = a.get("href", "")
            match = re.search(r"race_id=(\d{12})", href)
            if match:
                race_id = match.group(1)
                p_code = race_id[4:6]
                if p_code in PLACE_CODE_MAP:
                    race_no = int(race_id[10:12])
                    if 1 <= race_no <= 12:
                        parent = a.find_parent(["li", "tr", "div", "dl"])
                        parent_text = parent.get_text(" ", strip=True) if parent else ""
                        link_text = a.get_text(" ", strip=True)

                        race_name = "-"
                        if parent:
                            name_el = parent.select_one(".RaceName, .race_name, .ItemTitle")
                            if name_el:
                                race_name = clean_race_name(name_el.get_text(" ", strip=True), race_no)
                        if race_name == "-":
                            race_name = clean_race_name(link_text, race_no)

                        start_time = "-"
                        if parent:
                            time_el = parent.select_one(".RaceTime, .race_time, .Time")
                            if time_el:
                                start_time = extract_start_time(time_el.get_text(" ", strip=True))
                        if start_time == "-":
                            start_time = extract_start_time(parent_text)
                        if start_time == "-":
                            start_time = extract_start_time(link_text)

                        if race_id not in races:
                            races[race_id] = {
                                "race_id": race_id,
                                "場所": PLACE_CODE_MAP[p_code],
                                "R": race_no,
                                "レース名": race_name,
                                "発走時刻": start_time,
                            }
                        else:
                            if races[race_id]["レース名"] == "-" and race_name != "-":
                                races[race_id]["レース名"] = race_name
                            if races[race_id]["発走時刻"] == "-" and start_time != "-":
                                races[race_id]["発走時刻"] = start_time
    except Exception as e:
        if debug_logs is not None:
            debug_logs.append(f"race.netkeiba error: {e}")

    return sorted(list(races.values()), key=lambda x: (x["場所"], x["R"]))

# ============================================================
# db.netkeiba からの確定オッズ・結果フォールバック取得 (requests)
# ============================================================
def fetch_db_fallback(race_id: str, race_no: int) -> Dict:
    """
    race.netkeiba側で取得できなかった場合（過去レース・確定後など）に
    db.netkeiba.com/race/{race_id}/ から単勝オッズ・着順・3連複払戻を取得する
    """
    fallback = {
        "pairs": [],
        "h1": None, "h2": None, "h3": None,
        "p1": None, "p2": None, "p3": None,
        "payout": None,
        "raceName": None,
        "raceData": None,
    }
    url = f"https://db.netkeiba.com/race/{race_id}/"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    }
    try:
        resp = requests.get(url, headers=headers, timeout=15)
        if resp.status_code != 200:
            return fallback
        resp.encoding = resp.apparent_encoding or "EUC-JP"
        soup = BeautifulSoup(resp.text, "html.parser")

        name_el = soup.select_one(".racedata h1, .data_intro h1")
        if name_el:
            fallback["raceName"] = clean_race_name(name_el.get_text(" ", strip=True), race_no)
        data_el = soup.select_one(".racedata p, .data_intro p")
        if data_el:
            fallback["raceData"] = data_el.get_text(" ", strip=True)

        result_table = soup.select_one("table.race_table_01")
        if result_table:
            headers_th = [th.get_text(strip=True) for th in result_table.select("tr th")]
            idx_rank = next((i for i, h in enumerate(headers_th) if "着順" in h), 0)
            idx_umaban = next((i for i, h in enumerate(headers_th) if h == "馬番"), 2)
            idx_odds = next((i for i, h in enumerate(headers_th) if h == "単勝"), -1)
            idx_pop = next((i for i, h in enumerate(headers_th) if "人気" in h), -1)

            for tr in result_table.select("tr")[1:]:
                tds = tr.select("td")
                if len(tds) <= max(idx_rank, idx_umaban):
                    continue
                rank_txt = tds[idx_rank].get_text(strip=True)
                umaban_txt = tds[idx_umaban].get_text(strip=True)
                if not umaban_txt.isdigit():
                    continue
                umaban = int(umaban_txt)

                pop_txt = tds[idx_pop].get_text(strip=True) if 0 <= idx_pop < len(tds) else ""
                if rank_txt in ("1", "2", "3"):
                    fallback[f"h{rank_txt}"] = str(umaban)
                    if pop_txt.isdigit():
                        fallback[f"p{rank_txt}"] = pop_txt

                if 0 <= idx_odds < len(tds):
                    odds_txt = tds[idx_odds].get_text(strip=True)
                    if re.match(r"^\d+\.\d+$", odds_txt):
                        odds_val = float(odds_txt)
                        if 1.0 <= odds_val < 9999.0:
                            fallback["pairs"].append({"umaban": umaban, "odds": odds_val})

        for tr in soup.select("table.pay_table_01 tr"):
            th = tr.select_one("th")
            if th and re.search(r"(3連複|三連複)", th.get_text(strip=True)):
                tds = tr.select("td")
                if len(tds) >= 2:
                    pay_txt = tds[1].get_text(" ", strip=True)
                    m = re.search(r"([\d,]+)", pay_txt)
                    if m:
                        fallback["payout"] = m.group(1).replace(",", "")
                break
    except Exception:
        pass
    return fallback

# ============================================================
# 単勝オッズ解析＆結果取得の統合関数
# ============================================================
async def scrape_and_analyze_race(page, race, formatted_date):
    race_id = race["race_id"]
    place_str = race.get("場所")
    race_no = race.get("R")
    race_name = race.get("レース名") or "-"
    start_time = race.get("発走時刻") or "-"

    # 1. 単勝オッズの取得 (race.netkeiba.com/odds/index.html?type=b1)
    t_url = f"https://race.netkeiba.com/odds/index.html?type=b1&race_id={race_id}"
    tansho_pairs = []
    try:
        await page.goto(t_url, wait_until="domcontentloaded", timeout=25000)
        # JSによってオッズの数値（例: 2.8）が実際に描画されるまで最大8秒待機
        try:
            await page.wait_for_function(
                r"""() => {
                    const els = document.querySelectorAll("td.Odds, td.Odds_Value, span[id^='odds-'], td[class*='Odds']");
                    for (const el of els) {
                        if (/^\d+\.\d+$/.test(el.innerText.trim())) return true;
                    }
                    return false;
                }""",
                timeout=8000
            )
        except Exception:
            await asyncio.sleep(1.5)

        meta_odds_page = await page.evaluate(r"""() => {
            const nameEl = document.querySelector('.RaceName, .race_name');
            const dataEl = document.querySelector('.RaceData01, .race_data_01');
            return {
                raceName: nameEl ? nameEl.innerText.trim() : '',
                raceData: dataEl ? dataEl.innerText.trim() : ''
            };
        }""")
        if meta_odds_page:
            if race_name == "-" and meta_odds_page.get("raceName"):
                race_name = clean_race_name(meta_odds_page["raceName"], race_no)
            if start_time == "-" and meta_odds_page.get("raceData"):
                start_time = extract_start_time(meta_odds_page["raceData"])

        tansho_pairs = await page.evaluate(r"""() => {
            const list = [];
            const rows = document.querySelectorAll('table tr');
            rows.forEach(row => {
                const oddsCell = row.querySelector("td.Odds, td.Odds_Value, span[id^='odds-'], td[class*='Odds']");
                if (!oddsCell) return;
                
                const oddsText = oddsCell.innerText.trim();
                if (!/^\d+\.\d+$/.test(oddsText)) return;
                const odds = parseFloat(oddsText);
                if (odds < 1.0 || odds >= 9999.0) return;

                let umaban = null;

                // 1. id属性 (例: odds-1_06, odds-06 など) の末尾の数字から馬番を特定
                const checkIds = [
                    oddsCell.id || '',
                    (oddsCell.querySelector('[id]') || {}).id || '',
                    (oddsCell.closest('[id]') || {}).id || ''
                ];
                for (const idStr of checkIds) {
                    if (!idStr) continue;
                    const m = idStr.match(/_(\d{1,2})$/) || idStr.match(/odds[-_](\d{1,2})$/i);
                    if (m) {
                        const val = parseInt(m[1], 10);
                        if (val >= 1 && val <= 28) {
                            umaban = val;
                            break;
                        }
                    }
                }

                // 2. Umaban クラスを持つ要素から取得
                if (!umaban) {
                    const umabanCell = row.querySelector("td.Umaban, th.Umaban, span.Umaban, td[class*='Umaban']");
                    if (umabanCell) {
                        const val = parseInt(umabanCell.innerText.trim(), 10);
                        if (!isNaN(val) && val >= 1 && val <= 28) {
                            umaban = val;
                        }
                    }
                }

                // 3. 枠番・馬番が並んでいる場合、2番目の数値を馬番として取得（1つだけならそれを採用）
                if (!umaban) {
                    const nums = [];
                    const cells = row.querySelectorAll('td, th');
                    for (const cell of cells) {
                        const t = cell.innerText.trim();
                        if (/^([1-9]|[1-2][0-8])$/.test(t)) {
                            nums.push(parseInt(t, 10));
                        }
                        if (nums.length >= 2) break;
                    }
                    if (nums.length >= 2) {
                        umaban = nums[1];
                    } else if (nums.length === 1) {
                        umaban = nums[0];
                    }
                }

                if (umaban && odds) {
                    list.push({umaban: umaban, odds: odds});
                }
            });
            return list;
        }""")
    except Exception:
        pass

    # 2. レース結果（馬番、人気、3連複払戻）＋レース名・発走時刻補完の取得
    result_data = {
        "h1": None, "h2": None, "h3": None,
        "p1": None, "p2": None, "p3": None,
        "payout": None,
        "raceName": None,
        "raceData": None,
    }
    result_url = f"https://race.netkeiba.com/race/result.html?race_id={race_id}"
    try:
        await page.goto(result_url, wait_until="domcontentloaded", timeout=25000)
        await asyncio.sleep(0.8)

        extracted = await page.evaluate(r"""() => {
            const data = {
                h1:null,p1:null,h2:null,p2:null,h3:null,p3:null,
                payout:null,raceName:null,raceData:null
            };
            const norm = s => (s || '').replace(/[\s\u3000]/g, '').trim();

            const nameEl = document.querySelector('.RaceName, .race_name');
            const dataEl = document.querySelector('.RaceData01, .race_data_01');
            if (nameEl) data.raceName = nameEl.innerText.trim();
            if (dataEl) data.raceData = dataEl.innerText.trim();

            const table = document.querySelector('#All_Result_Table')
                || document.querySelector('table.ResultTableWrap table')
                || document.querySelector('table.RaceTable01.ResultRefund')
                || document.querySelector('table.RaceTable01');

            if (table) {
                const headers = Array.from(table.querySelectorAll('thead th, tr:first-child th')).map(th => norm(th.innerText));
                const idxRank = headers.findIndex(h => h.includes('着順'));
                const idxHorse = headers.findIndex(h => h === '馬番');
                const idxPopular = headers.findIndex(h => h === '人気' || h.includes('人気'));
                for (const row of table.querySelectorAll('tbody tr, tr')) {
                    const cells = Array.from(row.querySelectorAll('td'));
                    if (!cells.length) continue;
                    const get = i => i >= 0 && cells[i] ? norm(cells[i].innerText) : '';
                    const rankText = get(idxRank);
                    const rankMatch = rankText.match(/^(1|2|3)$/);
                    if (!rankMatch) continue;
                    const rank = rankMatch[1];
                    const horse = get(idxHorse);
                    const popular = get(idxPopular);
                    if (!/^\d+$/.test(horse)) continue;
                    data['h'+rank] = horse;
                    data['p'+rank] = /^\d+$/.test(popular) ? popular : null;
                }
            }

            for (const row of document.querySelectorAll('tr')) {
                const cells = Array.from(row.querySelectorAll('th,td'));
                if (!cells.length) continue;
                const labelIndex = cells.findIndex(c => /^(3連複|三連複)$/.test(norm(c.innerText)));
                if (labelIndex < 0) continue;
                const candidates = cells.slice(labelIndex + 1).map(c => norm(c.innerText));
                for (const value of candidates) {
                    const m = value.match(/([\d,]+)円/);
                    if (m) { data.payout = m[1].replace(/,/g, ''); break; }
                }
                if (data.payout !== null) break;
            }
            return data;
        }""")
        if extracted:
            result_data.update(extracted)
    except Exception:
        pass

    # 3. オッズや結果が不足している場合は db.netkeiba.com からフォールバック取得
    if len(tansho_pairs) < 5 or not result_data.get("h1") or start_time == "-":
        fb = await asyncio.to_thread(fetch_db_fallback, race_id, race_no)
        if len(tansho_pairs) < 5 and len(fb["pairs"]) >= 5:
            tansho_pairs = fb["pairs"]
        for k in ("h1", "h2", "h3", "p1", "p2", "p3", "payout"):
            if not result_data.get(k) and fb.get(k):
                result_data[k] = fb[k]
        if race_name == "-" and fb.get("raceName"):
            race_name = fb["raceName"]
        if start_time == "-" and fb.get("raceData"):
            start_time = extract_start_time(fb["raceData"])

    # 4. それでも発走時刻やレース名が無い場合は出馬表ページ(shutuba.html)から補完
    if start_time == "-" or race_name == "-":
        shutuba_url = f"https://race.netkeiba.com/race/shutuba.html?race_id={race_id}"
        try:
            await page.goto(shutuba_url, wait_until="domcontentloaded", timeout=20000)
            meta_shutuba = await page.evaluate(r"""() => {
                const nameEl = document.querySelector('.RaceName, .race_name');
                const dataEl = document.querySelector('.RaceData01, .race_data_01');
                return {
                    raceName: nameEl ? nameEl.innerText.trim() : '',
                    raceData: dataEl ? dataEl.innerText.trim() : ''
                };
            }""")
            if meta_shutuba:
                if race_name == "-" and meta_shutuba.get("raceName"):
                    race_name = clean_race_name(meta_shutuba["raceName"], race_no)
                if start_time == "-" and meta_shutuba.get("raceData"):
                    start_time = extract_start_time(meta_shutuba["raceData"])
        except Exception:
            pass

    # オッズ昇順、同オッズの場合は馬番昇順でソートして重複を排除
    unique_sorted_pairs = []
    sorted_pairs = sorted(tansho_pairs, key=lambda x: (x["odds"], x["umaban"]))
    seen_umaban = set()
    for p in sorted_pairs:
        if p["umaban"] not in seen_umaban:
            seen_umaban.add(p["umaban"])
            unique_sorted_pairs.append(p)

    sorted_tansho = [p["odds"] for p in unique_sorted_pairs]
    
    roughness = "データ不足"
    rough_score = 0.0
    if len(sorted_tansho) >= 5:
        try:
            analysis = analyze_race(sorted_tansho)
            roughness = analysis["荒れ度"]
            rough_score = analysis["荒れスコア"]
        except Exception:
            pass

    tansho_popularity_dict = {}
    for i in range(1, 19):
        key_name = f"単勝{i}人気"
        if i <= len(unique_sorted_pairs):
            p = unique_sorted_pairs[i-1]
            tansho_popularity_dict[key_name] = f"{p['umaban']}({p['odds']})"
        else:
            tansho_popularity_dict[key_name] = "-"

    if race_name == "-" and result_data.get("raceName"):
        race_name = clean_race_name(result_data["raceName"], race_no)
    if start_time == "-" and result_data.get("raceData"):
        start_time = extract_start_time(result_data["raceData"])

    purchase_time = calc_purchase_time(start_time, minutes_before=10)

    h1 = str(int(result_data["h1"])) if result_data.get("h1") and str(result_data["h1"]).isdigit() else (result_data.get("h1") or "-")
    h2 = str(int(result_data["h2"])) if result_data.get("h2") and str(result_data["h2"]).isdigit() else (result_data.get("h2") or "-")
    h3 = str(int(result_data["h3"])) if result_data.get("h3") and str(result_data["h3"]).isdigit() else (result_data.get("h3") or "-")
    
    p1 = str(int(result_data["p1"])) if result_data.get("p1") and str(result_data["p1"]).isdigit() else (result_data.get("p1") or "-")
    p2 = str(int(result_data["p2"])) if result_data.get("p2") and str(result_data["p2"]).isdigit() else (result_data.get("p2") or "-")
    p3 = str(int(result_data["p3"])) if result_data.get("p3") and str(result_data["p3"]).isdigit() else (result_data.get("p3") or "-")

    res_dict = {
        "日付": formatted_date,
        "場所": place_str,
        "R": f"{race_no}R",
        "レース名": race_name,
        "発走時刻": start_time,
        "購入時刻": purchase_time,
        "荒れ度": roughness,
        "荒れスコア": rough_score,
        "馬番": f"{h1},{h2},{h3}",
        "人気": f"{p1},{p2},{p3}",
        "3連複払戻": result_data.get("payout") or "-",
    }
    res_dict.update(tansho_popularity_dict)
    return res_dict

# ============================================================
# CLI用メイン処理
# ============================================================
async def main(target_date_str: str, formatted_date: str):
    print("============================================================")
    print(" 日別データ画面出力スクリプトを実行中...")
    print("============================================================")

    races = get_race_list(target_date_str)
    print(f"[{formatted_date}] 検出レース数: {len(races)}")

    all_results = []
    if races:
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=True,
                args=["--disable-blink-features=AutomationControlled"]
            )
            context = await browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
                locale="ja-JP",
                timezone_id="Asia/Tokyo"
            )
            await context.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
            )
            page = await context.new_page()

            for r in races:
                res = await scrape_and_analyze_race(page, r, formatted_date)
                all_results.append(res)
                await asyncio.sleep(1.5)

            await browser.close()

    if not all_results:
        print(f"指定された日付 ({formatted_date}) のレース結果データが見つかりませんでした。")
        return

    df = pd.DataFrame(all_results)
    df["R_num"] = df["R"].str.replace("R", "").astype(int)
    df = df.sort_values(by=["場所", "R_num"], ascending=[True, True])
    df = df.drop(columns=["R_num"])

    tansho_cols = [f"単勝{i}人気" for i in range(1, 19)]
    target_columns = [
        "日付", "場所", "R", "レース名", "発走時刻", "購入時刻",
        "荒れ度", "荒れスコア", "馬番", "人気", "3連複払戻"
    ] + tansho_cols
    
    df_safe = df.reindex(columns=target_columns)

    print("\n============================================================")
    print(" 処理結果（画面出力）")
    print("============================================================")
    print(df_safe.to_csv(sep='\t', index=False))
    print("============================================================")
    print(" 処理が完了しました。")
    print("============================================================")

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1].strip():
        target_input = sys.argv[1].strip().replace("-", "").replace("/", "")
    else:
        print("============================================================")
        print(" 対象の「日付」を入力してください。")
        print(" ※何も入力せずにEnterを押すと「今日」が対象になります。")
        print("============================================================")
        target_input = input("日付を入力 (YYYYMMDD): ").strip().replace("-", "").replace("/", "")

    if not target_input:
        target_date_str = datetime.now().strftime("%Y%m%d")
    else:
        target_date_str = target_input

    try:
        target_dt = datetime.strptime(target_date_str, "%Y%m%d")
        formatted_date = target_dt.strftime("%Y/%m/%d")
    except ValueError:
        print(f"エラー: 日付の形式が正しくありません ({target_date_str})。YYYYMMDD 形式で指定してください。", file=sys.stderr)
        sys.exit(1)

    print(f"対象日付: {formatted_date} ({target_date_str}) で処理を開始します。")
    try:
        asyncio.run(main(target_date_str, formatted_date))
    except Exception as e:
        print(f"\n[ERROR] 実行中にエラーが発生しました: {e}", file=sys.stderr)