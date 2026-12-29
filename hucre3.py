import json
import math
import os
import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional, Set, Tuple
import requests
from flask import Flask, jsonify, render_template_string, request

app = Flask(__name__)

DEFAULT_API_KEY = "6b0a71bd98f343359c26266972effd19"
API_KEY = os.environ.get("FOOTBALL_DATA_API_KEY", DEFAULT_API_KEY).strip()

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

CACHE_FILE = os.environ.get("RADAR_CACHE_FILE", "/tmp/fd_matches_cache_v3.json")
MEM_CACHE: Dict[str, List[dict]] = {}
RUN_CACHE: Dict[Tuple[str, int, bool], Tuple[List[dict], str]] = {}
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


def load_cache(force_refresh: bool) -> Dict[str, List[dict]]:
    if not force_refresh and MEM_CACHE:
        return MEM_CACHE
    if not force_refresh and os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                MEM_CACHE.clear()
                MEM_CACHE.update(json.load(f))
        except Exception:
            pass
    return MEM_CACHE


def save_cache() -> None:
    try:
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(MEM_CACHE, f)
    except Exception:
        pass


def parse_date(v: str) -> date:
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(v.strip(), fmt).date()
        except ValueError:
            continue
    raise ValueError("Tarih formatı GG.AA.YYYY olmalı.")


def utc_to_tr_date_saat(utc_str: str) -> Tuple[str, str]:
    if not utc_str:
        return "", ""
    try:
        dt = datetime.fromisoformat(utc_str.replace("Z", "+00:00")).astimezone(TR_TZ)
        return dt.date().isoformat(), dt.strftime("%H:%M")
    except Exception:
        return str(utc_str)[:10], ""


def short_name(name: str) -> str:
    s = re.sub(
        r"\b(FC|AFC|Hotspur|United|City|Club|SC|CF|OGC|RC|Olympique|Stade|ES|AC|SCO|AJ|AS|US|SS)\b",
        " ",
        name,
        flags=re.IGNORECASE,
    )
    return " ".join(s.split()).strip() or name


def norm_text(name: str) -> str:
    s = short_name(name).lower()
    s = re.sub(r"[^a-z0-9ğüşıöç\s]", " ", s)
    return " ".join(s.split())


def exact_match(team: str, q: str) -> bool:
    t, qn = norm_text(team), norm_text(q)
    if not t or not qn:
        return False
    if t == qn or re.search(rf"\b{re.escape(qn)}\b", t) or re.search(rf"\b{re.escape(t)}\b", qn):
        return True
    qt = [w for w in qn.split() if len(w) >= 4]
    return any(w in tt for w in qt for tt in t.split())


def split_pair(text: str) -> Tuple[str, str]:
    parts = re.split(r"\s*(?:/|-|vs|–)\s*", (text or "").strip(), maxsplit=1, flags=re.IGNORECASE)
    return (parts[0] if parts else "", parts[1] if len(parts) > 1 else "")


def outcome_for(m: Match, team: str) -> str:
    gf, ga = (m.ft_home, m.ft_away) if m.home == team else (m.ft_away, m.ft_home)
    return "G" if gf > ga else ("M" if gf < ga else "B")


def opponents_of(matches: List[Match], team: str) -> Set[str]:
    return {m.away if m.home == team else m.home for m in matches if team in (m.home, m.away)}


def matches_between(matches: List[Match], t1: str, t2: str) -> List[Match]:
    return [m for m in matches if {m.home, m.away} == {t1, t2}]


def dicts_to_matches(rows: List[dict]) -> List[Match]:
    return [
        Match(date.fromisoformat(r["d"]), r["h"], r["a"], r["hth"], r["hta"], r["fth"], r["fta"])
        for r in rows
        if r.get("status", "FINISHED") == "FINISHED" and r.get("fth") is not None and r.get("fta") is not None
    ]


def parse_bulk(raw_text: str) -> List[Tuple[str, str, Optional[Tuple[int, int]]]]:
    items = []
    for line in re.split(r"[\n;]+", raw_text or ""):
        line = line.strip()
        if not line:
            continue
        sc_m = re.search(r"(\d+)\s*[-,]\s*(\d+)\s*$", line)
        score = (int(sc_m.group(1)), int(sc_m.group(2))) if sc_m else None
        pair_part = line[: sc_m.start()].strip() if sc_m else line
        qa, qb = split_pair(pair_part)
        if qa and qb:
            items.append((qa, qb, score))
    return items


def request_matches_raw(
    code: str,
    headers: dict,
    season_year: int,
    session: requests.Session,
    force_refresh: bool,
) -> Tuple[List[dict], List[Match], str]:
    run_key = (code, season_year, force_refresh)
    if run_key in RUN_CACHE:
        rows, st = RUN_CACHE[run_key]
        return rows, dicts_to_matches(rows), st

    cache = load_cache(force_refresh)
    key = f"{code}_{season_year}"
    if not force_refresh and key in cache and cache[key]:
        rows = cache[key]
        RUN_CACHE[run_key] = (rows, "CACHE")
        return rows, dicts_to_matches(rows), "CACHE"

    url = f"https://api.football-data.org/v4/competitions/{code}/matches"
    last_err = "boş"
    for params in ({"season": season_year}, {}, {"season": season_year - 1}):
        try:
            r = session.get(url, headers=headers, params=params, timeout=12)
        except Exception as e:
            last_err = type(e).__name__
            continue
        if r.status_code == 200:
            rows = []
            for item in r.json().get("matches", []):
                utc_str = str(item.get("utcDate", ""))
                d_tr, saat_tr = utc_to_tr_date_saat(utc_str)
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
                MEM_CACHE[key] = rows
                save_cache()
                RUN_CACHE[run_key] = (rows, "OK")
                return rows, dicts_to_matches(rows), "OK"
            last_err = "boş"
        elif r.status_code == 429:
            last_err = "429"
            time.sleep(6)
        else:
            last_err = str(r.status_code)
            break
    RUN_CACHE[run_key] = ([], last_err)
    return [], [], last_err


def request_matches(
    code: str, headers: dict, season_year: int, session: requests.Session, force_refresh: bool
) -> Tuple[List[Match], str]:
    _, ms, tag = request_matches_raw(code, headers, season_year, session, force_refresh)
    return ms, tag


