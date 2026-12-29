import json
import math
import os
import re
import time
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Literal, Set, Tuple

import requests
from flask import Flask, jsonify, request

app = Flask(__name__)

DEFAULT_API_KEY = os.environ.get("FOOTBALL_DATA_API_KEY", "6b0a71bd98f343359c26266972effd19")
DEFAULT_TARIH = "20.12.2026"
DEFAULT_GUN_PENCERESI_7G = 7
DEFAULT_TUZAK_ESIGI = 52
DEFAULT_BACKTEST_V94 = 220

LIG_SECENEKLERI = [
    ("Otomatik (AUTO)", "AUTO"),
    ("İngiltere Premier Ligi (PL)", "PL"),
    ("İtalya Serie A (SA)", "SA"),
    ("İspanya La Liga (PD)", "PD"),
    ("Almanya Bundesliga (BL1)", "BL1"),
    ("Fransa Ligue 1 (FL1)", "FL1"),
    ("Hollanda Eredivisie (DED)", "DED"),
    ("Portekiz Liga (PPL)", "PPL"),
    ("İngiltere Championship (ELC)", "ELC"),
    ("UEFA Şampiyonlar Ligi (CL)", "CL"),
]
VALID_LIG_CODES = {c for _, c in LIG_SECENEKLERI}
FREE_CODES = ["SA", "FL1", "PL", "PD", "BL1", "DED", "PPL", "ELC", "CL"]

CACHE_FILE = os.environ.get("FD_CACHE_FILE", "/tmp/fd_matches_cache.json")
SHARED_MEM_CACHE: Dict[str, List[dict]] = {}
RUN_CACHE: Dict[Tuple[str, int, bool], Tuple[List[dict], str]] = {}
EKSIK_7G_CACHE: Dict[str, str] = {}
SHARED_SESSION = requests.Session()
TR_TZ = timezone(timedelta(hours=3))


@dataclass(frozen=True)
class Match:
    match_date: date
    home: str
    away: str
    ht_home: int
    ht_away: int
    ft_home: int
    ft_away: int


def _parse_pair(raw: str) -> Tuple[str, str]:
    parts = re.split(r"\s*(?:/|-|–|—|vs\.?)\s*", (raw or "").strip(), maxsplit=1, flags=re.IGNORECASE)
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return "Napoli", "Lecce"
    return parts[0].strip(), parts[1].strip()


def _parse_date(v: str) -> date:
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime((v or "").strip(), fmt).date()
        except ValueError:
            continue
    raise ValueError("Tarih formatı GG.AA.YYYY olmalı.")


def _utc_to_tr_date_saat(utc_str: str) -> Tuple[str, str]:
    if not utc_str:
        return "", ""
    try:
        dt = datetime.fromisoformat(utc_str.replace("Z", "+00:00")).astimezone(TR_TZ)
        return dt.date().isoformat(), dt.strftime("%H:%M")
    except Exception:
        return str(utc_str)[:10], ""