def fetch_league_matches(
    api_key: str,
    league_code: str,
    cutoff: date,
    pairs: List[Tuple[str, str]],
    force_refresh: bool,
) -> Tuple[List[Match], str, str]:
    key = (api_key or "").strip()
    if not key:
        raise RuntimeError("API_KEY boş.")
    season_year = cutoff.year if cutoff.month >= 7 else cutoff.year - 1
    headers = {"X-Auth-Token": key}
    req = (league_code or "").strip().upper()
    codes = [req] if req not in ("", "AUTO", "ALL") else FREE_CODES
    logs = []
    for i, code in enumerate(codes):
        ms, status = request_matches(code, headers, season_year, SHARED_SESSION, force_refresh)
        logs.append(f"{code}:{status}")
        if ms:
            teams = sorted({m.home for m in ms} | {m.away for m in ms})
            matched = sum(
                1
                for qa, qb in pairs
                if next((t for t in teams if exact_match(t, qa)), None)
                and next((t for t in teams if exact_match(t, qb)), None)
            )
            if matched >= max(1, (len(pairs) + 1) // 2):
                return ms, code, " | ".join(logs)
        if status not in ("CACHE", "400", "403", "404") and i < len(codes) - 1:
            time.sleep(2.0)
    raise ValueError(f"Lig/eşleşme bulunamadı. API: {' | '.join(logs)}")


def pois_pmf(k: int, lam: float) -> float:
    return math.exp(-lam) * (lam ** k) / math.factorial(k)


def card_shell(inner_html: str) -> str:
    return f"""
    <style>
      .radar-wrap * {{ box-sizing: border-box; min-width: 0; }}
      .radar-wrap {{
        background:#0b1324;color:#eef3ff;border:1px solid #233352;border-radius:14px;
        padding:12px;font-family:system-ui,-apple-system,sans-serif;width:100%;max-width:780px;
        overflow-x:hidden;
      }}
      .radar-grid-3 {{ display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin-top:10px;font-size:12.5px; }}
      .radar-grid-4 {{ display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin-top:10px;font-size:12px; }}
      .radar-cell {{ background:#111b2e;border:1px solid #233352;border-radius:10px;padding:9px;overflow-wrap:anywhere; }}
      .radar-note {{
        margin-top:10px;background:#0c1526;border:1px solid #1e2d4a;border-radius:10px;
        padding:9px 11px;font-size:12px;color:#cbd5e1;line-height:1.55;overflow-wrap:anywhere;
      }}
      .radar-tbl {{ width:100%;border-collapse:collapse;font-size:12px;table-layout:fixed; }}
      .radar-tbl th, .radar-tbl td {{ padding:6px 4px;border-bottom:1px solid #1b2842;overflow-wrap:anywhere;text-align:left; }}
      @media (max-width: 600px) {{
        .radar-grid-4 {{ grid-template-columns:repeat(2,minmax(0,1fr)); }}
        .radar-grid-3 {{ grid-template-columns:repeat(1,minmax(0,1fr)); }}
      }}
    </style>
    <div class="radar-wrap">{inner_html}</div>
    """


# ---------------- v6 ----------------
def v6_dixon_coles_draw_prob(lam_a: float, lam_b: float, rho: float = -0.08, max_g: int = 6) -> Tuple[float, Dict[str, float]]:
    probs, p_draw = {}, 0.0
    for i in range(max_g + 1):
        for j in range(max_g + 1):
            base = pois_pmf(i, lam_a) * pois_pmf(j, lam_b)
            tau = 1.0
            if i == 0 and j == 0:
                tau = max(0.2, 1.0 - lam_a * lam_b * rho)
            elif i == 0 and j == 1:
                tau = max(0.2, 1.0 + lam_a * rho)
            elif i == 1 and j == 0:
                tau = max(0.2, 1.0 + lam_b * rho)
            elif i == 1 and j == 1:
                tau = max(0.2, 1.0 - rho)
            p = base * tau
            if i == j:
                p_draw += p
                if i <= 3:
                    probs[f"{i}-{j}"] = p
    band_probs = {k: (v / max(p_draw, 1e-9)) * 100.0 for k, v in probs.items()}
    return min(0.65, max(0.05, p_draw)) * 100.0, band_probs


def v6_team_stats(
    matches: List[Match], team: str, is_home: bool, league_gf: float, league_ga: float, league_x: float
) -> dict:
    ms = [m for m in matches if team in (m.home, m.away)]
    venue_ms = [m for m in ms if (m.home == team) == is_home] or ms
    n_v, n_all = len(venue_ms), len(ms)
    prior_v = 6.0
    raw_gf = sum((m.ft_home if m.home == team else m.ft_away) for m in venue_ms) / max(1, n_v)
    raw_ga = sum((m.ft_away if m.home == team else m.ft_home) for m in venue_ms) / max(1, n_v)
    gf_adj = (n_v * raw_gf + prior_v * league_gf) / (n_v + prior_v)
    ga_adj = (n_v * raw_ga + prior_v * league_ga) / (n_v + prior_v)
    recent = ms[-6:] if n_all >= 6 else ms
    ht_x = (sum(1 for m in recent if m.ht_home == m.ht_away) / max(1, len(recent))) * 100.0
    ft_draws = sum(1 for m in ms if m.ft_home == m.ft_away)
    ft_x_adj = (n_all * (ft_draws / max(1, n_all)) * 100.0 + 10.0 * league_x) / (n_all + 10.0)
    return {"n": n_all, "gf_adj": gf_adj, "ga_adj": ga_adj, "ht_x": ht_x, "ft_x_adj": ft_x_adj}


def v6_common_opponent_signal(matches: List[Match], team_a: str, team_b: str, league_x: float) -> Tuple[int, float, float, str]:
    common_ops = sorted(opponents_of(matches, team_a) & opponents_of(matches, team_b))
    if not common_ops:
        return 0, league_x, 0.0, "Ortak rakip: 0 (Lig tabanına çekildi)"
    sims, x_hits, pairs = [], 0, 0
    for opp in common_ops:
        ma = [m for m in matches if {m.home, m.away} == {team_a, opp}]
        mb = [m for m in matches if {m.home, m.away} == {team_b, opp}]
        for x in ma:
            for y in mb:
                pairs += 1
                oa, ob = outcome_for(x, team_a), outcome_for(y, team_b)
                gda = (x.ft_home - x.ft_away) if x.home == team_a else (x.ft_away - x.ft_home)
                gdb = (y.ft_home - y.ft_away) if y.home == team_b else (y.ft_away - y.ft_home)
                if oa == "B" and ob == "B":
                    x_hits += 1
                    sims.append(100.0)
                elif oa == ob and gda == gdb:
                    sims.append(82.0)
                elif abs(gda - gdb) <= 1:
                    sims.append(64.0)
                elif oa == ob:
                    sims.append(54.0)
                else:
                    sims.append(22.0)
    if not pairs:
        return len(common_ops), league_x, 0.0, "Ortak rakip çifti yok"
    raw_opp_x = 0.55 * (sum(sims) / pairs) + 0.45 * ((x_hits / pairs) * 100.0)
    conf = min(1.0, pairs / 8.0)
    adj_opp_x = conf * raw_opp_x + (1.0 - conf) * league_x
    return len(common_ops), round(adj_opp_x, 1), round(conf * 100.0, 0), f"Ortak: {len(common_ops)} • Çift: {pairs} • Güven: %{conf*100:.0f}"


def v6_chain_balance_signal(matches: List[Match], team_a: str, team_b: str) -> Tuple[float, int]:
    c_set = opponents_of(matches, team_a) & opponents_of(matches, team_b)

    def chain_count(mode: str) -> int:
        d_teams = {
            c
            for c in c_set
            if any(
                (outcome_for(m, c) == "G" if mode == "win" else outcome_for(m, c) == "M")
                for target in (team_a, team_b)
                for m in matches_between(matches, c, target)
            )
        }
        if not d_teams:
            return 0
        e_set = set.intersection(*(opponents_of(matches, d) for d in d_teams))
        return sum(
            1
            for e in e_set
            if any(
                (outcome_for(m, e) == "G" if mode == "win" else outcome_for(m, e) == "M")
                for d in d_teams
                for m in matches_between(matches, e, d)
            )
        )

    w_cnt, l_cnt = chain_count("win"), chain_count("loss")
    tot = w_cnt + l_cnt
    if tot == 0:
        return 50.0, 0
    return round(100.0 - (abs(w_cnt - l_cnt) / tot) * 100.0, 1), tot


def v6_evaluate_draw(matches: List[Match], team_a: str, team_b: str) -> dict:
    total_m = max(1, len(matches))
    league_x = (sum(1 for m in matches if m.ft_home == m.ft_away) / total_m) * 100.0
    league_gf = sum(m.ft_home + m.ft_away for m in matches) / (2.0 * total_m)
    sa = v6_team_stats(matches, team_a, True, league_gf, league_gf, league_x)
    sb = v6_team_stats(matches, team_b, False, league_gf, league_gf, league_x)
    lam_a = max(0.35, min(3.2, (sa["gf_adj"] * sb["ga_adj"]) / max(0.5, league_gf)))
    lam_b = max(0.35, min(3.2, (sb["gf_adj"] * sa["ga_adj"]) / max(0.5, league_gf)))
    exp_total = lam_a + lam_b
    p_dc, band_probs = v6_dixon_coles_draw_prob(lam_a, lam_b, rho=-0.08)
    opp_n, opp_x_adj, opp_conf, opp_note = v6_common_opponent_signal(matches, team_a, team_b, league_x)
    chain_bal, chain_tot = v6_chain_balance_signal(matches, team_a, team_b)
    ht_gap = abs(sa["ht_x"] - sb["ht_x"])
    team_x_avg = 0.5 * (sa["ft_x_adj"] + sb["ft_x_adj"])
    ht_factor = max(0.0, min(100.0, 100.0 - ht_gap * 1.1))
    chain_factor = chain_bal if chain_tot >= 2 else (0.5 * chain_bal + 0.5 * league_x)
    prob_x = 0.42 * p_dc + 0.22 * opp_x_adj + 0.18 * team_x_avg + 0.10 * ht_factor + 0.08 * chain_factor
    if exp_total > 3.25:
        prob_x *= max(0.75, 1.0 - (exp_total - 3.25) * 0.14)
    prob_x = round(min(72.0, max(10.0, prob_x)), 1)
    reasons = []
    if sa["n"] < 8 or sb["n"] < 8:
        reasons.append("Düşük maç örneklemi")
    if exp_total >= 3.35:
        reasons.append("Yüksek gol beklentisi")
    if opp_n >= 2 and opp_conf >= 50 and opp_x_adj < (league_x - 7.0):
        reasons.append("Ortak rakip sapması")
    if ht_gap >= 45.0:
        reasons.append("İY ritim kopukluğu")
    top_band = max(band_probs.items(), key=lambda kv: kv[1])[0] if band_probs else "1-1"
    band = (
        f"0-0 / 1-1 ({top_band})"
        if exp_total < 1.85
        else (f"1-1 / 2-2 ({top_band})" if (sa["ga_adj"] + sb["ga_adj"]) >= 2.55 else f"1-1 ({top_band})")
    )
    strong_edge = (prob_x >= max(36.0, league_x + 7.5)) and (p_dc >= max(24.0, league_x - 1.0))
    watch_edge = prob_x >= max(31.0, league_x + 3.0)
    if reasons:
        verdict, bg, fg = "PAS / FİLTRELENDİ", "#334155", "#e2e8f0"
    elif strong_edge:
        verdict, bg, fg = "YÜKSEK POZİTİF X", "#065f46", "#a7f3d0"
    elif watch_edge:
        verdict, bg, fg = "TEMKİNLİ X", "#1e3a8a", "#bfdbfe"
    else:
        verdict, bg, fg = "DÜŞÜK X / PAS", "#334155", "#cbd5e1"
    return {
        "prob_x": prob_x,
        "league_x": league_x,
        "p_dc": p_dc,
        "opp_n": opp_n,
        "opp_x_adj": opp_x_adj,
        "opp_conf": opp_conf,
        "opp_note": opp_note,
        "chain_bal": chain_bal,
        "ht_gap": ht_gap,
        "exp_total": exp_total,
        "band": band,
        "verdict": verdict,
        "bg": bg,
        "fg": fg,
        "reasons": reasons,
        "strong_edge": strong_edge,
    }


def v6_light_backtest(matches: List[Match], n_samples: int) -> str:
    ordered = sorted(matches, key=lambda m: m.match_date)
    if len(ordered) < 120 or n_samples <= 0:
        return "Backtest: Yetersiz lig geçmişi"
    test_slice = ordered[-n_samples:]
    hits = total = 0
    for idx, m in enumerate(test_slice):
        hist = ordered[: len(ordered) - n_samples + idx]
        if len(hist) < 80:
            continue
        res = v6_evaluate_draw(hist, m.home, m.away)
        if res["strong_edge"] and not res["reasons"]:
            total += 1
            if m.ft_home == m.ft_away:
                hits += 1
    if total == 0:
        return f"Backtest (son {n_samples}): Yüksek pozitif sinyal çıkmadı"
    return f"Backtest (son {n_samples}): {hits}/{total} (%{hits/total*100:.1f} isabet)"


# ---------------- v8 / v10 / v11 / v17 ----------------
def dc_probs_ext(lam_a: float, lam_b: float, rho: float, max_g: int) -> Tuple[float, float, float, str, float]:
    p_h = p_d = p_a = p_high_x = 0.0
    bands: Dict[str, float] = {}
    for i in range(max_g + 1):
        for j in range(max_g + 1):
            base = pois_pmf(i, lam_a) * pois_pmf(j, lam_b)
            tau = 1.0
            if i == 0 and j == 0:
                tau = max(0.2, 1.0 - lam_a * lam_b * rho)
            elif i == 0 and j == 1:
                tau = max(0.2, 1.0 + lam_a * rho)
            elif i == 1 and j == 0:
                tau = max(0.2, 1.0 + lam_b * rho)
            elif i == 1 and j == 1:
                tau = max(0.2, 1.0 - rho)
            p = base * tau
            if i > j:
                p_h += p
            elif i == j:
                p_d += p
                if i >= 2:
                    p_high_x += p
                if i <= (3 if max_g == 6 else 4):
                    bands[f"{i}-{j}"] = p
            else:
                p_a += p
    tot = max(p_h + p_d + p_a, 1e-9)
    top_band = max(bands.items(), key=lambda kv: kv[1])[0] if bands else "1-1"
    return (p_h / tot) * 100.0, (p_d / tot) * 100.0, (p_a / tot) * 100.0, top_band, (p_high_x / tot) * 100.0


def venue_profile_std(matches: List[Match], team: str, is_home: bool, league_g: float, league_x: float) -> dict:
    ms = [m for m in matches if team in (m.home, m.away)]
    vms = [m for m in ms if (m.home == team) == is_home] or ms
    nv, na = len(vms), len(ms)
    prior = 6.0
    raw_gf = sum((m.ft_home if m.home == team else m.ft_away) for m in vms) / max(1, nv)
    raw_ga = sum((m.ft_away if m.home == team else m.ft_home) for m in vms) / max(1, nv)
    gf_adj = (nv * raw_gf + prior * league_g) / (nv + prior)
    ga_adj = (nv * raw_ga + prior * league_g) / (nv + prior)
    recent = ms[-5:] if na >= 5 else ms
    rec_gd = sum(((m.ft_home - m.ft_away) if m.home == team else (m.ft_away - m.ft_home)) for m in recent) / max(1, len(recent))
    rec_pts = (
        sum(
            (3.0 if (m.ft_home > m.ft_away if m.home == team else m.ft_away > m.ft_home) else (1.0 if m.ft_home == m.ft_away else 0.0))
            for m in recent
        )
        / max(1, len(recent))
    )
    ht_x = (sum(1 for m in recent if m.ht_home == m.ht_away) / max(1, len(recent))) * 100.0
    ft_x_raw = (sum(1 for m in ms if m.ft_home == m.ft_away) / max(1, na)) * 100.0
    ft_x_adj = (na * ft_x_raw + 12.0 * league_x) / (na + 12.0)
    return {"n": na, "gf_adj": gf_adj, "ga_adj": ga_adj, "rec_gd": rec_gd, "rec_pts": rec_pts, "ht_x": ht_x, "ft_x_adj": ft_x_adj}


def common_opp_std(matches: List[Match], team_a: str, team_b: str, league_x: float) -> Tuple[int, float, float]:
    ops = sorted(opponents_of(matches, team_a) & opponents_of(matches, team_b))
    if not ops:
        return 0, league_x, 0.0
    sims, x_hits, pairs = [], 0, 0
    for opp in ops:
        ma = [m for m in matches if {m.home, m.away} == {team_a, opp}]
        mb = [m for m in matches if {m.home, m.away} == {team_b, opp}]
        for x in ma:
            for y in mb:
                pairs += 1
                oa, ob = outcome_for(x, team_a), outcome_for(y, team_b)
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
        return len(ops), league_x, 0.0
    raw_x = 0.35 * (sum(sims) / pairs) + 0.65 * ((x_hits / pairs) * 100.0)
    conf = min(1.0, pairs / 8.0)
    return len(ops), round(conf * raw_x + (1.0 - conf) * league_x, 1), round(conf * 100.0, 0)


def eval_radar_variant(
    version: str, matches: List[Match], team_a: str, team_b: str, market_odds_x: float = 0.0, crit_missing: bool = False
) -> dict:
    tot_m = max(1, len(matches))
    league_x = (sum(1 for m in matches if m.ft_home == m.ft_away) / tot_m) * 100.0
    league_g = max(0.6, sum(m.ft_home + m.ft_away for m in matches) / (2.0 * tot_m))
    sa = venue_profile_std(matches, team_a, True, league_g, league_x)
    sb = venue_profile_std(matches, team_b, False, league_g, league_x)
    cap = 3.2 if version == "v8" else 3.4
    lam_a = max(0.35, min(cap, (sa["gf_adj"] * sb["ga_adj"]) / league_g))
    lam_b = max(0.35, min(cap, (sb["gf_adj"] * sa["ga_adj"]) / league_g))
    exp_total = lam_a + lam_b
    lam_diff = abs(lam_a - lam_b)
    rho = (-0.10 if league_g < 1.35 else (-0.08 if league_g < 1.55 else -0.06)) if version == "v8" else (
        -0.10 if league_g < 1.35 else (-0.08 if league_g < 1.55 else -0.05)
    )
    max_g = 6 if version == "v8" else 7
    p_h, p_dc_x, p_a, top_band, p_high_x = dc_probs_ext(lam_a, lam_b, rho=rho, max_g=max_g)
    opp_n, opp_x, opp_conf = common_opp_std(matches, team_a, team_b, league_x)
    ht_gap = abs(sa["ht_x"] - sb["ht_x"])
    team_x_avg = 0.5 * (sa["ft_x_adj"] + sb["ft_x_adj"])
    ht_factor = max(0.0, min(100.0, 100.0 - ht_gap * 1.1))

    if version == "v8":
        dir_edge = (lam_b - lam_a) + 0.30 * (sb["rec_gd"] - sa["rec_gd"]) + 0.20 * (sb["rec_pts"] - sa["rec_pts"])
        dir_pick = "2 (Dep)" if dir_edge >= 0.35 else ("1 (İç)" if dir_edge <= -0.35 else "Dengeli")
        dir_conf = min(84.0, max(45.0, 50.0 + abs(dir_edge) * 19.0))
        prob_x = 0.52 * p_dc_x + 0.24 * opp_x + 0.16 * team_x_avg + 0.08 * ht_factor
        if exp_total > 3.15:
            prob_x *= max(0.72, 1.0 - (exp_total - 3.15) * 0.16)
        if abs(dir_edge) >= 0.35:
            prob_x *= max(0.70, 1.0 - min(0.30, abs(dir_edge) * 0.22))
    elif version == "v10":
        dir_edge = (lam_b - lam_a) + 0.30 * (sb["rec_gd"] - sa["rec_gd"]) + 0.20 * (sb["rec_pts"] - sa["rec_pts"])
        dir_pick = "2 (Dep)" if dir_edge >= 0.55 else ("1 (İç)" if dir_edge <= -0.55 else "Dengeli")
        dir_conf = min(86.0, max(45.0, 50.0 + abs(dir_edge) * 18.0))
        prob_x = 0.52 * p_dc_x + 0.24 * opp_x + 0.16 * team_x_avg + 0.08 * ht_factor
        if exp_total > 3.15:
            pen = min(0.12, (exp_total - 3.15) * 0.08)
            if lam_diff < 0.25:
                pen *= 0.40
            prob_x *= 1.0 - pen
        if abs(dir_edge) >= 0.55:
            prob_x *= max(0.76, 1.0 - min(0.24, abs(dir_edge) * 0.16))
    elif version == "v11":
        dir_edge = (lam_b - lam_a) + 0.30 * (sb["rec_gd"] - sa["rec_gd"]) + 0.20 * (sb["rec_pts"] - sa["rec_pts"])
        dir_pick = "2 (Dep)" if dir_edge >= 0.65 else ("1 (İç)" if dir_edge <= -0.65 else "Dengeli")
        dir_conf = min(86.0, max(45.0, 50.0 + abs(dir_edge) * 18.0))
        opp_w = 0.24 * (0.45 + 0.55 * (opp_conf / 100.0))
        prob_x = (0.52 + (0.24 - opp_w)) * p_dc_x + opp_w * opp_x + 0.16 * team_x_avg + 0.08 * ht_factor
        if exp_total > 3.15:
            pen = min(0.10, (exp_total - 3.15) * 0.07)
            if lam_diff < 0.30:
                pen *= 0.35
            prob_x *= 1.0 - pen
        if abs(dir_edge) >= 0.65:
            prob_x *= max(0.80, 1.0 - min(0.20, abs(dir_edge) * 0.14))
    else:
        dir_edge = (lam_b - lam_a) + 0.25 * (sb["rec_gd"] - sa["rec_gd"]) + 0.15 * (sb["rec_pts"] - sa["rec_pts"])
        dir_pick = "2 (Dep)" if dir_edge >= 0.72 else ("1 (İç)" if dir_edge <= -0.72 else "Dengeli")
        dir_conf = min(88.0, max(48.0, 52.0 + abs(dir_edge) * 19.0))
        opp_w = 0.22 * (0.35 + 0.65 * (opp_conf / 100.0))
        prob_x = (0.54 + (0.22 - opp_w)) * p_dc_x + opp_w * opp_x + 0.16 * team_x_avg + 0.08 * ht_factor
        if abs(dir_edge) >= 0.75 or lam_diff >= 0.85:
            prob_x *= max(0.78, 1.0 - min(0.22, max((abs(dir_edge) - 0.75) * 0.16, (lam_diff - 0.85) * 0.18)))

    prob_x = round(min(68.0, max(8.0, prob_x)), 1)
    x_edge = round(prob_x - league_x, 1)
    market_note, market_ok = "Piyasa girilmedi", True
    if market_odds_x and market_odds_x > 1.05:
        imp_x = (1.0 / market_odds_x) * 100.0
        gap_m = prob_x - imp_x
        market_note = f"Piyasa X: %{imp_x:.1f} ({gap_m:+.1f})"
        market_ok = gap_m >= -5.0

    blocks = []
    if sa["n"] < 8 or sb["n"] < 8:
        blocks.append("Düşük örneklem")
    if crit_missing:
        blocks.append("Kritik eksik")
    if version == "v8" and exp_total >= 3.25:
        blocks.append("Yüksek gol beklentisi")
    if not market_ok:
        blocks.append("Piyasa uyuşmazlığı")

    win_gap = max(p_h, p_a) - p_dc_x
    kind = "PAS"
    gate_diag = ""
    if version == "v8":
        strong_x = (not blocks) and (abs(dir_edge) < 0.35) and (p_dc_x >= league_x + 3.0) and (opp_x >= league_x) and (prob_x >= league_x + 4.5)
        if blocks:
            decision, bg, fg = "PAS / FİLTRELENDİ", "#334155", "#e2e8f0"
        elif strong_x:
            decision, bg, fg = "NET X ADAYI", "#065f46", "#a7f3d0"
        elif abs(dir_edge) >= 0.55 and dir_conf >= 60.0:
            decision, bg, fg = f"YÖNLÜ {dir_pick} (%{dir_conf:.0f})", "#1e3a8a", "#bfdbfe"
        else:
            decision, bg, fg = "PAS / AYRIM YOK", "#334155", "#cbd5e1"
        band = f"{'0-0 / 1-1' if exp_total < 1.85 else ('1-1 / 2-2' if exp_total >= 2.75 else '1-1')} ({top_band})"
    elif version == "v10":
        high_goal_draw = (exp_total >= 3.00) and (lam_diff < 0.30) and (p_high_x >= 6.0)
        strong_x = (not blocks) and (abs(dir_edge) < 0.55) and (p_dc_x >= league_x + 1.2) and (opp_x >= league_x - 1.5) and (prob_x >= league_x + 2.0)
        if blocks:
            decision, bg, fg = "PAS / FİLTRELENDİ", "#334155", "#e2e8f0"
        elif strong_x and high_goal_draw:
            decision, bg, fg = "GOLLÜ X ADAYI", "#92400e", "#fde68a"
        elif strong_x:
            decision, bg, fg = "NET X ADAYI", "#065f46", "#a7f3d0"
        elif abs(dir_edge) >= 0.75 and dir_conf >= 65.0:
            decision, bg, fg = f"YÖNLÜ {dir_pick} (%{dir_conf:.0f})", "#1e3a8a", "#bfdbfe"
        else:
            decision, bg, fg = "PAS / AYRIM YOK", "#334155", "#cbd5e1"
        band = f"{'2-2 / 3-3+' if high_goal_draw else ('0-0 / 1-1' if exp_total < 1.90 else ('1-1 / 2-2' if exp_total >= 2.65 else '1-1'))} ({top_band})"
    elif version == "v11":
        gates = int(abs(dir_edge) < 0.60) + int(p_dc_x >= league_x + 0.5) + int(opp_x >= league_x - 2.5) + int(prob_x >= league_x + 0.8)
        high_goal_draw = (exp_total >= 2.95) and (lam_diff < 0.35) and (p_high_x >= 5.5)
        if blocks:
            decision, bg, fg = "PAS / FİLTRELENDİ", "#334155", "#e2e8f0"
        elif gates >= 3 and high_goal_draw:
            decision, bg, fg = f"GOLLÜ X ADAYI ({gates}/4)", "#92400e", "#fde68a"
        elif gates >= 3:
            decision, bg, fg = f"NET X ADAYI ({gates}/4)", "#065f46", "#a7f3d0"
        elif gates == 2 and x_edge >= -0.8 and abs(dir_edge) < 0.70:
            decision, bg, fg = f"ZAYIF X / TAKİP ({gates}/4)", "#5b21b6", "#ede9fe"
        elif abs(dir_edge) >= 0.85 and dir_conf >= 66.0:
            decision, bg, fg = f"YÖNLÜ {dir_pick} (%{dir_conf:.0f})", "#1e3a8a", "#bfdbfe"
        else:
            decision, bg, fg = "PAS / AYRIM YOK", "#334155", "#cbd5e1"
        band = f"{'2-2 / 3-3+' if high_goal_draw else ('0-0 / 1-1' if exp_total < 1.90 else ('1-1 / 2-2' if exp_total >= 2.65 else '1-1'))} ({top_band})"
    else:
        hard_lopsided = (abs(dir_edge) >= 0.85 and win_gap >= 24.0) or (lam_diff >= 0.95 and win_gap >= 26.0)
        high_goal_draw = (not hard_lopsided) and (exp_total >= 2.80) and (lam_diff < 0.55) and (p_high_x >= 3.8)
        g_dir, g_dc, g_opp, g_edge = abs(dir_edge) < 0.72, p_dc_x >= league_x - 0.2, opp_x >= league_x - 3.0, x_edge >= -0.9
        gates = int(g_dir) + int(g_dc) + int(g_opp) + int(g_edge)
        gate_diag = f"Yön:{int(g_dir)} DC:{int(g_dc)} Ort:{int(g_opp)} Fark:{int(g_edge)} Gap:{win_gap:.1f}"
        if blocks:
            decision, bg, fg, kind = "PAS / FİLTRELENDİ", "#334155", "#e2e8f0", "PAS"
        elif hard_lopsided and abs(dir_edge) >= 0.72:
            decision, bg, fg, kind = f"YÖNLÜ {dir_pick} (%{dir_conf:.0f})", "#1e3a8a", "#bfdbfe", "YON"
        elif high_goal_draw and gates >= 2:
            decision, bg, fg, kind = f"GOLLÜ X ({gates}/4)", "#b45309", "#fef08a", "X_GOLLU"
        elif (not hard_lopsided) and gates >= 3:
            decision, bg, fg, kind = f"NET X ({gates}/4)", "#065f46", "#a7f3d0", "X_NET"
        elif (not hard_lopsided) and gates == 2 and (x_edge >= -0.5 or p_dc_x >= league_x + 0.3):
            decision, bg, fg, kind = f"TAKİP X ({gates}/4)", "#5b21b6", "#ede9fe", "X_TAKIP"
        else:
            decision, bg, fg, kind = "PAS / AYRIM YOK", "#334155", "#cbd5e1", "PAS"
        band = f"{'2-2 / 3-3+' if high_goal_draw else ('0-0 / 1-1' if exp_total < 1.90 else ('1-1 / 2-2' if exp_total >= 2.65 else '1-1'))} ({top_band})"

    return {
        "league_x": league_x,
        "prob_x": prob_x,
        "x_edge": x_edge,
        "p_dc_x": p_dc_x,
        "opp_x": opp_x,
        "opp_n": opp_n,
        "opp_conf": opp_conf,
        "ht_gap": ht_gap,
        "exp_total": exp_total,
        "dir_edge": dir_edge,
        "band": band,
        "market_note": market_note,
        "blocks": blocks,
        "decision": decision,
        "bg": bg,
        "fg": fg,
        "kind": kind,
        "gate_diag": gate_diag,
    }


def separation_audit_ext(version: str, matches: List[Match], pair_n: int, lookback_n: int) -> str:
    ordered = sorted(matches, key=lambda m: m.match_date)
    if len(ordered) < 120 or pair_n <= 0:
        return "Ayrım Testi: Yetersiz geçmiş"
    pool = ordered[-min(len(ordered) - 80, max(lookback_n, pair_n * 6)) :]
    draws, non_draws = [], []
    for m in reversed(pool):
        idx = ordered.index(m)
        hist = ordered[:idx]
        if len(hist) < 80:
            continue
        sc = eval_radar_variant(version, hist, m.home, m.away)["prob_x"]
        if m.ft_home == m.ft_away and len(draws) < pair_n:
            draws.append(sc)
        elif m.ft_home != m.ft_away and len(non_draws) < pair_n:
            non_draws.append(sc)
        if len(draws) >= pair_n and len(non_draws) >= pair_n:
            break
    if not draws or not non_draws:
        return "Ayrım Testi: Yeterli X/1-2 çifti yok"
    avg_d, avg_nd = sum(draws) / len(draws), sum(non_draws) / len(non_draws)
    wins = sum(1.0 if d > nd else (0.5 if d == nd else 0.0) for d in draws for nd in non_draws)
    auc = (wins / (len(draws) * len(non_draws))) * 100.0
    return f"Ayrım ({len(draws)}X/{len(non_draws)}G-M): Ort X %{avg_d:.1f} vs %{avg_nd:.1f} (Fark {avg_d - avg_nd:+.1f}) • Ayrım Gücü %{auc:.0f}"


def render_std_card(title: str, r: dict, code: str, cutoff: date, log_head: str, audit_txt: str) -> str:
    blk_txt = " • ".join(r["blocks"]) if r["blocks"] else "Engel yok"
    extra = f" • {r['gate_diag']}" if r.get("gate_diag") else ""
    return card_shell(f"""
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
        <div style="font-size:12.5px;color:#93a4c3;">{title} • Lig: {code} (Taban X: %{r['league_x']:.1f}) • &le; {cutoff.isoformat()} • {log_head}</div>
        <span style="background:{r['bg']};color:{r['fg']};padding:5px 12px;border-radius:999px;font-size:12px;font-weight:800;">{r['decision']}</span>
      </div>
      <div class="radar-grid-4">
        <div class="radar-cell">X Skoru: <b>%{r['prob_x']}</b> ({r['x_edge']:+.1f})</div>
        <div class="radar-cell">Dixon-Coles X: <b>%{r['p_dc_x']:.1f}</b></div>
        <div class="radar-cell">Ortak X: <b>%{r['opp_x']:.1f}</b></div>
        <div class="radar-cell">Senaryo: <b>{r['band']}</b></div>
      </div>
      <div class="radar-note">
        Ortak: {r['opp_n']} (Güven %{r['opp_conf']:.0f}) • Yön Farkı: {r['dir_edge']:+.2f} • İY Farkı: %{r['ht_gap']:.0f} • Gol Beklenti: {r['exp_total']:.2f} • {r['market_note']}<br>
        <span style="color:#93a4c3;">Filtre: {blk_txt}{extra} • {audit_txt}</span>
      </div>
    """)


def load_day_matches_like_board(api_key: str, lig_kodu: str, target_day: date, force_refresh: bool) -> Tuple[List[dict], str]:
    key = (api_key or "").strip()
    if not key:
        return [], "API_KEY boş"
    season_year = target_day.year if target_day.month >= 7 else target_day.year - 1
    headers = {"X-Auth-Token": key}
    req = (lig_kodu or "AUTO").strip().upper()
    codes = FREE_CODES if req in ("AUTO", "ALL") else [req]

    collected: List[dict] = []
    tags: List[str] = []
    for idx, code in enumerate(codes):
        rows, _, tag = request_matches_raw(code, headers, season_year, SHARED_SESSION, force_refresh)
        tags.append(f"{code}:{tag}")
        for r in rows:
            if r.get("d") == target_day.isoformat():
                item = dict(r)
                item["_code"] = code
                collected.append(item)
        if req not in ("AUTO", "ALL"):
            break
        if tag not in ("CACHE", "400", "403", "404") and idx < len(codes) - 1:
            time.sleep(0.5)
    return collected, " | ".join(tags)


def run_analysis(payload: dict) -> dict:
    api_key = (payload.get("api_key") or API_KEY).strip()
    lig_kodu = (payload.get("lig_kodu") or "AUTO").strip().upper()
    if lig_kodu not in VALID_LIG_CODES:
        lig_kodu = "AUTO"
    tarih_str = (payload.get("tarih") or "20.12.2026").strip()
    takim_ikilisi = (payload.get("takim_ikilisi") or "").strip()
    toplu_maclar = (payload.get("toplu_maclar") or "").strip()
    piyasa_x = float(payload.get("piyasa_x_orani") or 0.0)
    kritik_eksik = bool(payload.get("kritik_eksik", False))
    backtest_n = int(payload.get("backtest_son_n") or 80)
    ayrim_n = int(payload.get("ayrim_test_cift") or 6)
    force_refresh = bool(payload.get("zorla_yenile", False))

    cutoff = parse_date(tarih_str)
    bulk_items = parse_bulk(toplu_maclar)
    pairs_for_league = [(a, b) for a, b, _ in bulk_items] if bulk_items else [split_pair(takim_ikilisi)]
    raw, code, log = fetch_league_matches(api_key, lig_kodu, cutoff, pairs_for_league, force_refresh)
    filtered = [m for m in raw if m.match_date <= cutoff]
    teams = sorted({m.home for m in filtered} | {m.away for m in filtered})

    qa, qb = split_pair(takim_ikilisi)
    ta = next((t for t in teams if exact_match(t, qa)), None)
    tb = next((t for t in teams if t != ta and exact_match(t, qb)), None)
    if not ta or not tb:
        return {"ok": False, "error": f"Eşleşme bulunamadı ({qa}/{qb}).", "code": code, "log": log}

    log_head = log.split(" | ")[0]
    r6 = v6_evaluate_draw(filtered, ta, tb)
    bt6 = v6_light_backtest(filtered, backtest_n)
    filt6 = " • ".join(r6["reasons"]) if r6["reasons"] else "Filtreler temiz"
    html_v6 = card_shell(f"""
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
        <div style="font-size:12.5px;color:#93a4c3;">Beraberlik Radarı v6 • Lig: {code} (Taban X: %{r6['league_x']:.1f}) • &le; {cutoff.isoformat()} • {log_head}</div>
        <span style="background:{r6['bg']};color:{r6['fg']};padding:5px 12px;border-radius:999px;font-size:12px;font-weight:800;">X: %{r6['prob_x']} • {r6['verdict']}</span>
      </div>
      <div class="radar-grid-3">
        <div class="radar-cell">En Yakın Senaryo: <b>{r6['band']}</b></div>
        <div class="radar-cell">Dixon-Coles X: <b>%{r6['p_dc']:.1f}</b></div>
        <div class="radar-cell">Ortak X (Çekilmiş): <b>%{r6['opp_x_adj']:.1f}</b></div>
      </div>
      <div class="radar-note">
        {r6['opp_note']} • Zincir Denge: %{r6['chain_bal']:.0f} • İY Farkı: %{r6['ht_gap']:.0f} • Beklenen Gol: {r6['exp_total']:.2f}<br>
        <span style="color:#93a4c3;">Disiplin: {filt6} • {bt6}</span>
      </div>
    """)

    r8 = eval_radar_variant("v8", filtered, ta, tb, piyasa_x, kritik_eksik)
    r10 = eval_radar_variant("v10", filtered, ta, tb, piyasa_x, kritik_eksik)
    r11 = eval_radar_variant("v11", filtered, ta, tb, piyasa_x, kritik_eksik)
    r17 = eval_radar_variant("v17", filtered, ta, tb, piyasa_x, kritik_eksik)

    html_v8 = render_std_card("Beraberlik Radarı v8", r8, code, cutoff, log_head, separation_audit_ext("v8", filtered, ayrim_n, backtest_n))
    html_v10 = render_std_card("Beraberlik Radarı v10", r10, code, cutoff, log_head, separation_audit_ext("v10", filtered, ayrim_n, backtest_n))
    html_v11 = render_std_card("Beraberlik Radarı v11", r11, code, cutoff, log_head, separation_audit_ext("v11", filtered, ayrim_n, backtest_n))

    if bulk_items:
        rows_html, x_hit, x_tot, false_x, dir_hit, dir_tot = [], 0, 0, 0, 0, 0
        for qa_i, qb_i, sc in bulk_items:
            ta_i = next((t for t in teams if exact_match(t, qa_i)), qa_i)
            tb_i = next((t for t in teams if t != ta_i and exact_match(t, qb_i)), qb_i)
            if ta_i in teams and tb_i in teams:
                ri = eval_radar_variant("v17", filtered, ta_i, tb_i, piyasa_x, kritik_eksik)
            else:
                ri = {"decision": "BULUNAMADI", "bg": "#334155", "fg": "#cbd5e1", "prob_x": 0.0, "x_edge": 0.0, "band": "-", "kind": "PAS"}
            res_txt = f"{sc[0]}-{sc[1]}" if sc else "-"
            tag = "-"
            if sc:
                is_draw = sc[0] == sc[1]
                pred_x = ri["kind"].startswith("X_")
                if ri["kind"] == "YON":
                    dir_tot += 1
                    pred_dir = "1" if "1 (" in ri["decision"] else "2"
                    real_dir = "1" if sc[0] > sc[1] else ("2" if sc[1] > sc[0] else "X")
                    if pred_dir == real_dir:
                        dir_hit += 1
                        tag = "OK"
                    else:
                        tag = "TERS"
                elif pred_x and is_draw:
                    x_hit += 1
                    x_tot += 1
                    tag = "OK"
                elif pred_x and not is_draw:
                    false_x += 1
                    x_tot += 1
                    tag = "SAHTE X"
                elif (not pred_x) and is_draw:
                    x_tot += 1
                    tag = "KAÇAN X"
                else:
                    tag = "PAS OK"
            rows_html.append(
                f"<tr><td>#{len(rows_html)+1}</td><td><span style='background:{ri['bg']};color:{ri['fg']};padding:2px 7px;border-radius:999px;font-weight:700;'>{ri['decision']}</span></td>"
                f"<td>%{ri['prob_x']} ({ri['x_edge']:+.1f})</td><td>{ri['band']}</td><td><b>{res_txt}</b></td><td>{tag}</td></tr>"
            )
        summary = f"X: {x_hit}/{x_tot} • Sahte X: {false_x} • Yönlü: {dir_hit}/{dir_tot}"
        html_v17 = card_shell(f"""
          <div style="font-size:12.5px;color:#93a4c3;margin-bottom:8px;">Beraberlik Radarı v17 • Lig: {code} • {summary} • {log_head}</div>
          <table class="radar-tbl">
            <tr style="color:#93a4c3;border-bottom:1px solid #233352;"><th>Maç</th><th>Karar</th><th>X Skoru</th><th>Senaryo</th><th>Skor</th><th>Durum</th></tr>
            {''.join(rows_html)}
          </table>
        """)
    else:
        html_v17 = render_std_card("Beraberlik Radarı v17", r17, code, cutoff, log_head, separation_audit_ext("v17", filtered, ayrim_n, backtest_n))

    return {
        "ok": True,
        "code": code,
        "tabs": {"v6": html_v6, "v8": html_v8, "v10": html_v10, "v11": html_v11, "v17": html_v17},
    }


PAGE_HTML = """
<!doctype html>
<html lang="tr">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Beraberlik Radarı Birleşik (v6 / v8 / v10 / v11 / v17)</title>
  <style>
    * { box-sizing: border-box; }
    body { margin:0; padding:12px; background:#070d19; color:#eef3ff; font-family:system-ui,-apple-system,sans-serif; }
    .panel-wrap {
      width:100%; max-width:780px; margin:0 auto 12px auto;
      background:#0b1324; border:1px solid #233352; border-radius:14px; padding:12px;
      display:flex; flex-direction:column; gap:8px;
    }
    label { font-size:12px; color:#93a4c3; display:block; margin-bottom:2px; }
    select, input, textarea {
      width:100%; padding:9px 10px; border-radius:8px; border:1px solid #233352;
      background:#111b2e; color:#eef3ff; font-size:13px;
    }
    button {
      width:100%; padding:10px 12px; border:0; border-radius:8px;
      font-size:13.5px; font-weight:700; cursor:pointer; color:#fff;
    }
    .btn-get { background:#0284c7; }
    .btn-run { background:#2563eb; }
    .tabs-wrap { max-width:780px; margin:0 auto; }
    .tab-bar { display:flex; gap:6px; flex-wrap:wrap; margin-bottom:10px; }
    .tab-btn {
      width:auto; padding:7px 14px; border-radius:8px; background:#111b2e;
      color:#cbd5e1; border:1px solid #233352; font-size:12.5px;
    }
    .tab-btn.active { background:#2563eb; color:#fff; border-color:#3b82f6; }
    .tab-pane { display:none; }
    .tab-pane.active { display:block; }
  </style>
</head>
<body>
  <div class="panel-wrap">
    <div>
      <label for="lig_dd">Lig</label>
      <select id="lig_dd">
        {% for label, val in lig_options %}
          <option value="{{ val }}">{{ label }}</option>
        {% endfor %}
      </select>
    </div>
    <div>
      <label for="mac_dd">Maçlar</label>
      <select id="mac_dd"><option value="">Önce Maçları Getir</option></select>
    </div>
    <div>
      <label for="api_txt">API Key</label>
      <input id="api_txt" type="password" value="{{ api_key }}" placeholder="football-data.org v4 API Key">
    </div>
    <div>
      <label for="tarih_txt">Tarih (GG.AA.YYYY)</label>
      <input id="tarih_txt" type="text" value="20.12.2026">
    </div>
    <button class="btn-get" onclick="fetchMatches()">Maçları Getir</button>
    <button class="btn-run" onclick="runRadar()">Analizi Çalıştır</button>
    <div id="durum_lbl" style="color:#93a4c3;font-size:12px;">Hazır</div>
  </div>

  <div class="tabs-wrap">
    <div class="tab-bar">
      <button class="tab-btn active" data-tab="v6" onclick="switchTab('v6')">v6</button>
      <button class="tab-btn" data-tab="v8" onclick="switchTab('v8')">v8</button>
      <button class="tab-btn" data-tab="v10" onclick="switchTab('v10')">v10</button>
      <button class="tab-btn" data-tab="v11" onclick="switchTab('v11')">v11</button>
      <button class="tab-btn" data-tab="v17" onclick="switchTab('v17')">v17</button>
    </div>
    <div id="pane-v6" class="tab-pane active"></div>
    <div id="pane-v8" class="tab-pane"></div>
    <div id="pane-v10" class="tab-pane"></div>
    <div id="pane-v11" class="tab-pane"></div>
    <div id="pane-v17" class="tab-pane"></div>
  </div>

  <script>
    let matchesMap = {};
    function switchTab(name) {
      for (const t of ["v6","v8","v10","v11","v17"]) {
        document.getElementById("pane-" + t).classList.toggle("active", t === name);
        document.querySelector('[data-tab="' + t + '"]').classList.toggle("active", t === name);
      }
    }
    async function fetchMatches() {
      const durum = document.getElementById("durum_lbl");
      durum.textContent = "Maçlar getiriliyor...";
      const res = await fetch("/api/matches", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({
          api_key: document.getElementById("api_txt").value,
          lig_kodu: document.getElementById("lig_dd").value,
          tarih: document.getElementById("tarih_txt").value
        })
      });
      const data = await res.json();
      const sel = document.getElementById("mac_dd");
      sel.innerHTML = "";
      matchesMap = {};
      if (!data.ok || !data.matches.length) {
        sel.innerHTML = '<option value="">Maç bulunamadı</option>';
        durum.textContent = data.tag_info || "Maç yok";
        return;
      }
      data.matches.forEach((m, i) => {
        const key = String(m.id || (m._code + "_" + i));
        matchesMap[key] = m;
        const opt = document.createElement("option");
        opt.value = key;
        const ek = (m.status === "FINISHED" && m.fth !== null && m.fta !== null)
          ? `(${m.fth}-${m.fta})` : `[${m.saat || m.status || "None"}]`;
        const prefix = (document.getElementById("lig_dd").value === "AUTO" && m._code) ? `[${m._code}] ` : "";
        opt.textContent = `${prefix}${m.h} - ${m.a} ${ek}`;
        sel.appendChild(opt);
      });
      durum.textContent = `${data.matches.length} maç (${data.tag_info})`;
      await runRadar();
    }
    async function runRadar() {
      const durum = document.getElementById("durum_lbl");
      const selKey = document.getElementById("mac_dd").value;
      const m = matchesMap[selKey];
      const pair = m ? `${m.h} / ${m.a}` : "";
      const lig = (document.getElementById("lig_dd").value === "AUTO" && m && m._code)
        ? m._code : document.getElementById("lig_dd").value;
      durum.textContent = "Analiz hesaplanıyor...";
      const res = await fetch("/api/analyze", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({
          api_key: document.getElementById("api_txt").value,
          lig_kodu: lig,
          tarih: document.getElementById("tarih_txt").value,
          takim_ikilisi: pair
        })
      });
      const data = await res.json();
      if (!data.ok) {
        durum.textContent = data.error || "Hata";
        return;
      }
      for (const t of ["v6","v8","v10","v11","v17"]) {
        document.getElementById("pane-" + t).innerHTML = data.tabs[t] || "";
      }
      durum.textContent = `Tamam (${data.code})`;
    }
    window.addEventListener("load", fetchMatches);
  </script>
</body>
</html>
"""


@app.route("/")
def index():
    return render_template_string(PAGE_HTML, lig_options=LIG_SECENEKLERI, api_key=API_KEY)


@app.route("/api/matches", methods=["POST"])
def api_matches():
    payload = request.get_json(silent=True) or {}
    key = (payload.get("api_key") or API_KEY).strip()
    lig = (payload.get("lig_kodu") or "AUTO").strip().upper()
    tarih_str = (payload.get("tarih") or "20.12.2026").strip()
    try:
        day = parse_date(tarih_str)
        rows, tag_info = load_day_matches_like_board(key, lig, day, False)
        return jsonify({"ok": True, "matches": rows, "tag_info": tag_info})
    except Exception as exc:
        return jsonify({"ok": False, "matches": [], "tag_info": str(exc)})


@app.route("/api/analyze", methods=["POST"])
def api_analyze():
    payload = request.get_json(silent=True) or {}
    try:
        result = run_analysis(payload)
        return jsonify(result)
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")))