def _strip_diacritics(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    no_marks = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return (
        no_marks.replace("ı", "i").replace("İ", "I")
        .replace("ğ", "g").replace("Ğ", "G")
        .replace("ü", "u").replace("Ü", "U")
        .replace("ş", "s").replace("Ş", "S")
        .replace("ö", "o").replace("Ö", "O")
        .replace("ç", "c").replace("Ç", "C")
    )


def _short_name(name: str) -> str:
    s = re.sub(
        r"\b(FC|AFC|Town|Hotspur|United|City|Club|SC|CF|OGC|RC|Olympique|Stade|ES|AC|SCO|AJ|AS|US|SS|SV|VfB|TSG|Albion)\b",
        " ", name, flags=re.IGNORECASE,
    )
    cleaned = " ".join(s.split()).strip() or name
    low = _strip_diacritics(name).lower()
    if _strip_diacritics(cleaned).lower() == "manchester":
        return "Man City" if "city" in low else "Man Utd"
    return cleaned


def _norm_simple(name: str) -> str:
    s = _strip_diacritics(_short_name(name)).lower()
    s = re.sub(r"['’`][a-z0-9]+", " ", s)
    return " ".join(re.sub(r"[^a-z0-9\s]", " ", s).split())


def _norm_key(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", _strip_diacritics(s or "").lower())


def _exact_match(team: str, q: str) -> bool:
    t, qn = _norm_simple(team), _norm_simple(q)
    if not t or not qn:
        return False
    if t == qn or re.search(rf"\b{re.escape(qn)}\b", t) or re.search(rf"\b{re.escape(t)}\b", qn):
        return True
    qt = [w for w in qn.split() if len(w) >= 4]
    return any(w in tt for w in qt for tt in t.split())


def _dicts_to_matches(rows: List[dict]) -> List[Match]:
    return [
        Match(date.fromisoformat(r["d"]), r["h"], r["a"], r["hth"], r["hta"], r["fth"], r["fta"])
        for r in rows
        if r.get("status", "FINISHED") == "FINISHED" and r.get("fth") is not None and r.get("fta") is not None
    ]


def _load_disk_cache(force_refresh: bool) -> Dict[str, List[dict]]:
    if not force_refresh and SHARED_MEM_CACHE:
        return SHARED_MEM_CACHE
    if not force_refresh and os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                SHARED_MEM_CACHE.clear()
                SHARED_MEM_CACHE.update(json.load(f))
        except Exception:
            pass
    return SHARED_MEM_CACHE


def _save_disk_cache() -> None:
    try:
        os.makedirs(os.path.dirname(CACHE_FILE) or ".", exist_ok=True)
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(SHARED_MEM_CACHE, f)
    except Exception:
        pass


def _request_matches_raw(code: str, headers: dict, season_year: int, force_refresh: bool) -> Tuple[List[dict], List[Match], str]:
    run_key = (code, season_year, force_refresh)
    if run_key in RUN_CACHE:
        rows, tag = RUN_CACHE[run_key]
        return rows, _dicts_to_matches(rows), tag

    cache = _load_disk_cache(force_refresh)
    key = f"{code}_{season_year}"
    if not force_refresh and key in cache and cache[key]:
        rows = cache[key]
        RUN_CACHE[run_key] = (rows, "CACHE")
        return rows, _dicts_to_matches(rows), "CACHE"

    url = f"https://api.football-data.org/v4/competitions/{code}/matches"
    last_err = "boş"
    for params in ({"season": season_year}, {}, {"season": season_year - 1}):
        try:
            r = SHARED_SESSION.get(url, headers=headers, params=params, timeout=12)
        except Exception as e:
            last_err = type(e).__name__
            continue
        if r.status_code == 200:
            rows = []
            for item in r.json().get("matches", []):
                utc_str = str(item.get("utcDate", ""))
                d_tr, saat_tr = _utc_to_tr_date_saat(utc_str)
                if not d_tr:
                    continue
                ft = item.get("score", {}).get("fullTime", {}) or {}
                ht = item.get("score", {}).get("halfTime", {}) or {}
                fth, fta = ft.get("home"), ft.get("away")
                rows.append({
                    "id": item.get("id"),
                    "status": item.get("status", ""),
                    "d": d_tr,
                    "saat": saat_tr,
                    "h": item["homeTeam"]["name"],
                    "a": item["awayTeam"]["name"],
                    "hth": int(ht.get("home") or 0),
                    "hta": int(ht.get("away") or 0),
                    "fth": int(fth) if fth is not None else None,
                    "fta": int(fta) if fta is not None else None,
                })
            if rows:
                SHARED_MEM_CACHE[key] = rows
                _save_disk_cache()
                RUN_CACHE[run_key] = (rows, "OK")
                return rows, _dicts_to_matches(rows), "OK"
            last_err = "boş"
        elif r.status_code == 429:
            last_err = "429"
            time.sleep(2.5)
        else:
            last_err = str(r.status_code)
            break
    RUN_CACHE[run_key] = ([], last_err)
    return [], [], last_err


def _load_day_matches(api_key: str, lig_kodu: str, target_day: date, force_refresh: bool) -> Tuple[List[dict], str]:
    key = (api_key or "").strip()
    if not key:
        return [], "API_KEY boş"
    season_year = target_day.year if target_day.month >= 7 else target_day.year - 1
    headers = {"X-Auth-Token": key}
    req = (lig_kodu or "AUTO").strip().upper()
    codes = FREE_CODES if req in ("AUTO", "ALL") else [req]
    collected, tags = [], []
    for idx, code in enumerate(codes):
        rows, _, tag = _request_matches_raw(code, headers, season_year, force_refresh)
        tags.append(f"{code}:{tag}")
        for r in rows:
            if r.get("d") == target_day.isoformat():
                item = dict(r)
                item["_code"] = code
                collected.append(item)
        if req not in ("AUTO", "ALL"):
            break
        if tag not in ("CACHE", "400", "403", "404") and idx < len(codes) - 1:
            time.sleep(0.4)
    return collected, " | ".join(tags)


def _fetch_league(api_key: str, lig_kodu: str, cutoff: date, q_a: str, q_b: str, force_refresh: bool):
    key = (api_key or "").strip()
    if not key:
        raise RuntimeError("API_KEY boş.")
    season_year = cutoff.year if cutoff.month >= 7 else cutoff.year - 1
    headers = {"X-Auth-Token": key}
    req = (lig_kodu or "").strip().upper()
    codes = [req] if req not in ("", "AUTO", "ALL") else FREE_CODES
    logs = []
    for i, code in enumerate(codes):
        _, ms, status = _request_matches_raw(code, headers, season_year, force_refresh)
        logs.append(f"{code}:{status}")
        if ms:
            teams = sorted({m.home for m in ms} | {m.away for m in ms})
            a = next((t for t in teams if _exact_match(t, q_a)), None)
            b = next((t for t in teams if t != a and _exact_match(t, q_b)), None)
            if a and b:
                return ms, code, a, b, " | ".join(logs)
        if status not in ("CACHE", "400", "403", "404") and i < len(codes) - 1:
            time.sleep(0.8)
    raise ValueError(f"Eşleşme bulunamadı ({q_a}/{q_b}). API: {' | '.join(logs)}")


def _pois_pmf(k: int, lam: float) -> float:
    return math.exp(-lam) * (lam ** k) / math.factorial(k)


def _outcome_for(m: Match, team: str) -> str:
    gf, ga = (m.ft_home, m.ft_away) if m.home == team else (m.ft_away, m.ft_home)
    return "G" if gf > ga else ("M" if gf < ga else "B")


def _opponents_of(matches: List[Match], team: str) -> Set[str]:
    return {m.away if m.home == team else m.home for m in matches if team in (m.home, m.away)}


def _common_opp_signal(matches: List[Match], team_a: str, team_b: str, league_x: float) -> Tuple[int, float, float, str]:
    ops = sorted(_opponents_of(matches, team_a) & _opponents_of(matches, team_b))
    if not ops:
        return 0, league_x, 0.0, "Ortak rakip: 0"
    sims, x_hits, pairs = [], 0, 0
    for opp in ops:
        ma = [m for m in matches if {m.home, m.away} == {team_a, opp}]
        mb = [m for m in matches if {m.home, m.away} == {team_b, opp}]
        for x in ma:
            for y in mb:
                pairs += 1
                oa, ob = _outcome_for(x, team_a), _outcome_for(y, team_b)
                gda = (x.ft_home - x.ft_away) if x.home == team_a else (x.ft_away - x.ft_home)
                gdb = (y.ft_home - y.ft_away) if y.home == team_b else (y.ft_away - y.ft_home)
                if oa == "B" and ob == "B":
                    x_hits += 1
                    sims.append(100.0)
                elif oa == ob and gda == gdb:
                    sims.append(80.0)
                elif abs(gda - gdb) <= 1:
                    sims.append(62.0)
                elif oa == ob:
                    sims.append(50.0)
                else:
                    sims.append(18.0)
    if not pairs:
        return len(ops), league_x, 0.0, "Ortak rakip çifti yok"
    raw_x = 0.35 * (sum(sims) / pairs) + 0.65 * ((x_hits / pairs) * 100.0)
    conf = min(1.0, pairs / 8.0)
    val = round(conf * raw_x + (1.0 - conf) * league_x, 1)
    return len(ops), val, round(conf * 100.0, 0), f"Ortak: {len(ops)} • Çift: {pairs} • Güven: %{conf*100:.0f}"


def _render_radar1(
    raw: List[Match], filtered: List[Match], code: str, a: str, b: str, cutoff: date,
    eksik_notu: str, gun_penceresi: int, o1: float, ox: float, o2: float,
    kritik_eksik: bool, son_7_kural: bool, tuzak_esigi: int, backtest_n: int,
) -> str:
    tot_m = max(1, len(filtered))
    league_x = (sum(1 for m in filtered if m.ft_home == m.ft_away) / tot_m) * 100.0
    league_home_g = max(0.75, sum(m.ft_home for m in filtered) / tot_m)
    league_away_g = max(0.60, sum(m.ft_away for m in filtered) / tot_m)
    league_g = 0.5 * (league_home_g + league_away_g)

    def dc_full(lam_a, lam_b, rho=-0.11, max_g=6):
        p_h = p_d = p_a = p_btts = p_u25 = p_11_22 = p_00_11_22 = 0.0
        cells = []
        for i in range(max_g + 1):
            for j in range(max_g + 1):
                base = _pois_pmf(i, lam_a) * _pois_pmf(j, lam_b)
                tau = 1.0
                if i == 0 and j == 0:
                    tau = max(0.05, 1.0 - lam_a * lam_b * rho)
                elif i == 0 and j == 1:
                    tau = max(0.05, 1.0 + lam_a * rho)
                elif i == 1 and j == 0:
                    tau = max(0.05, 1.0 + lam_b * rho)
                elif i == 1 and j == 1:
                    tau = max(0.05, 1.0 - rho)
                p = base * tau
                cells.append((f"{i}-{j}", p))
                if i > j:
                    p_h += p
                elif i == j:
                    p_d += p
                else:
                    p_a += p
                if i > 0 and j > 0:
                    p_btts += p
                if (i + j) <= 2:
                    p_u25 += p
                if (i == 1 and j == 1) or (i == 2 and j == 2):
                    p_11_22 += p
                if (i == 0 and j == 0) or (i == 1 and j == 1) or (i == 2 and j == 2):
                    p_00_11_22 += p
        tot = max(p_h + p_d + p_a, 1e-12)
        return {
            "p1": (p_h / tot) * 100.0, "px": (p_d / tot) * 100.0, "p2": (p_a / tot) * 100.0,
            "btts": (p_btts / tot) * 100.0, "cs_any": (1.0 - p_btts / tot) * 100.0, "u25": (p_u25 / tot) * 100.0,
            "p_11_22": (p_11_22 / tot) * 100.0, "p_00_11_22": (p_00_11_22 / tot) * 100.0,
            "cells": sorted(((k, v / tot) for k, v in cells), key=lambda kv: kv[1], reverse=True),
        }

    def strength_prof(ms_pool, team, is_home):
        ordered = sorted([m for m in ms_pool if team in (m.home, m.away)], key=lambda m: m.match_date)
        vms = [m for m in ordered if (m.home == team) == is_home]
        na, nv = len(ordered), len(vms)
        base_gf = league_home_g if is_home else league_away_g
        base_ga = league_away_g if is_home else league_home_g
        v_gf = sum((m.ft_home if m.home == team else m.ft_away) for m in vms) / nv if nv else base_gf
        v_ga = sum((m.ft_away if m.home == team else m.ft_home) for m in vms) / nv if nv else base_ga
        all_gf = sum((m.ft_home if m.home == team else m.ft_away) for m in ordered) / max(1, na)
        all_ga = sum((m.ft_away if m.home == team else m.ft_home) for m in ordered) / max(1, na)
        recent = ordered[-6:] if na >= 6 else ordered
        rec_gf = sum((m.ft_home if m.home == team else m.ft_away) for m in recent) / max(1, len(recent))
        rec_ga = sum((m.ft_away if m.home == team else m.ft_home) for m in recent) / max(1, len(recent))
        rec_gd = sum(((m.ft_home - m.ft_away) if m.home == team else (m.ft_away - m.ft_home)) for m in recent) / max(1, len(recent))
        rec_draw = (sum(1 for m in recent if m.ft_home == m.ft_away) / max(1, len(recent))) * 100.0
        w_v = min(0.60, nv / (nv + 5.0))
        w_r = 0.28 if na >= 6 else 0.15
        w_a = max(0.0, 1.0 - w_v - w_r)
        prior = 3.5
        gf_adj = (na * (w_v * v_gf + w_a * all_gf + w_r * rec_gf) + prior * base_gf) / (na + prior)
        ga_adj = (na * (w_v * v_ga + w_a * all_ga + w_r * rec_ga) + prior * base_ga) / (na + prior)
        ht_x = (sum(1 for m in recent if m.ht_home == m.ht_away) / max(1, len(recent))) * 100.0
        ft_x_adj = (na * ((sum(1 for m in ordered if m.ft_home == m.ft_away) / max(1, na)) * 100.0) + 10.0 * league_x) / (na + 10.0)
        return {"n": na, "gf_adj": gf_adj, "ga_adj": ga_adj, "rec_gd": rec_gd, "rec_draw_rate": rec_draw, "ht_x": ht_x, "ft_x_adj": ft_x_adj}

    def eval_v94(ms_pool, ta, tb, po1=0.0, pox=0.0, po2=0.0):
        sa, sb = strength_prof(ms_pool, ta, True), strength_prof(ms_pool, tb, False)
        gd_shift = max(-0.32, min(0.32, 0.07 * (sa["rec_gd"] - sb["rec_gd"])))
        lam_a = max(0.32, min(2.70, ((sa["gf_adj"] * sb["ga_adj"]) / league_away_g) * (1.0 + gd_shift)))
        lam_b = max(0.32, min(2.70, ((sb["gf_adj"] * sa["ga_adj"]) / league_home_g) * (1.0 - gd_shift)))
        exp_total = lam_a + lam_b
        rho = -0.12 if league_g < 1.35 else (-0.10 if league_g < 1.55 else -0.09)
        dc = dc_full(lam_a, lam_b, rho=rho)
        opp_n, opp_x, _, _ = _common_opp_signal(ms_pool, ta, tb, league_x)
        ht_gap = abs(sa["ht_x"] - sb["ht_x"])
        model_x = min(52.0, max(14.0, 0.78 * dc["px"] + 0.10 * opp_x + 0.08 * (0.5 * (sa["ft_x_adj"] + sb["ft_x_adj"])) + 0.04 * max(0.0, min(100.0, 100.0 - ht_gap * 1.1))))
        rem = max(0.0, 100.0 - model_x)
        non_x = max(1e-9, dc["p1"] + dc["p2"])
        p1, px, p2 = rem * (dc["p1"] / non_x), model_x, rem * (dc["p2"] / non_x)
        market_note, market_ok = "Piyasa girilmedi", True
        if po1 > 1.02 and pox > 1.02 and po2 > 1.02:
            inv = [1.0 / po1, 1.0 / pox, 1.0 / po2]
            s = sum(inv)
            m1, mx, m2 = inv[0] / s * 100.0, inv[1] / s * 100.0, inv[2] / s * 100.0
            market_note = f"Piyasa 1-X-2: %{m1:.0f}/%{mx:.0f}/%{m2:.0f} (X fark {px-mx:+.1f})"
            market_ok = (px - mx) >= -7.0
            p1, px, p2 = 0.58 * p1 + 0.42 * m1, 0.58 * px + 0.42 * mx, 0.58 * p2 + 0.42 * m2
        elif pox and pox > 1.05:
            imp_x = (1.0 / pox) * 100.0
            market_note = f"Piyasa X: %{imp_x:.1f} ({px-imp_x:+.1f})"
            market_ok = (px - imp_x) >= -7.0
        prob_1, prob_x, prob_2 = round(p1, 1), round(px, 1), round(p2, 1)
        fav_side = "2" if prob_2 > prob_1 else "1"
        fav_prob = max(prob_1, prob_2)
        lam_gap = abs(lam_a - lam_b)
        score = ind_sig = 0
        reasons = []
        if fav_prob >= 45.0:
            score += 12
            reasons.append(f"Fav %{fav_prob:.0f}")
        if lam_gap <= 0.72:
            score += 18
            ind_sig += 1
            reasons.append(f"Dar xG ({lam_gap:.2f})")
        if dc["p_11_22"] >= 14.0:
            score += 18
            ind_sig += 1
            reasons.append(f"1-1/2-2 %{dc['p_11_22']:.0f}")
        if exp_total <= 2.55 and dc["p_00_11_22"] >= 23.0:
            score += 16
            ind_sig += 1
            reasons.append(f"Kilit 0-0/1-1 %{dc['p_00_11_22']:.0f}")
        if opp_x >= league_x + 1.0 or prob_x >= league_x:
            score += 14
            ind_sig += 1
            reasons.append(f"Ort/Mod X %{max(opp_x, prob_x):.1f}")
        if (0.5 * (sa["rec_draw_rate"] + sb["rec_draw_rate"])) >= league_x + 2.0 or (0.5 * (sa["ht_x"] + sb["ht_x"])) >= 50.0:
            score += 10
            ind_sig += 1
            reasons.append("Form/İY X")
        if pox and pox > 1.05 and (prob_x - (1.0 / pox) * 100.0) >= 1.0:
            score += 10
            reasons.append("Değer X")
        score = min(100, score)
        trap_mode = "KİLİT X (0-0/1-1)" if (exp_total <= 2.55 and dc["p_00_11_22"] >= 23.0) else "TUZAK X (1-1/2-2)"
        is_alarm = (score >= tuzak_esigi and ind_sig >= 2 and fav_prob >= 45.0)
        trap_tag = f"{trap_mode} ALARM ({score}/100)" if is_alarm else (f"İNCE TUZAK ({score}/100)" if score >= max(44, tuzak_esigi - 8) else f"TUZAK DÜŞÜK ({score}/100)")
        blocks = []
        if sa["n"] < 8 or sb["n"] < 8:
            blocks.append("Düşük örneklem")
        if kritik_eksik:
            blocks.append("Kritik eksik")
        if not market_ok:
            blocks.append("Piyasa uyuşmazlığı")
        dc_line = "X2" if fav_side == "2" else "1X"
        if blocks:
            decision, bg, fg = "PAS / FİLTRELENDİ", "#334155", "#e2e8f0"
        elif is_alarm:
            decision, bg, fg = f"{trap_mode} ({dc_line} / X)", "#7c2d12", "#fed7aa"
        elif abs(prob_1 - prob_2) <= 8.5 and prob_x >= league_x + 2.0:
            decision, bg, fg = "NET X ADAYI", "#065f46", "#a7f3d0"
        elif fav_prob >= 46.0:
            decision, bg, fg = f"YÖNLÜ {'2 (Dep)' if fav_side == '2' else '1 (İç)'} (%{fav_prob:.0f})", "#1e3a8a", "#bfdbfe"
        else:
            decision, bg, fg = "DENGELİ / ÇİFTE ŞANS", "#334155", "#cbd5e1"
        return {
            "prob_1": prob_1, "prob_x": prob_x, "prob_2": prob_2, "p_00_11_22": dc["p_00_11_22"],
            "btts": dc["btts"], "cs_any": dc["cs_any"], "u25": dc["u25"], "cells": dc["cells"],
            "opp_x": opp_x, "opp_n": opp_n, "lam_a": lam_a, "lam_b": lam_b, "exp_total": exp_total,
            "dir_edge": round((prob_2 - prob_1) / 100.0, 2), "market_note": market_note,
            "blocks": blocks, "decision": decision, "bg": bg, "fg": fg, "score": score,
            "trap_tag": trap_tag, "trap_reason": " • ".join(reasons) if reasons else "Belirgin tuzak yok",
            "is_alarm": is_alarm, "fav_side": fav_side, "dc_line": dc_line,
        }

    res = eval_v94(filtered, a, b, o1, ox, o2)
    ordered = sorted(filtered, key=lambda m: m.match_date)
    bt_pool = ordered[-min(len(ordered) - 80, max(40, backtest_n)):] if len(ordered) >= 120 else []
    fav_matches = fav_draws = trap_hits = trap_total = 0
    for idx_rel, m in enumerate(bt_pool):
        hist = ordered[:len(ordered) - len(bt_pool) + idx_rel]
        if len(hist) < 80:
            continue
        sc = eval_v94(hist, m.home, m.away)
        if max(sc["prob_1"], sc["prob_2"]) >= 45.0:
            fav_matches += 1
            if m.ft_home == m.ft_away:
                fav_draws += 1
            if sc["is_alarm"]:
                trap_total += 1
                if m.ft_home == m.ft_away:
                    trap_hits += 1
    trap_bt_txt = f"Fav≥%45 X: {fav_draws}/{fav_matches} (%{fav_draws/fav_matches*100:.0f}) • Alarm ({tuzak_esigi}+): {trap_hits}/{trap_total}" if fav_matches else "Fav-Altı X: Örnek yok"

    raw_ord = sorted([m for m in raw if m.match_date <= cutoff], key=lambda m: m.match_date)
    brier = used = 0.0
    for i in range(max(80, len(raw_ord) - 12), len(raw_ord)):
        m = raw_ord[i]
        sc = eval_v94(raw_ord[:i], m.home, m.away)
        p1, px, p2 = sc["prob_1"] / 100.0, sc["prob_x"] / 100.0, sc["prob_2"] / 100.0
        brier += ((p1 - (1.0 if m.ft_home > m.ft_away else 0.0))**2 + (px - (1.0 if m.ft_home == m.ft_away else 0.0))**2 + (p2 - (1.0 if m.ft_home < m.ft_away else 0.0))**2) / 3.0
        used += 1
    if used:
        mb = brier / used
        cal_txt, cal_bg = f"1X2 KAL: {'İYİ' if mb <= 0.20 else ('ORTA' if mb <= 0.24 else 'ZAYIF')} (B:{mb:.2f})", "#059669" if mb <= 0.20 else ("#d97706" if mb <= 0.24 else "#64748b")
    else:
        cal_txt, cal_bg = "KAL: YETERSİZ", "#475569"

    tok_a = [w for w in _norm_simple(a).split() if len(w) >= 3]
    tok_b = [w for w in _norm_simple(b).split() if len(w) >= 3]
    players, seen_teams = [], set()
    active_team = None
    for line in re.split(r"[\r\n]+", _strip_diacritics(eksik_notu or "").lower()):
        if not line.strip():
            continue
        for ch in re.split(r"(?=\b[a-z]{3,}(?:\s+[a-z]{3,})?\s*:)", line.strip()):
            ch = ch.strip()
            if not ch:
                continue
            hdr = ch.split(":", 1)[0]
            ha = any(re.search(rf"\b{re.escape(t)}\b", hdr) for t in tok_a)
            hb = any(re.search(rf"\b{re.escape(t)}\b", hdr) for t in tok_b)
            if ha and not hb:
                active_team = "A"
                seen_teams.add("A")
                ch = ch.split(":", 1)[1].strip() if ":" in ch else ch
            elif hb and not ha:
                active_team = "B"
                seen_teams.add("B")
                ch = ch.split(":", 1)[1].strip() if ":" in ch else ch
            for s in re.split(r"[.;]+", ch):
                s = s.strip()
                if not s:
                    continue
                side = active_team
                if re.search(r"\b(ceza|cezali|kirmizi kart|sari kart cezalisi|kadro disi|sakat|sakatligi|ameliyat|yirtik|problemi|yok|supheli|belirsiz|takibi|yetisebilir|hastalik)\b", s) and side:
                    mult = 0.45 if re.search(r"\b(supheli|belirsiz|takibi|yetisebilir|hastalik)\b", s) else 1.0
                    is_ban = bool(re.search(r"\b(ceza|cezali|kirmizi kart|sari kart cezalisi|kadro disi)\b", s))
                    bucket = "DEF" if re.search(r"\b(kaleci|gk|stoper|cb|bek|defans|savunma)\b", s) else "ATK"
                    rw = 1.30 if re.search(r"\b(kaleci|gk)\b", s) else (1.22 if re.search(r"\b(stoper|cb)\b", s) else (1.35 if bucket == "ATK" else 0.95))
                    days_m = re.search(r"\b(\d+)\s*(?:hafta|hf)\b", s)
                    days = int(days_m.group(1)) * 7 if days_m else (30 if re.search(r"\b(sezonu kapatti|kronik|uzun sureli)\b", s) else None)
                    factor = 0.30 if (son_7_kural and not is_ban and days and days > gun_penceresi and bucket == "DEF") else (0.15 if (son_7_kural and not is_ban and days and days > gun_penceresi) else 1.0)
                    players.append({"team": side, "bucket": bucket, "impact": round(rw * mult * factor, 2), "kismi": factor < 1.0})
    atk_a = sum(p["impact"] for p in players if p["team"] == "A" and p["bucket"] == "ATK")
    def_a = sum(p["impact"] for p in players if p["team"] == "A" and p["bucket"] == "DEF")
    atk_b = sum(p["impact"] for p in players if p["team"] == "B" and p["bucket"] == "ATK")
    def_b = sum(p["impact"] for p in players if p["team"] == "B" and p["bucket"] == "DEF")
    adj_a = round(max(0.35, res["lam_a"] * max(0.55, 1.0 - 0.14 * atk_a) * min(1.38, 1.0 + 0.13 * def_b)), 2)
    adj_b = round(max(0.35, res["lam_b"] * max(0.55, 1.0 - 0.14 * atk_b) * min(1.38, 1.0 + 0.13 * def_a)), 2)
    dc_adj = dc_full(adj_a, adj_b)
    cells = dc_adj["cells"]
    skor = f"{cells[0][0]} • {cells[1][0]} • {cells[2][0]}"
    top3_txt = " • ".join(f"{k} (%{v*100:.1f})" for k, v in cells[:3])
    sa_s, sb_s = _short_name(a), _short_name(b)
    karar = f"TUZAK X DENEMESİ (Ana: {res['dc_line']} • Skor: {skor})" if res["is_alarm"] else (f"{res['dc_line']} Korumalı • İnce Tuzak" if res["score"] >= max(44, tuzak_esigi - 8) else f"{res['fav_side']} ({sb_s if res['fav_side']=='2' else sa_s}) • Korumalı: {res['dc_line']}")
    gol_txt = f"2.5 Üst / KG Var (%{dc_adj['btts']:.0f})" if (dc_adj["btts"] >= 60.0 and (adj_a + adj_b) >= 2.75) else (f"KG Yok / Tek Taraflı (%{dc_adj['cs_any']:.0f})" if dc_adj["cs_any"] >= 55.0 else f"Dengeli Gol (Alt %{dc_adj['u25']:.0f} • KG Var %{dc_adj['btts']:.0f})")
    note_st = "NOT YOK" if not seen_teams else f"H-{atk_a:.1f}/D-{def_a:.1f} vs H-{atk_b:.1f}/D-{def_b:.1f}"
    blk_txt = " • ".join(res["blocks"]) if res["blocks"] else "Engel yok"
    return f"""
    <div class="radar-card">
      <div class="radar-head">
        <div class="radar-title">RADAR 1 (v9.4) · Lig: {code} (Taban X: %{league_x:.1f}) · &le; {cutoff.isoformat()}</div>
        <div class="badge-row">
          <span class="pill" style="background:{cal_bg};color:#fff7ed;">{cal_txt}</span>
          <span class="pill" style="background:{res['bg']};color:{res['fg']};">{res['decision']}</span>
        </div>
      </div>
      <div class="stat-grid">
        <div class="stat-box">1-X-2: <b>%{res['prob_1']} / %{res['prob_x']} / %{res['prob_2']}</b></div>
        <div class="stat-box">Tuzak X: <b>{res['score']}/100</b></div>
        <div class="stat-box">0-0/1-1/2-2: <b>%{res['p_00_11_22']:.1f}</b></div>
        <div class="stat-box">Top Skor: <b>{cells[0][0]} / {cells[1][0]}</b></div>
      </div>
      <div class="meta-box">
        Ortak X: %{res['opp_x']:.1f} ({res['opp_n']} ortak) • Net Yön (2-1): {res['dir_edge']:+.2f} • xG: {res['exp_total']:.2f} ({res['lam_a']:.2f}-{res['lam_b']:.2f}) • {res['market_note']}<br>
        <span class="muted">Filtre: {blk_txt} • {trap_bt_txt}</span>
      </div>
      <div class="match-box">
        <div class="match-top">
          <b>{sa_s} – {sb_s}</b>
          <span class="trap-badge">{res['trap_tag']}</span>
        </div>
        <div>• <b>Karar:</b> {karar}</div>
        <div>• <b>Gol:</b> {gol_txt} ({adj_a + adj_b:.2f} xG: {sa_s} {adj_a:.2f} – {sb_s} {adj_b:.2f})</div>
        <div>• <b>Skor:</b> {skor}</div>
        <div class="muted-sm">{note_st} • {res['trap_reason']} • {gun_penceresi}g:{'AÇIK' if son_7_kural else 'KAPALI'} ({sum(1 for p in players if p['kismi'])} kısmi) • Top3: {top3_txt}</div>
      </div>
    </div>
    """


RoleLevel = Literal["yildiz", "kilit", "duzenli_11", "yedek"]
StatusType = Literal["kesin_sakat", "kesin_cezali", "supheli", "dogrulanmamis"]
PositionType = Literal["kaleci", "stoper", "bek", "defansif_os", "merkez_os", "ofansif_os", "kanat", "forvet"]
IMPORTANCE_POINTS: Dict[RoleLevel, float] = {"yildiz": 6.0, "kilit": 5.0, "duzenli_11": 3.0, "yedek": 0.0}
POSITION_COEFFS: Dict[PositionType, float] = {"kaleci": 1.15, "stoper": 1.10, "defansif_os": 1.10, "forvet": 1.10, "ofansif_os": 1.05, "merkez_os": 1.00, "kanat": 0.95, "bek": 0.85}
ATTACK_POSITIONS = {"forvet", "kanat", "ofansif_os"}
DEFENSE_POSITIONS = {"kaleci", "stoper", "bek", "defansif_os"}


@dataclass
class MissingPlayer:
    name: str
    position: PositionType
    role: RoleLevel
    status: StatusType
    days_since_verified: int
    doubt_confirmed_xi: bool = False


def _guess_pos(text: str) -> PositionType:
    t = _strip_diacritics(text or "").lower()
    if any(k in t for k in ["kaleci", "gk", "goalkeeper"]):
        return "kaleci"
    if any(k in t for k in ["stoper", "cb", "centre-back", "center-back"]):
        return "stoper"
    if any(k in t for k in ["bek", "rb", "lb", "sag bek", "sol bek"]):
        return "bek"
    if any(k in t for k in ["on libero", "defansif", "dm", "cdm"]):
        return "defansif_os"
    if any(k in t for k in ["10 numara", "ofansif", "am", "cam"]):
        return "ofansif_os"
    if any(k in t for k in ["kanat", "lw", "rw", "winger"]):
        return "kanat"
    if any(k in t for k in ["forvet", "santrafor", "st", "cf", "striker"]):
        return "forvet"
    return "merkez_os"


def _parse_days(text: str) -> int:
    low = _strip_diacritics(text or "").lower()
    m_wk = re.search(r"\b(\d+)\s*(?:hafta|hf)\b", low)
    if m_wk:
        return int(m_wk.group(1)) * 7
    m_day = re.search(r"\b(\d+)\s*gun\b", low)
    if m_day:
        return int(m_day.group(1))
    if any(k in low for k in ["sezonu kapatti", "kronik", "uzun sureli", "kirik", "ameliyat", "yirtik"]):
        return 14
    return 3


def _split_teams_missing(raw_all: str, ev_name: str, dep_name: str) -> Tuple[str, str]:
    if not raw_all or not raw_all.strip():
        return "", ""
    ev_key, dep_key = _norm_key(ev_name), _norm_key(dep_name)
    colon_blocks = list(re.finditer(r"(?:^|[;\n]+|\s{2,})([A-Za-zÇĞİÖŞÜçğıöşü0-9 _.-]{2,30})\s*:\s*", raw_all.strip()))
    if len(colon_blocks) >= 2:
        ev_parts, dep_parts, matched = [], [], False
        for idx, m in enumerate(colon_blocks):
            head_key = _norm_key(m.group(1))
            body = raw_all[m.end():colon_blocks[idx + 1].start() if idx + 1 < len(colon_blocks) else len(raw_all)].strip()
            if ev_key and (ev_key in head_key or head_key in ev_key):
                ev_parts.append(body)
                matched = True
            elif dep_key and (dep_key in head_key or head_key in dep_key):
                dep_parts.append(body)
                matched = True
        if matched:
            return " ; ".join(ev_parts), " ; ".join(dep_parts)
    return raw_all.strip(), ""


def _parse_players(raw_text: str) -> Tuple[List[MissingPlayer], bool]:
    if not raw_text or not raw_text.strip():
        return [], False
    cleaned = re.sub(r"(?:^|\s+)\d+[\).\s-]+", "\n", raw_text.strip())
    chunks = [c.strip() for line in re.split(r"[;\n.]+", cleaned) for c in line.split(",") if c.strip()]
    players: List[MissingPlayer] = []
    for chunk in chunks:
        low = _strip_diacritics(chunk).lower()
        segs = [s.strip() for s in re.split(r"\s*[–—-]\s*", chunk) if s.strip()]
        name = segs[0] if segs else chunk
        pos = _guess_pos(" ".join(segs[1:]) if len(segs) > 1 else low)
        role: RoleLevel = "yildiz" if any(k in low for k in ["saka", "de bruyne", "yildiz"]) else ("kilit" if any(k in low for k in ["mateta", "lobotka", "buongiorno", "kilit", "kaptan"]) else "duzenli_11")
        doubt_xi = any(k in low for k in ["supheli-11", "supheli_11", "supheli_xi"])
        status: StatusType = "supheli" if (doubt_xi or any(k in low for k in ["supheli", "belirsiz", "hastalik", "protokol"])) else ("kesin_cezali" if any(k in low for k in ["ceza", "cezali", "kirmizi", "sari"]) else "kesin_sakat")
        players.append(MissingPlayer(name, pos, role, status, _parse_days(low), doubt_xi))
    return players, True


def _score_player(p: MissingPlayer, max_days: int, alerts: List[Tuple[str, str]]) -> Tuple[float, float, float]:
    if p.status != "kesin_cezali" and p.days_since_verified > max_days:
        alerts.append(("amber", f"{p.name}: {p.days_since_verified}g (>{max_days}g hariç)"))
        return 0.0, 0.0, 0.0
    if p.status == "dogrulanmamis":
        alerts.append(("amber", f"{p.name}: doğrulanmamış"))
        return 0.0, 0.0, 0.0
    if p.role == "yedek":
        alerts.append(("blue", f"{p.name}: yedek (0)"))
        return 0.0, 0.0, 0.0
    base = IMPORTANCE_POINTS[p.role]
    if p.status == "supheli":
        if not p.doubt_confirmed_xi:
            alerts.append(("amber", f"{p.name}: şüpheli/teyitsiz"))
            return 0.0, 0.0, 0.0
        base = min(base, 1.0)
        alerts.append(("blue", f"{p.name}: şüpheli-11 (1.0)"))
    score = base * POSITION_COEFFS[p.position]
    att = score if p.position in ATTACK_POSITIONS else (0.5 * score if p.position == "merkez_os" else 0.0)
    defn = score if p.position in DEFENSE_POSITIONS else (0.5 * score if p.position == "merkez_os" else 0.0)
    return score, att, defn


def _render_radar2(ev_name: str, dep_name: str, eksik_notu: str, max_days: int, tarih: str, force_refresh: bool) -> str:
    ev_raw, dep_raw = _split_teams_missing(eksik_notu, ev_name, dep_name)
    cache_key = f"{tarih}|{ev_name}/{dep_name}|{eksik_notu}|{max_days}"
    if force_refresh or cache_key not in EKSIK_7G_CACHE:
        EKSIK_7G_CACHE[cache_key] = time.strftime("%H:%M:%S")
        kaynak_badge = ("green", "ZORLA YENİLENDİ")
    else:
        kaynak_badge = ("blue", f"CACHE ({EKSIK_7G_CACHE[cache_key]})")
    ev_list, ev_ok = _parse_players(ev_raw)
    dep_list, dep_ok = _parse_players(dep_raw)
    alerts: List[Tuple[str, str]] = []
    if not (ev_ok or dep_ok):
        alerts.append(("red", "Ortak 7G eksik kutusu boş — '0 eksik' sayılmadı."))
    elif not ev_ok:
        alerts.append(("amber", f"{ev_name} eksiği girilmedi."))
    elif not dep_ok:
        alerts.append(("amber", f"{dep_name} eksiği girilmedi."))
    h_tot = h_att = h_def = 0.0
    for p in ev_list:
        s, a_v, d_v = _score_player(p, max_days, alerts)
        h_tot += s
        h_att += a_v
        h_def += d_v
    a_tot = a_att = a_def = 0.0
    for p in dep_list:
        s, a_v, d_v = _score_player(p, max_days, alerts)
        a_tot += s
        a_att += a_v
        a_def += d_v
    h_loss, a_loss = min(35.0, min(h_tot, 15.0) * 2.2), min(35.0, min(a_tot, 15.0) * 2.2)
    net_game = a_loss - h_loss
    net_score = min(25.0, (a_att * 1.4) - (h_def * 0.8)) - min(25.0, (h_att * 1.4) - (a_def * 0.8))
    if not (ev_ok or dep_ok):
        oyun_text, ana_renk = "Veri girilmedi", "#dc2626"
    elif abs(net_game) < 4.0:
        oyun_text, ana_renk = "Oyun dengeli (%0)", "#2563eb"
    elif net_game > 0:
        oyun_text, ana_renk = f"%{abs(net_game):.0f} {ev_name} lehine", "#16a34a"
    else:
        oyun_text, ana_renk = f"%{abs(net_game):.0f} {dep_name} lehine", "#dc2626"
    skor_text = "Skor dengeli (1-1 / 0-0)" if abs(net_score) < 4.0 else f"Skor %{abs(net_score):.0f} {(ev_name if net_score > 0 else dep_name)} tarafına kayıyor"
    PALETTE = {
        "green": ("#052e16", "#4ade80", "#16a34a"),
        "red": ("#450a0a", "#f87171", "#dc2626"),
        "amber": ("#451a03", "#fbbf24", "#d97706"),
        "blue": ("#172554", "#60a5fa", "#2563eb"),
    }

    def badge(ck, txt):
        bg, fg, bd = PALETTE[ck]
        return f'<span class="r2-pill" style="background:{bg};color:{fg};border:1px solid {bd};">{txt}</span>'

    alert_html = "".join(f'<div style="margin-top:8px;">{badge(c, msg)}</div>' for c, msg in alerts)
    tarih_ek = f" · {tarih}" if tarih.strip() else ""
    return f"""
    <div class="radar-card">
      <div class="radar-head">
        <div class="radar-title" style="color:#86efac;">RADAR 2 · {ev_name} vs {dep_name} <span class="muted">· {max_days}g{tarih_ek}</span></div>
        <div>{badge(kaynak_badge[0], kaynak_badge[1])}</div>
      </div>
      <div class="r2-box" style="border-left:4px solid {ana_renk};">
        <div class="r2-main">Oyun: {oyun_text}</div>
        <div class="r2-sub">Skor: {skor_text}</div>
        <div class="muted-sm">Kayıp: {ev_name} -%{h_loss:.1f} ({len(ev_list)}) · {dep_name} -%{a_loss:.1f} ({len(dep_list)})</div>
      </div>
      {alert_html}
    </div>
    """


PAGE_HTML = """<!doctype html>
<html lang="tr">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Hücre 2 · Ortak Radar Paneli</title>
  <style>
    * { box-sizing: border-box; }
    body {
      margin: 0; padding: 14px; background: #070d1a; color: #eef3ff;
      font-family: system-ui, -apple-system, sans-serif; font-size: 15px; line-height: 1.5;
    }
    .wrap { max-width: 820px; margin: 0 auto; display: flex; flex-direction: column; gap: 12px; }
    .panel {
      background: #0b1324; border: 1px solid #233352; border-radius: 14px; padding: 14px;
      display: flex; flex-direction: column; gap: 10px;
    }
    .field { display: flex; flex-direction: column; gap: 5px; }
    label { font-size: 14px; font-weight: 700; color: #cbd5e1; }
    select, input, textarea {
      width: 100%; padding: 11px 12px; border-radius: 10px; border: 1px solid #334155;
      background: #111b2e; color: #f8fafc; font-size: 15px;
    }
    textarea { min-height: 82px; resize: vertical; }
    .btn-row { display: flex; flex-direction: column; gap: 8px; }
    button {
      width: 100%; padding: 12px 14px; border-radius: 10px; border: 0;
      font-size: 15.5px; font-weight: 800; cursor: pointer;
    }
    .btn-info { background: #0284c7; color: #fff; }
    .btn-primary { background: #2563eb; color: #fff; }
    .status-line { font-size: 14px; color: #93c5fd; word-break: break-word; }
    .tabs { display: flex; gap: 8px; flex-wrap: wrap; }
    .tab-btn {
      width: auto; flex: 1 1 120px; padding: 10px 12px; background: #111b2e;
      color: #cbd5e1; border: 1px solid #334155; border-radius: 10px; font-size: 14.5px;
    }
    .tab-btn.active { background: #1d4ed8; color: #fff; border-color: #60a5fa; }
    .tab-pane { display: none; flex-direction: column; gap: 12px; }
    .tab-pane.active { display: flex; }
    .radar-card {
      background: #0b1324; color: #eef3ff; border: 1px solid #233352;
      border-radius: 14px; padding: 14px; overflow-wrap: anywhere;
    }
    .radar-head { display: flex; flex-direction: column; gap: 8px; margin-bottom: 10px; }
    .radar-title { font-size: 15px; font-weight: 800; color: #93c5fd; }
    .badge-row { display: flex; gap: 6px; flex-wrap: wrap; }
    .pill, .r2-pill {
      display: inline-block; padding: 5px 10px; border-radius: 999px;
      font-size: 13px; font-weight: 800;
    }
    .stat-grid { display: grid; grid-template-columns: 1fr; gap: 8px; font-size: 15px; }
    .stat-box { background: #111b2e; border: 1px solid #233352; border-radius: 10px; padding: 10px 12px; }
    .meta-box {
      margin-top: 10px; background: #0c1526; border: 1px solid #1e2d4a;
      border-radius: 10px; padding: 10px 12px; font-size: 14px; color: #cbd5e1;
    }
    .match-box {
      margin-top: 10px; background: #111b2e; border: 1px solid #3b4f78;
      border-radius: 10px; padding: 12px; font-size: 15px; color: #e2e8f0;
    }
    .match-top { display: flex; flex-direction: column; gap: 6px; margin-bottom: 8px; font-size: 16px; }
    .trap-badge {
      align-self: flex-start; background: #1e293b; color: #fdba74;
      padding: 4px 10px; border-radius: 999px; font-size: 13px; font-weight: 800;
    }
    .r2-box { margin-top: 10px; padding: 12px; background: #1e293b; border-radius: 10px; }
    .r2-main { font-size: 16px; font-weight: 800; }
    .r2-sub { font-size: 14.5px; color: #cbd5e1; margin-top: 4px; }
    .muted { color: #94a3b8; }
    .muted-sm { color: #93a4c3; font-size: 13.5px; margin-top: 6px; }
    .err { color: #fca5a5; font-size: 14.5px; }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="panel">
      <div class="field">
        <label for="lig">Lig</label>
        <select id="lig">__LIG_OPTIONS__</select>
      </div>
      <div class="field">
        <label for="mac">Maçlar</label>
        <select id="mac"><option value="">Önce Maçları Getir</option></select>
      </div>
      <div class="field">
        <label for="apiKey">API Key</label>
        <input id="apiKey" type="password" value="__API_KEY__">
      </div>
      <div class="field">
        <label for="tarih">Tarih (GG.AA.YYYY)</label>
        <input id="tarih" type="text" value="__TARIH__">
      </div>
      <div class="field">
        <label for="eksik">7G Eksik</label>
        <textarea id="eksik" placeholder="Örn: Napoli: Lobotka sakat; Lecce: Falcone cezali"></textarea>
      </div>
      <div class="btn-row">
        <button id="getirBtn" class="btn-info" type="button">Maçları Getir</button>
        <button id="calistirBtn" class="btn-primary" type="button">Analizi Çalıştır</button>
      </div>
      <div id="durum" class="status-line">Hazır</div>
    </div>

    <div class="tabs">
      <button class="tab-btn active" data-tab="t1" type="button">Radar 1</button>
      <button class="tab-btn" data-tab="t2" type="button">Radar 2</button>
      <button class="tab-btn" data-tab="t3" type="button">İkisi Birlikte</button>
    </div>

    <div id="t1" class="tab-pane active"></div>
    <div id="t2" class="tab-pane"></div>
    <div id="t3" class="tab-pane"></div>
  </div>

  <script>
    let rowsByKey = {};

    function payload() {
      return {
        api_key: document.getElementById("apiKey").value.trim(),
        lig_kodu: document.getElementById("lig").value,
        tarih: document.getElementById("tarih").value.trim(),
        eksik: document.getElementById("eksik").value,
        match_key: document.getElementById("mac").value
      };
    }

    async function loadMatches() {
      const durum = document.getElementById("durum");
      durum.textContent = "Maçlar yükleniyor...";
      const res = await fetch("/api/matches", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload())
      });
      const data = await res.json();
      const sel = document.getElementById("mac");
      sel.innerHTML = "";
      rowsByKey = {};
      if (!data.matches || !data.matches.length) {
        sel.innerHTML = '<option value="">Bu tarihte maç yok</option>';
        durum.innerHTML = '<span class="err">' + (data.status || "Maç yok") + '</span>';
        return;
      }
      data.matches.forEach(m => {
        rowsByKey[m.key] = m;
        const opt = document.createElement("option");
        opt.value = m.key;
        opt.textContent = m.label;
        sel.appendChild(opt);
      });
      durum.textContent = data.status;
      await runAnalysis();
    }

    async function runAnalysis() {
      const durum = document.getElementById("durum");
      const p = payload();
      const m = rowsByKey[p.match_key];
      if (m) {
        p.takim_ikilisi = m.pair;
        if (p.lig_kodu === "AUTO" && m.code) p.lig_kodu = m.code;
      }
      const res = await fetch("/api/analyze", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(p)
      });
      const data = await res.json();
      if (!res.ok || data.error) {
        durum.innerHTML = '<span class="err">' + (data.error || "Hata") + '</span>';
        return;
      }
      document.getElementById("t1").innerHTML = data.r1_html;
      document.getElementById("t2").innerHTML = data.r2_html;
      document.getElementById("t3").innerHTML = data.r1_html + data.r2_html;
    }

    document.querySelectorAll(".tab-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
        document.querySelectorAll(".tab-pane").forEach(p => p.classList.remove("active"));
        btn.classList.add("active");
        document.getElementById(btn.dataset.tab).classList.add("active");
      });
    });

    document.getElementById("getirBtn").addEventListener("click", loadMatches);
    document.getElementById("calistirBtn").addEventListener("click", runAnalysis);
    document.getElementById("lig").addEventListener("change", loadMatches);
    document.getElementById("mac").addEventListener("change", runAnalysis);

    loadMatches();
  </script>
</body>
</html>
"""


@app.get("/")
def index():
    opts = "".join(f'<option value="{val}">{label}</option>' for label, val in LIG_SECENEKLERI)
    html = (
        PAGE_HTML
        .replace("__LIG_OPTIONS__", opts)
        .replace("__API_KEY__", DEFAULT_API_KEY)
        .replace("__TARIH__", DEFAULT_TARIH)
    )
    return html


@app.post("/api/matches")
def api_matches():
    body = request.get_json(silent=True) or {}
    api_key = (body.get("api_key") or DEFAULT_API_KEY).strip()
    lig_kodu = (body.get("lig_kodu") or "AUTO").strip().upper()
    tarih_str = (body.get("tarih") or DEFAULT_TARIH).strip()
    try:
        target_day = _parse_date(tarih_str)
    except Exception as exc:
        return jsonify({"matches": [], "status": str(exc)}), 400

    day_rows, tag_info = _load_day_matches(api_key, lig_kodu, target_day, False)
    if not day_rows:
        return jsonify({"matches": [], "status": f"{lig_kodu} • {target_day.strftime('%d.%m.%Y')} maç yok ({tag_info})"})

    out = []
    for idx, r in enumerate(day_rows):
        key = str(r.get("id") or f"{r.get('_code','')}_{idx}")
        ek = f"({r['fth']}-{r['fta']})" if (r.get("status") == "FINISHED" and r.get("fth") is not None and r.get("fta") is not None) else f"[{r.get('saat') or r.get('status') or 'None'}]"
        prefix = f"[{r['_code']}] " if lig_kodu == "AUTO" and r.get("_code") else ""
        out.append({
            "key": key,
            "code": r.get("_code", lig_kodu),
            "pair": f"{r['h']} / {r['a']}",
            "label": f"{prefix}{r['h']} - {r['a']} {ek}",
        })
    return jsonify({"matches": out, "status": f"{target_day.strftime('%d.%m.%Y')}: {len(out)} maç ({tag_info})"})


@app.post("/api/analyze")
def api_analyze():
    body = request.get_json(silent=True) or {}
    api_key = (body.get("api_key") or DEFAULT_API_KEY).strip()
    lig_kodu = (body.get("lig_kodu") or "AUTO").strip().upper()
    tarih_str = (body.get("tarih") or DEFAULT_TARIH).strip()
    eksik_notu = body.get("eksik") or ""
    pair_raw = body.get("takim_ikilisi") or "Napoli / Lecce"

    try:
        cutoff = _parse_date(tarih_str)
        q_a, q_b = _parse_pair(pair_raw)
        raw_ms, league_code, team_a, team_b, _ = _fetch_league(api_key, lig_kodu, cutoff, q_a, q_b, False)
        filtered_ms = [m for m in raw_ms if m.match_date <= cutoff]
        r1_html = _render_radar1(
            raw_ms, filtered_ms, league_code, team_a, team_b, cutoff,
            eksik_notu, DEFAULT_GUN_PENCERESI_7G, 0.0, 0.0, 0.0,
            False, True, DEFAULT_TUZAK_ESIGI, DEFAULT_BACKTEST_V94,
        )
        r2_html = _render_radar2(team_a, team_b, eksik_notu, DEFAULT_GUN_PENCERESI_7G, tarih_str, False)
        return jsonify({"r1_html": r1_html, "r2_html": r2_html})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
