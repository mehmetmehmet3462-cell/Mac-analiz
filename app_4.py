import os
import re
import time
import json
import math
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timezone
from difflib import SequenceMatcher
from typing import Dict, List, Optional, Set, Tuple

import requests
import pandas as pd
from flask import Flask, request, render_template_string

app = Flask(__name__)

DEFAULT_API_KEY = "6b0a71bd98f343359c26266972effd19"
DEFAULT_PAIR = "Crystal palace/arsenal"
DEFAULT_LEAGUE = "AUTO"
DEFAULT_DATE = "27.12.2026"
DEFAULT_EKSIK = (
    "CRYSTAL PALACE: Jean-Philippe Mateta – Forvet – Arka adale sakatlığı. "
    "Ismaïla Sarr – Kanat – Kasık sakatlığı. Quinten Timber – Orta saha – Ayak bileği sakatlığı. "
    "Ben Chilwell – Sol bek – Baldır sakatlığı. Cheick Doucouré – Orta saha – Sakatlık. "
    "Honest Ahanor – Defans – Uyluk sakatlığı.  ARSENAL: Bukayo Saka – Kanat – Uyluk sakatlığı."
)

CACHE_FILE = os.environ.get("FD_CACHE_FILE", "/tmp/fd_matches_cache.json")
SHARED_MEM_CACHE: Dict[str, List[dict]] = {}
SHARED_V14_CACHE: Dict[tuple, dict] = {}
SHARED_SESSION = requests.Session()
SHARED_REFRESHED_KEYS: Set[str] = set()


def _parse_pair(raw: str) -> Tuple[str, str]:
    parts = re.split(r"\s*(?:/|-|–|—|vs\.?)\s*", (raw or "").strip(), maxsplit=1, flags=re.IGNORECASE)
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise ValueError("TAKIM_IKILISI 'Takım A / Takım B' veya 'Takım A - Takım B' olmalı.")
    return parts[0].strip(), parts[1].strip()


def _parse_date(v: str) -> date:
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(v.strip(), fmt).date()
        except ValueError:
            continue
    raise ValueError("Tarih formatı GG.AA.YYYY olmalı.")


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


def _exact_match(team: str, q: str) -> bool:
    t, qn = _norm_simple(team), _norm_simple(q)
    if not t or not qn:
        return False
    if t == qn or re.search(rf"\b{re.escape(qn)}\b", t) or re.search(rf"\b{re.escape(t)}\b", qn):
        return True
    qt = [w for w in qn.split() if len(w) >= 4]
    return any(w in tt for w in qt for tt in t.split())


@dataclass(frozen=True)
class Match:
    match_date: date
    home: str
    away: str
    ht_home: int
    ht_away: int
    ft_home: int
    ft_away: int


def _dicts_to_matches(rows: List[dict]) -> List[Match]:
    return [Match(date.fromisoformat(r["d"]), r["h"], r["a"], r["hth"], r["hta"], r["fth"], r["fta"]) for r in rows]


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
        parent = os.path.dirname(CACHE_FILE)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(SHARED_MEM_CACHE, f)
    except Exception:
        pass


def _request_matches(code: str, headers: dict, season_year: int, force_refresh: bool) -> Tuple[List[Match], str]:
    cache = _load_disk_cache(force_refresh)
    key = f"{code}_{season_year}"
    skip_cache = force_refresh and (key not in SHARED_REFRESHED_KEYS)
    if not skip_cache and key in cache and cache[key]:
        return _dicts_to_matches(cache[key]), "CACHE"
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
                if item.get("status") != "FINISHED":
                    continue
                ft = item.get("score", {}).get("fullTime", {})
                ht = item.get("score", {}).get("halfTime", {})
                if ft.get("home") is None or ft.get("away") is None:
                    continue
                d_str = str(item.get("utcDate", ""))[:10]
                if not d_str:
                    continue
                rows.append({
                    "d": d_str, "h": item["homeTeam"]["name"], "a": item["awayTeam"]["name"],
                    "hth": int(ht.get("home") or 0), "hta": int(ht.get("away") or 0),
                    "fth": int(ft["home"]), "fta": int(ft["away"]),
                })
            if rows:
                SHARED_MEM_CACHE[key] = rows
                SHARED_REFRESHED_KEYS.add(key)
                _save_disk_cache()
                return _dicts_to_matches(rows), "OK"
            last_err = "boş"
        elif r.status_code == 429:
            last_err = "429"
            time.sleep(2.0)
        else:
            last_err = str(r.status_code)
            break
    return [], last_err


def _fetch_shared_league(api_key: str, lig_kodu: str, cutoff: date, q_a: str, q_b: str, force_refresh: bool, codes_order: List[str]):
    key = (api_key or "").strip()
    if not key:
        raise RuntimeError("API_KEY boş.")
    season_year = cutoff.year if cutoff.month >= 7 else cutoff.year - 1
    headers = {"X-Auth-Token": key}
    req = (lig_kodu or "").strip().upper()
    codes = [req] if req not in ("", "AUTO", "ALL") else codes_order
    logs = []
    for i, code in enumerate(codes):
        ms, status = _request_matches(code, headers, season_year, force_refresh)
        logs.append(f"{code}:{status}")
        if ms:
            teams = sorted({m.home for m in ms} | {m.away for m in ms})
            a = next((t for t in teams if _exact_match(t, q_a)), None)
            b = next((t for t in teams if t != a and _exact_match(t, q_b)), None)
            if a and b:
                return ms, code, a, b, " | ".join(logs)
        if status not in ("CACHE", "400", "403", "404") and i < len(codes) - 1:
            time.sleep(0.5)
    raise ValueError(f"Eşleşme bulunamadı ({q_a}/{q_b}). API: {' | '.join(logs)}")


def _pois_pmf(k: int, lam: float) -> float:
    return math.exp(-lam) * (lam ** k) / math.factorial(k)


def _outcome_for(m: Match, team: str) -> str:
    gf, ga = (m.ft_home, m.ft_away) if m.home == team else (m.ft_away, m.ft_home)
    return "G" if gf > ga else ("M" if gf < ga else "B")


def _opponents_of(matches: List[Match], team: str) -> Set[str]:
    return {m.away if m.home == team else m.home for m in matches if team in (m.home, m.away)}


def _common_opp_signal(matches: List[Match], team_a: str, team_b: str, league_x: float, mode: str) -> Tuple[int, float, float, str]:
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
                    sims.append(64.0 if mode == "v6" else 62.0)
                elif oa == ob:
                    sims.append(54.0 if mode == "v6" else 50.0)
                else:
                    sims.append(22.0 if mode == "v6" else 18.0)
    if not pairs:
        return len(ops), league_x, 0.0, "Ortak rakip çifti yok"
    w_sim = 0.55 if mode == "v6" else 0.35
    raw_x = w_sim * (sum(sims) / pairs) + (1.0 - w_sim) * ((x_hits / pairs) * 100.0)
    conf = min(1.0, pairs / 8.0)
    val = round(conf * raw_x + (1.0 - conf) * league_x, 1)
    return len(ops), val, round(conf * 100.0, 0), f"Ortak: {len(ops)} • Çift: {pairs} • Güven: %{conf*100:.0f}"


def _run_v14(cfg: dict, q_a: str, q_b: str, cutoff: date, force_refresh: bool) -> str:
    BASE_URL = "https://api.football-data.org/v4"
    FALLBACK_CODES = ["BL1", "PL", "PD", "SA", "FL1", "DED", "ELC", "PPL", "BSA", "CL", "EC"]
    TEAM_ALIASES = {
        "bayern munih": "bayern munchen", "bayern munich": "bayern munchen", "bayern": "bayern munchen",
        "werder": "werder bremen", "bremen": "werder bremen", "unio berlin": "union berlin",
        "union": "union berlin", "augsburg": "fc augsburg", "paderborn": "sc paderborn",
        "hoffenheim": "tsg hoffenheim", "sittard": "fortuna sittard", "utrecht": "fc utrecht",
        "fenerbahce": "fenerbahce sk",
    }

    def norm_text(s: str) -> str:
        s = str(s or "").replace("İ", "i").replace("I", "i").lower()
        s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
        s = re.sub(r"\b(fc|cf|afc|sc|cd|ud|rc|sd|ac|as|ssc|rcd|athletic|club|sk|sv|vfl|vfb|tsg|rb|1)\b", " ", s)
        s = re.sub(r"[^a-z0-9]+", " ", s).strip()
        return TEAM_ALIASES.get(s, s)

    def api_get(path, params=None):
        key = (cfg["api_key"] or "").strip()
        if not key:
            raise ValueError("API_KEY boş bırakılamaz.")
        cache_key = ("v14", key[-6:], path, tuple(sorted((params or {}).items())))
        if not force_refresh and cache_key in SHARED_V14_CACHE:
            return SHARED_V14_CACHE[cache_key]
        headers = {"X-Auth-Token": key}
        for attempt in range(2):
            r = SHARED_SESSION.get(f"{BASE_URL}{path}", headers=headers, params=params, timeout=20)
            if r.status_code == 429:
                time.sleep(2.0 * (attempt + 1))
                continue
            r.raise_for_status()
            data = r.json()
            SHARED_V14_CACHE[cache_key] = data
            return data
        r.raise_for_status()

    def get_accessible_competitions():
        codes = []
        try:
            comps = api_get("/competitions").get("competitions", [])
            for c in comps:
                if c.get("code"):
                    codes.append(c["code"])
        except requests.HTTPError:
            pass
        for c in FALLBACK_CODES:
            if c not in codes:
                codes.append(c)
        return codes

    def score_team_match(query: str, candidate: str) -> float:
        q, c = norm_text(query), norm_text(candidate)
        if not q or not c:
            return 0.0
        if q == c:
            return 100.0
        q_toks, c_toks = set(q.split()), set(c.split())
        if q_toks and q_toks.issubset(c_toks):
            return 95.0
        if len(q) >= 4 and (q in c or c in q):
            return 85.0
        ratio = SequenceMatcher(None, q, c).ratio() * 100.0
        jacc = (len(q_toks & c_toks) / len(q_toks | c_toks) * 100.0) if (q_toks and c_toks) else 0.0
        return max(ratio, jacc)

    def match_team_id(name_query, teams_map):
        best_id, best_score, best_name = None, -1.0, ""
        for tid, names in teams_map.items():
            for n in names:
                sc = score_team_match(name_query, n)
                if sc > best_score:
                    best_score, best_id, best_name = sc, tid, n
        return (best_id, best_name, best_score) if best_score >= 72.0 else (None, best_name, best_score)

    req = (cfg["lig_kodu"] or "").strip().upper()
    strict_league = req not in ("", "AUTO", "ALL")
    codes = [req] if strict_league else get_accessible_competitions()
    candidates, diagnostics = [], []
    for code in codes:
        try:
            matches = api_get(f"/competitions/{code}/matches", params={"status": "FINISHED"}).get("matches", [])
            if not matches:
                continue
            teams_map = {}
            for m in matches:
                for side in ("homeTeam", "awayTeam"):
                    t = m[side]
                    teams_map.setdefault(t["id"], set()).update(filter(None, [t.get("name"), t.get("shortName"), t.get("tla")]))
            id_a, cand_a, sc_a = match_team_id(q_a, teams_map)
            id_b, cand_b, sc_b = match_team_id(q_b, teams_map)
            diagnostics.append(f"{code}: A={cand_a}({sc_a:.0f}), B={cand_b}({sc_b:.0f})")
            if id_a and id_b and id_a != id_b:
                candidates.append((sc_a + sc_b, code, matches, teams_map, id_a, id_b, cand_a, cand_b))
                if strict_league or (sc_a >= 95 and sc_b >= 95):
                    break
        except requests.HTTPError as e:
            diagnostics.append(f"{code}: HTTP {e.response.status_code if e.response else 'err'}")
            continue
    if not candidates:
        raise RuntimeError(f"Eşleşme bulunamadı ({req or 'AUTO'}). " + " | ".join(diagnostics[-6:]))
    candidates.sort(key=lambda x: x[0], reverse=True)
    _, code, matches, teams_map, id_a, id_b, cand_a, cand_b = candidates[0]
    standings = api_get(f"/competitions/{code}/standings")
    total = next((s["table"] for s in standings.get("standings", []) if s.get("type") == "TOTAL"), [])
    pos_map = {row["team"]["id"]: row["position"] for row in total}
    names_map = {tid: sorted(v, key=len, reverse=True)[0] for tid, v in teams_map.items()}
    cutoff_dt = datetime(cutoff.year, cutoff.month, cutoff.day, tzinfo=timezone.utc)

    def analyze_team(team_id, is_home_side):
        rows = []
        for m in sorted(matches, key=lambda x: x.get("utcDate", "")):
            utc_str = m.get("utcDate")
            if utc_str:
                dt = datetime.fromisoformat(utc_str.replace("Z", "+00:00"))
                if dt >= cutoff_dt:
                    continue
            if cfg["hafta"] > 0 and m.get("matchday") and m.get("matchday") >= cfg["hafta"]:
                continue
            h_id, a_id = m["homeTeam"]["id"], m["awayTeam"]["id"]
            if team_id not in (h_id, a_id):
                continue
            ft, ht = m["score"]["fullTime"], m["score"]["halfTime"]
            if ft["home"] is None or ft["away"] is None:
                continue
            is_home = (h_id == team_id)
            opp_id = a_id if is_home else h_id
            opp_pos = pos_map.get(opp_id, 12)
            opp_w = max(0.80, min(1.25, 1.25 - (opp_pos - 1) * 0.025))
            gf = ft["home"] if is_home else ft["away"]
            ga = ft["away"] if is_home else ft["home"]
            ht_gf = (ht["home"] if is_home else ht["away"]) or 0
            ht_ga = (ht["away"] if is_home else ht["home"]) or 0
            rows.append({
                "venue": "HOME" if is_home else "AWAY", "opp_pos": opp_pos, "opp_w": opp_w,
                "gf": gf, "ga": ga, "gd": gf - ga, "total": gf + ga,
                "btts": int(gf > 0 and ga > 0), "ht_gf": ht_gf, "ht_ga": ht_ga,
                "sh_gf": max(0, gf - ht_gf), "sh_ga": max(0, ga - ht_ga),
                "ht_scored": int(ht_gf > 0), "ht_conceded": int(ht_ga > 0),
            })
        df = pd.DataFrame(rows)
        if df.empty:
            raise ValueError("Seçilen tarih/hafta filtresine göre bitmiş maç bulunamadı.")
        recent = df.tail(cfg["son_n_mac"]) if cfg["son_n_mac"] > 0 else df
        n_rec = len(recent)
        weights = pd.Series([1.0 + (i / max(1, n_rec - 1)) * 0.45 * float(cfg["form_agirligi"]) for i in range(n_rec)], index=recent.index)
        w_sum = weights.sum()
        v_df = df[df["venue"] == ("HOME" if is_home_side else "AWAY")]
        if v_df.empty:
            v_df = df
        adj_gf = (v_df["gf"] * v_df["opp_w"]).sum() / v_df["opp_w"].sum()
        adj_ga = (v_df["ga"] * v_df["opp_w"]).sum() / v_df["opp_w"].sum()
        btts_rate = (recent["btts"].mean() * 0.55 + df["btts"].mean() * 0.45) * 100
        avg_tot, avg_gd = recent["total"].mean(), recent["gd"].mean()
        style = "Hücum / Yüksek Tempo" if (avg_tot >= 3.1 and avg_gd >= 0.3) else ("Kapalı / Düşük Skor" if (avg_tot <= 2.3 and avg_gd <= 0.2) else "Dengeli / Geçiş")
        top_df = df[df["opp_pos"] <= 6]
        sapma = (top_df["gd"].mean() if not top_df.empty else df["gd"].mean()) - df["gd"].mean()
        return {
            "mac_sayisi": len(df), "son_n_sayisi": n_rec,
            "venue_label": "İç Saha" if is_home_side else "Deplasman",
            "adj_gf": adj_gf, "adj_ga": adj_ga,
            "recent_gd": (recent["gd"] * weights).sum() / w_sum,
            "recent_gf": recent["gf"].mean(), "recent_ga": recent["ga"].mean(),
            "btts_rate": btts_rate,
            "ht_gf_avg": (recent["ht_gf"] * weights).sum() / w_sum,
            "ht_ga_avg": (recent["ht_ga"] * weights).sum() / w_sum,
            "sh_gf_avg": (recent["sh_gf"] * weights).sum() / w_sum,
            "sh_ga_avg": (recent["sh_ga"] * weights).sum() / w_sum,
            "iy_gol": recent["ht_scored"].mean() * 100,
            "iy_yeme": recent["ht_conceded"].mean() * 100,
            "style": style, "sapma": sapma,
            "uyari": "Yüksek Sapma" if sapma <= -0.8 else "Dengeli",
        }

    h2h = []
    for m in sorted(matches, key=lambda x: x.get("utcDate", "")):
        utc_str = m.get("utcDate")
        if utc_str:
            dt = datetime.fromisoformat(utc_str.replace("Z", "+00:00"))
            if dt >= cutoff_dt:
                continue
        if {m["homeTeam"]["id"], m["awayTeam"]["id"]} == {id_a, id_b}:
            ft = m["score"]["fullTime"]
            if ft["home"] is not None and ft["away"] is not None:
                h2h.append(f"{ft['home']}-{ft['away']}")
    prev_h2h = h2h[:-1] if len(h2h) > 1 else h2h
    h2h_text = "H2H: Kesim öncesi kayıt yok" if not prev_h2h else f"H2H (Son {min(5, len(prev_h2h))}): " + ", ".join(prev_h2h[-5:])

    a, b = analyze_team(id_a, True), analyze_team(id_b, False)
    ht_diff = (a["ht_gf_avg"] - b["ht_ga_avg"]) - (b["ht_gf_avg"] - a["ht_ga_avg"])
    ht_pick = "İY 1 (Ev)" if ht_diff >= 0.45 else ("İY 2 (Dep)" if ht_diff <= -0.45 else "İY X (Berabere)")
    ht_conf = min(78, max(48, int(52 + abs(ht_diff) * 32)))
    sh_diff = (a["sh_gf_avg"] - b["sh_ga_avg"]) - (b["sh_gf_avg"] - a["sh_ga_avg"])
    sh_pick = "2Y 1 (Ev)" if sh_diff >= 0.50 else ("2Y 2 (Dep)" if sh_diff <= -0.50 else "2Y X / Tempo")
    sh_conf = min(78, max(48, int(52 + abs(sh_diff) * 30)))
    exp_a_goal = 0.55 * a["adj_gf"] + 0.45 * b["adj_ga"]
    exp_b_goal = 0.55 * b["adj_gf"] + 0.45 * a["adj_ga"]
    btts_prob = min(82, max(28, int(round((a["btts_rate"] + b["btts_rate"]) / 2.0 + (5 if exp_a_goal >= 1.25 and exp_b_goal >= 1.15 else 0)))))
    btts_pick = "KG VAR" if btts_prob >= 60 else ("KG YOK" if btts_prob <= 42 else "SINIRDA / PAS")
    edge = 0.55 * (0.45 * ht_diff + 0.45 * sh_diff) + 0.45 * (0.55 * (a["recent_gd"] - b["recent_gd"]) + 0.25 * (exp_a_goal - exp_b_goal))
    if abs(edge) < 0.30:
        ms_pick, ms_conf = "MS X / PAS", max(45, min(60, int(52 - abs(edge) * 20)))
    elif edge >= 0.30:
        ms_pick, ms_conf = "MS 1 (Ev)", min(78, max(54, int(54 + edge * 22)))
    else:
        ms_pick, ms_conf = "MS 2 (Dep)", min(78, max(54, int(54 + abs(edge) * 22)))
    ht_side = 1 if "1" in ht_pick else (-1 if "2" in ht_pick else 0)
    sh_side = 1 if "1" in sh_pick else (-1 if "2" in sh_pick else 0)
    ms_side = 1 if "1" in ms_pick else (-1 if "2" in ms_pick else 0)
    conflict = (ht_side == 1 and sh_side == 1 and ms_side == -1) or (ht_side == -1 and sh_side == -1 and ms_side == 1)
    if conflict:
        ms_pick, ms_conf = "ÇELİŞKİ / PAS", min(ms_conf, 50)
    if conflict: alert_label, alert_bg, alert_fg = "SİNYAL ÇELİŞKİSİ (PAS)", "#7f1d1d", "#fecaca"
    elif (a["sapma"] <= -0.8 and (a["adj_gf"] >= 1.9 or a["recent_gd"] >= 0.6)) and (b["sapma"] <= -0.8 and (b["adj_gf"] >= 1.9 or b["recent_gd"] >= 0.6)):
        alert_label, alert_bg, alert_fg = "ÇİFT YÖNLÜ SÜRPRİZ İKAZI", "#1e3a5f", "#bae6fd"
    elif (b["sapma"] <= -0.8 and (b["adj_gf"] >= 1.9 or b["recent_gd"] >= 0.6)):
        alert_label, alert_bg, alert_fg = "DEPLASMAN SÜRPRİZ İKAZI", "#1e3a8a", "#bfdbfe"
    elif (a["sapma"] <= -0.8 and (a["adj_gf"] >= 1.9 or a["recent_gd"] >= 0.6)):
        alert_label, alert_bg, alert_fg = "EV SAHİBİ SÜRPRİZ İKAZI", "#065f46", "#a7f3d0"
    elif (a["style"] != b["style"]) and ((a["iy_gol"] + b["iy_gol"]) >= 100):
        alert_label, alert_bg, alert_fg = "TEMPO / GEÇİŞ UYARISI", "#78350f", "#fde68a"
    else:
        alert_label, alert_bg, alert_fg = "DENGELİ EŞLEŞME", "#1e293b", "#e2e8f0"
    return f"""
    <div class="card-box">
      <div class="row-between">
        <strong>{names_map[id_a]} vs {names_map[id_b]}</strong>
        <span class="pill">v14 • Lig: {code} • Kesim: {cfg['tarih'] or 'Tümü'}</span>
      </div>
      <div class="grid-2" style="margin-top:10px;">
        <div class="sub-box">
          <div style="color:#38bdf8;font-weight:700;">{names_map[id_a]} ({a['venue_label']} • {a['mac_sayisi']} maç)</div>
          <div>Stil: <b>{a['style']}</b></div>
          <div>Rakip Ağırlıklı Saha Gol: <b>{a['adj_gf']:.2f} / {a['adj_ga']:.2f}</b></div>
          <div>İY Gol / Yeme (Son {a['son_n_sayisi']}): <b>%{a['iy_gol']:.0f} / %{a['iy_yeme']:.0f}</b></div>
          <div style="color:#fbbf24;">Baskı Sapması: <b>{a['sapma']:+.2f}</b> ({a['uyari']})</div>
        </div>
        <div class="sub-box">
          <div style="color:#34d399;font-weight:700;">{names_map[id_b]} ({b['venue_label']} • {b['mac_sayisi']} maç)</div>
          <div>Stil: <b>{b['style']}</b></div>
          <div>Rakip Ağırlıklı Saha Gol: <b>{b['adj_gf']:.2f} / {b['adj_ga']:.2f}</b></div>
          <div>İY Gol / Yeme (Son {b['son_n_sayisi']}): <b>%{b['iy_gol']:.0f} / %{b['iy_yeme']:.0f}</b></div>
          <div style="color:#fbbf24;">Baskı Sapması: <b>{b['sapma']:+.2f}</b> ({b['uyari']})</div>
        </div>
      </div>
      <div class="sub-box" style="margin-top:10px;background:#172554;border-color:#3b82f655;">
        <div class="row-between" style="margin-bottom:8px;">
          <b>Piyasa Sinyalleri</b>
          <span class="badge" style="background:{alert_bg};color:{alert_fg};">⚡ {alert_label}</span>
        </div>
        <div class="grid-2">
          <div class="mini">İlk Yarı: <b>{ht_pick}</b> (%{ht_conf})</div>
          <div class="mini">İkinci Yarı: <b>{sh_pick}</b> (%{sh_conf})</div>
          <div class="mini">KG Var: <b>{btts_pick}</b> (%{btts_prob})</div>
          <div class="mini">Tahmini MS: <b>{ms_pick}</b> (%{ms_conf})</div>
        </div>
        <div class="muted" style="margin-top:8px;">
          {h2h_text} • <b>Form Averaj (Son {a['son_n_sayisi']}):</b> {names_map[id_a]} {a['recent_gd']:+.2f} ({a['recent_gf']:.2f}/{a['recent_ga']:.2f}) | {names_map[id_b]} {b['recent_gd']:+.2f} ({b['recent_gf']:.2f}/{b['recent_ga']:.2f})
        </div>
      </div>
    </div>
    """


def _run_v6(cfg: dict, raw: List[Match], filtered: List[Match], code: str, a: str, b: str, cutoff: date) -> str:
    tot_m = max(1, len(filtered))
    league_x = (sum(1 for m in filtered if m.ft_home == m.ft_away) / tot_m) * 100.0
    league_gf = sum(m.ft_home + m.ft_away for m in filtered) / (2.0 * tot_m)

    def dc_draw(lam_a, lam_b, rho=-0.08, max_g=6):
        probs, p_draw = {}, 0.0
        for i in range(max_g + 1):
            for j in range(max_g + 1):
                base = _pois_pmf(i, lam_a) * _pois_pmf(j, lam_b)
                tau = 1.0
                if i == 0 and j == 0: tau = max(0.2, 1.0 - lam_a * lam_b * rho)
                elif i == 0 and j == 1: tau = max(0.2, 1.0 + lam_a * rho)
                elif i == 1 and j == 0: tau = max(0.2, 1.0 + lam_b * rho)
                elif i == 1 and j == 1: tau = max(0.2, 1.0 - rho)
                p = base * tau
                if i == j:
                    p_draw += p
                    if i <= 3: probs[f"{i}-{j}"] = p
        return min(0.65, max(0.05, p_draw)) * 100.0, {k: (v / max(p_draw, 1e-9)) * 100.0 for k, v in probs.items()}

    def t_stats(team, is_home, ms_pool):
        ms = [m for m in ms_pool if team in (m.home, m.away)]
        vms = [m for m in ms if (m.home == team) == is_home] or ms
        nv, na = len(vms), len(ms)
        prior_v = 6.0
        gf_adj = (nv * (sum((m.ft_home if m.home == team else m.ft_away) for m in vms) / max(1, nv)) + prior_v * league_gf) / (nv + prior_v)
        ga_adj = (nv * (sum((m.ft_away if m.home == team else m.ft_home) for m in vms) / max(1, nv)) + prior_v * league_gf) / (nv + prior_v)
        recent = ms[-6:] if na >= 6 else ms
        ht_x = (sum(1 for m in recent if m.ht_home == m.ht_away) / max(1, len(recent))) * 100.0
        ft_draws = sum(1 for m in ms if m.ft_home == m.ft_away)
        ft_x_adj = (na * ((ft_draws / max(1, na)) * 100.0) + 10.0 * league_x) / (na + 10.0)
        return {"n": na, "gf_adj": gf_adj, "ga_adj": ga_adj, "ht_x": ht_x, "ft_x_adj": ft_x_adj}

    def chain_balance(ta, tb, ms_pool):
        c_set = _opponents_of(ms_pool, ta) & _opponents_of(ms_pool, tb)
        def cnt(mode):
            d_teams = {c for c in c_set if any((_outcome_for(m, c) == "G" if mode == "win" else _outcome_for(m, c) == "M") for target in (ta, tb) for m in ms_pool if {m.home, m.away} == {c, target})}
            if not d_teams: return 0
            e_set = set.intersection(*(_opponents_of(ms_pool, d) for d in d_teams))
            return sum(1 for e in e_set if any((_outcome_for(m, e) == "G" if mode == "win" else _outcome_for(m, e) == "M") for d in d_teams for m in ms_pool if {m.home, m.away} == {e, d}))
        w_cnt, l_cnt = cnt("win"), cnt("loss")
        tot = w_cnt + l_cnt
        return (round(100.0 - (abs(w_cnt - l_cnt) / tot) * 100.0, 1), tot) if tot else (50.0, 0)

    sa, sb = t_stats(a, True, filtered), t_stats(b, False, filtered)
    lam_a = max(0.35, min(3.2, (sa["gf_adj"] * sb["ga_adj"]) / max(0.5, league_gf)))
    lam_b = max(0.35, min(3.2, (sb["gf_adj"] * sa["ga_adj"]) / max(0.5, league_gf)))
    exp_total = lam_a + lam_b
    p_dc, band_probs = dc_draw(lam_a, lam_b, rho=-0.08)
    opp_n, opp_x_adj, opp_conf, opp_note = _common_opp_signal(filtered, a, b, league_x, "v6")
    chain_bal, chain_tot = chain_balance(a, b, filtered)
    ht_gap = abs(sa["ht_x"] - sb["ht_x"])
    chain_factor = chain_bal if chain_tot >= 2 else (0.5 * chain_bal + 0.5 * league_x)
    prob_x = 0.42 * p_dc + 0.22 * opp_x_adj + 0.18 * (0.5 * (sa["ft_x_adj"] + sb["ft_x_adj"])) + 0.10 * max(0.0, min(100.0, 100.0 - ht_gap * 1.1)) + 0.08 * chain_factor
    if exp_total > 3.25: prob_x *= max(0.75, 1.0 - (exp_total - 3.25) * 0.14)
    prob_x = round(min(72.0, max(10.0, prob_x)), 1)
    reasons = []
    if sa["n"] < 8 or sb["n"] < 8: reasons.append("Düşük maç örneklemi")
    if exp_total >= 3.35: reasons.append("Yüksek gol beklentisi")
    if opp_n >= 2 and opp_conf >= 50 and opp_x_adj < (league_x - 7.0): reasons.append("Ortak rakip sapması")
    if ht_gap >= 45.0: reasons.append("İY ritim kopukluğu")
    top_band = max(band_probs.items(), key=lambda kv: kv[1])[0] if band_probs else "1-1"
    band = f"{'0-0 / 1-1' if exp_total < 1.85 else ('1-1 / 2-2' if (sa['ga_adj'] + sb['ga_adj']) >= 2.55 else '1-1')} ({top_band})"
    strong_edge = (prob_x >= max(36.0, league_x + 7.5)) and (p_dc >= max(24.0, league_x - 1.0))
    if reasons: verdict, bg, fg = "PAS / FİLTRELENDİ", "#334155", "#e2e8f0"
    elif strong_edge: verdict, bg, fg = "YÜKSEK POZİTİF X", "#065f46", "#a7f3d0"
    elif prob_x >= max(31.0, league_x + 3.0): verdict, bg, fg = "TEMKİNLİ X", "#1e3a8a", "#bfdbfe"
    else: verdict, bg, fg = "DÜŞÜK X / PAS", "#334155", "#cbd5e1"

    ordered = sorted(raw, key=lambda m: m.match_date)
    bt_n = min(max(0, cfg["backtest_v6"]), max(0, len(ordered) - 60))
    bt_hits = bt_total = 0
    for i in range(len(ordered) - bt_n, len(ordered)):
        m = ordered[i]
        hist = ordered[:i]
        if len(hist) < 60: continue
        lx = (sum(1 for x in hist if x.ft_home == x.ft_away) / len(hist)) * 100.0
        lg = max(0.6, sum(x.ft_home + x.ft_away for x in hist) / (2.0 * len(hist)))
        pdc, _ = dc_draw(lg, lg, rho=-0.08)
        if pdc >= max(31.0, lx + 3.0):
            bt_total += 1
            if m.ft_home == m.ft_away: bt_hits += 1
    bt_txt = f"BT({bt_total}): {bt_hits}X (%{bt_hits/bt_total*100:.0f})" if bt_total else "BT: 0"
    return f"""
    <div class="card-box">
      <div class="row-between">
        <div class="muted">Beraberlik Radarı v6 • Lig: {code} (Taban X: %{league_x:.1f}) • &le; {cutoff.isoformat()}</div>
        <span class="badge" style="background:{bg};color:{fg};">X: %{prob_x} • {verdict}</span>
      </div>
      <div class="grid-3" style="margin-top:10px;">
        <div class="mini">Senaryo: <b>{band}</b></div>
        <div class="mini">Dixon-Coles X: <b>%{p_dc:.1f}</b></div>
        <div class="mini">Ortak X: <b>%{opp_x_adj:.1f}</b></div>
      </div>
      <div class="muted" style="margin-top:10px;">
        {opp_note} • Zincir: %{chain_bal:.0f} • İY Farkı: %{ht_gap:.0f} • Gol: {exp_total:.2f} • {bt_txt} • Filtre: {' • '.join(reasons) if reasons else 'Temiz'}
      </div>
    </div>
    """


def _run_v8(cfg: dict, filtered: List[Match], code: str, a: str, b: str, cutoff: date) -> str:
    tot_m = max(1, len(filtered))
    league_x = (sum(1 for m in filtered if m.ft_home == m.ft_away) / tot_m) * 100.0
    league_g = max(0.6, sum(m.ft_home + m.ft_away for m in filtered) / (2.0 * tot_m))

    def dc_probs(lam_a, lam_b, rho=-0.09, max_g=6):
        p_h = p_d = p_a = 0.0
        bands = {}
        for i in range(max_g + 1):
            for j in range(max_g + 1):
                base = _pois_pmf(i, lam_a) * _pois_pmf(j, lam_b)
                tau = 1.0
                if i == 0 and j == 0: tau = max(0.2, 1.0 - lam_a * lam_b * rho)
                elif i == 0 and j == 1: tau = max(0.2, 1.0 + lam_a * rho)
                elif i == 1 and j == 0: tau = max(0.2, 1.0 + lam_b * rho)
                elif i == 1 and j == 1: tau = max(0.2, 1.0 - rho)
                p = base * tau
                if i > j: p_h += p
                elif i == j:
                    p_d += p
                    if i <= 3: bands[f"{i}-{j}"] = p
                else: p_a += p
        tot = max(p_h + p_d + p_a, 1e-9)
        return (p_h / tot) * 100.0, (p_d / tot) * 100.0, (p_a / tot) * 100.0, max(bands.items(), key=lambda kv: kv[1])[0] if bands else "1-1"

    def venue_prof(ms_pool, team, is_home):
        ms = [m for m in ms_pool if team in (m.home, m.away)]
        vms = [m for m in ms if (m.home == team) == is_home] or ms
        nv, na = len(vms), len(ms)
        prior = 6.0
        gf_adj = (nv * (sum((m.ft_home if m.home == team else m.ft_away) for m in vms) / max(1, nv)) + prior * league_g) / (nv + prior)
        ga_adj = (nv * (sum((m.ft_away if m.home == team else m.ft_home) for m in vms) / max(1, nv)) + prior * league_g) / (nv + prior)
        recent = ms[-5:] if na >= 5 else ms
        rec_gd = sum(((m.ft_home - m.ft_away) if m.home == team else (m.ft_away - m.ft_home)) for m in recent) / max(1, len(recent))
        rec_pts = sum((3.0 if (m.ft_home > m.ft_away if m.home == team else m.ft_away > m.ft_home) else (1.0 if m.ft_home == m.ft_away else 0.0)) for m in recent) / max(1, len(recent))
        ht_x = (sum(1 for m in recent if m.ht_home == m.ht_away) / max(1, len(recent))) * 100.0
        ft_x_adj = (na * ((sum(1 for m in ms if m.ft_home == m.ft_away) / max(1, na)) * 100.0) + 12.0 * league_x) / (na + 12.0)
        return {"n": na, "gf_adj": gf_adj, "ga_adj": ga_adj, "rec_gd": rec_gd, "rec_pts": rec_pts, "ht_x": ht_x, "ft_x_adj": ft_x_adj}

    def eval_v8(ms_pool, ta, tb):
        sa, sb = venue_prof(ms_pool, ta, True), venue_prof(ms_pool, tb, False)
        lam_a = max(0.35, min(3.2, (sa["gf_adj"] * sb["ga_adj"]) / league_g))
        lam_b = max(0.35, min(3.2, (sb["gf_adj"] * sa["ga_adj"]) / league_g))
        exp_total = lam_a + lam_b
        rho = -0.10 if league_g < 1.35 else (-0.08 if league_g < 1.55 else -0.06)
        _, p_dc_x, _, top_band = dc_probs(lam_a, lam_b, rho=rho)
        opp_n, opp_x, opp_conf, _ = _common_opp_signal(ms_pool, ta, tb, league_x, "v8")
        ht_gap = abs(sa["ht_x"] - sb["ht_x"])
        dir_edge = (lam_b - lam_a) + 0.30 * (sb["rec_gd"] - sa["rec_gd"]) + 0.20 * (sb["rec_pts"] - sa["rec_pts"])
        dir_pick = "2 (Dep)" if dir_edge >= 0.35 else ("1 (İç)" if dir_edge <= -0.35 else "Dengeli")
        dir_conf = min(84.0, max(45.0, 50.0 + abs(dir_edge) * 19.0))
        prob_x = 0.52 * p_dc_x + 0.24 * opp_x + 0.16 * (0.5 * (sa["ft_x_adj"] + sb["ft_x_adj"])) + 0.08 * max(0.0, min(100.0, 100.0 - ht_gap * 1.1))
        if exp_total > 3.15: prob_x *= max(0.72, 1.0 - (exp_total - 3.15) * 0.16)
        if abs(dir_edge) >= 0.35: prob_x *= max(0.70, 1.0 - min(0.30, abs(dir_edge) * 0.22))
        prob_x = round(min(68.0, max(8.0, prob_x)), 1)
        market_note = "Piyasa girilmedi"
        market_ok = True
        ox = cfg["piyasa_x"]
        if ox and ox > 1.05:
            imp_x = (1.0 / ox) * 100.0
            gap_m = prob_x - imp_x
            market_note = f"Piyasa X: %{imp_x:.1f} ({gap_m:+.1f})"
            market_ok = gap_m >= -5.0
        blocks = []
        if sa["n"] < 8 or sb["n"] < 8: blocks.append("Düşük örneklem")
        if cfg["kritik_eksik"]: blocks.append("Kritik eksik")
        if exp_total >= 3.25: blocks.append("Yüksek gol beklentisi")
        if not market_ok: blocks.append("Piyasa uyuşmazlığı")
        strong_x = (not blocks) and (abs(dir_edge) < 0.35) and (p_dc_x >= league_x + 3.0) and (opp_x >= league_x) and (prob_x >= league_x + 4.5)
        if blocks: decision, bg, fg = "PAS / FİLTRELENDİ", "#334155", "#e2e8f0"
        elif strong_x: decision, bg, fg = "NET X ADAYI", "#065f46", "#a7f3d0"
        elif abs(dir_edge) >= 0.55 and dir_conf >= 60.0: decision, bg, fg = f"YÖNLÜ {dir_pick} (%{dir_conf:.0f})", "#1e3a8a", "#bfdbfe"
        else: decision, bg, fg = "PAS / AYRIM YOK", "#334155", "#cbd5e1"
        band = f"{'0-0 / 1-1' if exp_total < 1.85 else ('1-1 / 2-2' if exp_total >= 2.75 else '1-1')} ({top_band})"
        return {"prob_x": prob_x, "p_dc_x": p_dc_x, "opp_x": opp_x, "opp_n": opp_n, "opp_conf": opp_conf, "ht_gap": ht_gap, "exp_total": exp_total, "dir_edge": dir_edge, "market_note": market_note, "blocks": blocks, "decision": decision, "bg": bg, "fg": fg, "band": band}

    res = eval_v8(filtered, a, b)
    ordered = sorted(filtered, key=lambda m: m.match_date)
    pair_n = max(0, cfg["ayrim_test_cift"])
    if len(ordered) >= 120 and pair_n > 0:
        pool = ordered[-min(len(ordered) - 80, max(cfg["backtest_v8"], pair_n * 6)):]
        draws, non_draws = [], []
        for m in reversed(pool):
            idx = ordered.index(m)
            hist = ordered[:idx]
            if len(hist) < 80: continue
            sc = eval_v8(hist, m.home, m.away)["prob_x"]
            if m.ft_home == m.ft_away and len(draws) < pair_n: draws.append(sc)
            elif m.ft_home != m.ft_away and len(non_draws) < pair_n: non_draws.append(sc)
            if len(draws) >= pair_n and len(non_draws) >= pair_n: break
        if draws and non_draws:
            avg_d, avg_nd = sum(draws) / len(draws), sum(non_draws) / len(non_draws)
            wins = sum(1.0 if d > nd else (0.5 if d == nd else 0.0) for d in draws for nd in non_draws)
            audit_txt = f"Ayrım ({len(draws)}X/{len(non_draws)}G-M): Ort X %{avg_d:.1f} vs %{avg_nd:.1f} (Fark {avg_d-avg_nd:+.1f}) • Ayrım Gücü %{(wins/(len(draws)*len(non_draws)))*100:.0f}"
        else:
            audit_txt = "Ayrım Testi: Yeterli X/1-2 çifti yok"
    else:
        audit_txt = "Ayrım Testi: Yetersiz geçmiş"
    blk_txt = " • ".join(res["blocks"]) if res["blocks"] else "Engel yok"
    return f"""
    <div class="card-box">
      <div class="row-between">
        <div class="muted">Beraberlik Radarı v8 • Lig: {code} (Taban X: %{league_x:.1f}) • &le; {cutoff.isoformat()}</div>
        <span class="badge" style="background:{res['bg']};color:{res['fg']};">{res['decision']}</span>
      </div>
      <div class="grid-2" style="margin-top:10px;">
        <div class="mini">X Skoru: <b>%{res['prob_x']}</b></div>
        <div class="mini">Dixon-Coles X: <b>%{res['p_dc_x']:.1f}</b></div>
        <div class="mini">Ortak X: <b>%{res['opp_x']:.1f}</b></div>
        <div class="mini">Senaryo: <b>{res['band']}</b></div>
      </div>
      <div class="muted" style="margin-top:10px;">
        Ortak: {res['opp_n']} (Güven %{res['opp_conf']:.0f}) • Yön Farkı: {res['dir_edge']:+.2f} • İY Farkı: %{res['ht_gap']:.0f} • Gol Beklenti: {res['exp_total']:.2f} • {res['market_note']}<br>
        Filtre: {blk_txt} • {audit_txt}
      </div>
    </div>
    """


def _run_v94(cfg: dict, raw: List[Match], filtered: List[Match], code: str, a: str, b: str, cutoff: date) -> str:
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
                if i == 0 and j == 0: tau = max(0.05, 1.0 - lam_a * lam_b * rho)
                elif i == 0 and j == 1: tau = max(0.05, 1.0 + lam_a * rho)
                elif i == 1 and j == 0: tau = max(0.05, 1.0 + lam_b * rho)
                elif i == 1 and j == 1: tau = max(0.05, 1.0 - rho)
                p = base * tau
                cells.append((f"{i}-{j}", p))
                if i > j: p_h += p
                elif i == j: p_d += p
                else: p_a += p
                if i > 0 and j > 0: p_btts += p
                if (i + j) <= 2: p_u25 += p
                if (i == 1 and j == 1) or (i == 2 and j == 2): p_11_22 += p
                if (i == 0 and j == 0) or (i == 1 and j == 1) or (i == 2 and j == 2): p_00_11_22 += p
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

    def eval_v94(ms_pool, ta, tb, o1=0.0, ox=0.0, o2=0.0):
        sa, sb = strength_prof(ms_pool, ta, True), strength_prof(ms_pool, tb, False)
        gd_shift = max(-0.32, min(0.32, 0.07 * (sa["rec_gd"] - sb["rec_gd"])))
        lam_a = max(0.32, min(2.70, ((sa["gf_adj"] * sb["ga_adj"]) / league_away_g) * (1.0 + gd_shift)))
        lam_b = max(0.32, min(2.70, ((sb["gf_adj"] * sa["ga_adj"]) / league_home_g) * (1.0 - gd_shift)))
        exp_total = lam_a + lam_b
        rho = -0.12 if league_g < 1.35 else (-0.10 if league_g < 1.55 else -0.09)
        dc = dc_full(lam_a, lam_b, rho=rho)
        opp_n, opp_x, opp_conf, _ = _common_opp_signal(ms_pool, ta, tb, league_x, "v94")
        ht_gap = abs(sa["ht_x"] - sb["ht_x"])
        model_x = min(52.0, max(14.0, 0.78 * dc["px"] + 0.10 * opp_x + 0.08 * (0.5 * (sa["ft_x_adj"] + sb["ft_x_adj"])) + 0.04 * max(0.0, min(100.0, 100.0 - ht_gap * 1.1))))
        rem = max(0.0, 100.0 - model_x)
        non_x = max(1e-9, dc["p1"] + dc["p2"])
        p1, px, p2 = rem * (dc["p1"] / non_x), model_x, rem * (dc["p2"] / non_x)
        market_note = "Piyasa girilmedi"
        market_ok = True
        if o1 > 1.02 and ox > 1.02 and o2 > 1.02:
            inv = [1.0 / o1, 1.0 / ox, 1.0 / o2]
            s = sum(inv)
            m1, mx, m2 = inv[0] / s * 100.0, inv[1] / s * 100.0, inv[2] / s * 100.0
            market_note = f"Piyasa 1-X-2: %{m1:.0f}/%{mx:.0f}/%{m2:.0f} (X fark {px-mx:+.1f})"
            market_ok = (px - mx) >= -7.0
            p1, px, p2 = 0.58 * p1 + 0.42 * m1, 0.58 * px + 0.42 * mx, 0.58 * p2 + 0.42 * m2
        elif ox and ox > 1.05:
            imp_x = (1.0 / ox) * 100.0
            market_note = f"Piyasa X: %{imp_x:.1f} ({px-imp_x:+.1f})"
            market_ok = (px - imp_x) >= -7.0
        prob_1, prob_x, prob_2 = round(p1, 1), round(px, 1), round(p2, 1)
        fav_side = "2" if prob_2 > prob_1 else "1"
        fav_prob = max(prob_1, prob_2)
        lam_gap = abs(lam_a - lam_b)
        score = ind_sig = 0
        reasons = []
        if fav_prob >= 45.0: score += 12; reasons.append(f"Fav %{fav_prob:.0f}")
        if lam_gap <= 0.72: score += 18; ind_sig += 1; reasons.append(f"Dar xG ({lam_gap:.2f})")
        if dc["p_11_22"] >= 14.0: score += 18; ind_sig += 1; reasons.append(f"1-1/2-2 %{dc['p_11_22']:.0f}")
        if exp_total <= 2.55 and dc["p_00_11_22"] >= 23.0: score += 16; ind_sig += 1; reasons.append(f"Kilit 0-0/1-1 %{dc['p_00_11_22']:.0f}")
        if opp_x >= league_x + 1.0 or prob_x >= league_x: score += 14; ind_sig += 1; reasons.append(f"Ort/Mod X %{max(opp_x, prob_x):.1f}")
        if (0.5 * (sa["rec_draw_rate"] + sb["rec_draw_rate"])) >= league_x + 2.0 or (0.5 * (sa["ht_x"] + sb["ht_x"])) >= 50.0: score += 10; ind_sig += 1; reasons.append("Form/İY X")
        if ox and ox > 1.05 and (prob_x - (1.0 / ox) * 100.0) >= 1.0: score += 10; reasons.append("Değer X")
        score = min(100, score)
        trap_mode = "KİLİT X (0-0/1-1)" if (exp_total <= 2.55 and dc["p_00_11_22"] >= 23.0) else "TUZAK X (1-1/2-2)"
        is_alarm = (score >= cfg["tuzak_esigi"] and ind_sig >= 2 and fav_prob >= 45.0)
        trap_tag = f"{trap_mode} ALARM ({score}/100)" if is_alarm else (f"İNCE TUZAK ({score}/100)" if score >= max(44, cfg["tuzak_esigi"] - 8) else f"TUZAK DÜŞÜK ({score}/100)")
        blocks = []
        if sa["n"] < 8 or sb["n"] < 8: blocks.append("Düşük örneklem")
        if cfg["kritik_eksik"]: blocks.append("Kritik eksik")
        if not market_ok: blocks.append("Piyasa uyuşmazlığı")
        dc_line = "X2" if fav_side == "2" else "1X"
        if blocks: decision, bg, fg = "PAS / FİLTRELENDİ", "#334155", "#e2e8f0"
        elif is_alarm: decision, bg, fg = f"{trap_mode} ({dc_line} / X)", "#7c2d12", "#fed7aa"
        elif abs(prob_1 - prob_2) <= 8.5 and prob_x >= league_x + 2.0: decision, bg, fg = "NET X ADAYI", "#065f46", "#a7f3d0"
        elif fav_prob >= 46.0: decision, bg, fg = f"YÖNLÜ {'2 (Dep)' if fav_side == '2' else '1 (İç)'} (%{fav_prob:.0f})", "#1e3a8a", "#bfdbfe"
        else: decision, bg, fg = "DENGELİ / ÇİFTE ŞANS", "#334155", "#cbd5e1"
        return {"prob_1": prob_1, "prob_x": prob_x, "prob_2": prob_2, "p_00_11_22": dc["p_00_11_22"], "btts": dc["btts"], "cs_any": dc["cs_any"], "u25": dc["u25"], "cells": dc["cells"], "opp_x": opp_x, "opp_n": opp_n, "lam_a": lam_a, "lam_b": lam_b, "exp_total": exp_total, "dir_edge": round((prob_2 - prob_1) / 100.0, 2), "market_note": market_note, "blocks": blocks, "decision": decision, "bg": bg, "fg": fg, "score": score, "trap_tag": trap_tag, "trap_reason": " • ".join(reasons) if reasons else "Belirgin tuzak yok", "is_alarm": is_alarm, "fav_side": fav_side, "dc_line": dc_line}

    res = eval_v94(filtered, a, b, cfg["piyasa_1"], cfg["piyasa_x"], cfg["piyasa_2"])
    ordered = sorted(filtered, key=lambda m: m.match_date)
    bt_pool = ordered[-min(len(ordered) - 80, max(40, cfg["backtest_v94"])):] if len(ordered) >= 120 else []
    fav_matches = fav_draws = trap_hits = trap_total = 0
    for idx_rel, m in enumerate(bt_pool):
        hist = ordered[:len(ordered) - len(bt_pool) + idx_rel]
        if len(hist) < 80: continue
        sc = eval_v94(hist, m.home, m.away)
        if max(sc["prob_1"], sc["prob_2"]) >= 45.0:
            fav_matches += 1
            if m.ft_home == m.ft_away: fav_draws += 1
            if sc["is_alarm"]:
                trap_total += 1
                if m.ft_home == m.ft_away: trap_hits += 1
    trap_bt_txt = f"Fav≥%45 X: {fav_draws}/{fav_matches} (%{fav_draws/fav_matches*100:.0f}) • Alarm ({cfg['tuzak_esigi']}+): {trap_hits}/{trap_total}" if fav_matches else "Fav-Altı X: Örnek yok"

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
    for line in re.split(r"[\r\n]+", _strip_diacritics(cfg["eksik_notu"] or "").lower()):
        if not line.strip(): continue
        for ch in re.split(r"(?=\b[a-z]{3,}(?:\s+[a-z]{3,})?\s*:)", line.strip()):
            ch = ch.strip()
            if not ch: continue
            hdr = ch.split(":", 1)[0]
            ha, hb = any(re.search(rf"\b{re.escape(t)}\b", hdr) for t in tok_a), any(re.search(rf"\b{re.escape(t)}\b", hdr) for t in tok_b)
            if ha and not hb: active_team = "A"; seen_teams.add("A"); ch = ch.split(":", 1)[1].strip() if ":" in ch else ch
            elif hb and not ha: active_team = "B"; seen_teams.add("B"); ch = ch.split(":", 1)[1].strip() if ":" in ch else ch
            for s in re.split(r"[.;]+", ch):
                s = s.strip()
                if not s: continue
                side = active_team
                if re.search(r"\b(ceza|cezali|kirmizi kart|sari kart cezalisi|kadro disi|sakat|sakatligi|ameliyat|yirtik|problemi|yok|supheli|belirsiz|takibi|yetisebilir|hastalik)\b", s) and side:
                    mult = 0.45 if re.search(r"\b(supheli|belirsiz|takibi|yetisebilir|hastalik)\b", s) else 1.0
                    is_ban = bool(re.search(r"\b(ceza|cezali|kirmizi kart|sari kart cezalisi|kadro disi)\b", s))
                    bucket = "DEF" if re.search(r"\b(kaleci|gk|stoper|cb|bek|defans|savunma)\b", s) else "ATK"
                    rw = 1.30 if re.search(r"\b(kaleci|gk)\b", s) else (1.22 if re.search(r"\b(stoper|cb)\b", s) else (1.35 if bucket == "ATK" else 0.95))
                    days_m = re.search(r"\b(\d+)\s*(?:hafta|hf)\b", s)
                    days = int(days_m.group(1)) * 7 if days_m else (30 if re.search(r"\b(sezonu kapatti|kronik|uzun sureli)\b", s) else None)
                    factor = 0.30 if (cfg["son_7_gun"] and not is_ban and days and days > 7 and bucket == "DEF") else (0.15 if (cfg["son_7_gun"] and not is_ban and days and days > 7) else 1.0)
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
    karar = f"TUZAK X DENEMESİ (Ana: {res['dc_line']} • Skor: {skor})" if res["is_alarm"] else (f"{res['dc_line']} Korumalı • İnce Tuzak" if res["score"] >= max(44, cfg["tuzak_esigi"] - 8) else f"{res['fav_side']} ({sb_s if res['fav_side']=='2' else sa_s}) • Korumalı: {res['dc_line']}")
    gol_txt = f"2.5 Üst / KG Var (%{dc_adj['btts']:.0f})" if (dc_adj["btts"] >= 60.0 and (adj_a + adj_b) >= 2.75) else (f"KG Yok / Tek Taraflı (%{dc_adj['cs_any']:.0f})" if dc_adj["cs_any"] >= 55.0 else f"Dengeli Gol (Alt %{dc_adj['u25']:.0f} • KG Var %{dc_adj['btts']:.0f})")
    note_st = "NOT YOK" if not seen_teams else f"H-{atk_a:.1f}/D-{def_a:.1f} vs H-{atk_b:.1f}/D-{def_b:.1f}"
    blk_txt = " • ".join(res["blocks"]) if res["blocks"] else "Engel yok"
    return f"""
    <div class="card-box">
      <div class="row-between">
        <div class="muted">Beraberlik Radarı v9.4 • Lig: {code} (Taban X: %{league_x:.1f}) • &le; {cutoff.isoformat()}</div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;">
          <span class="badge" style="background:{cal_bg};color:#fff7ed;">{cal_txt}</span>
          <span class="badge" style="background:{res['bg']};color:{res['fg']};">{res['decision']}</span>
        </div>
      </div>
      <div class="grid-2" style="margin-top:10px;">
        <div class="mini">1-X-2: <b>%{res['prob_1']} / %{res['prob_x']} / %{res['prob_2']}</b></div>
        <div class="mini">Tuzak X: <b>{res['score']}/100</b></div>
        <div class="mini">0-0/1-1/2-2: <b>%{res['p_00_11_22']:.1f}</b></div>
        <div class="mini">Top Skor: <b>{cells[0][0]} / {cells[1][0]}</b></div>
      </div>
      <div class="muted" style="margin-top:10px;">
        Ortak X: %{res['opp_x']:.1f} ({res['opp_n']} ortak) • Net Yön (2-1): {res['dir_edge']:+.2f} • xG: {res['exp_total']:.2f} ({res['lam_a']:.2f}-{res['lam_b']:.2f}) • {res['market_note']}<br>
        Filtre: {blk_txt} • {trap_bt_txt}
      </div>
      <div class="sub-box" style="margin-top:10px;border-color:#3b4f78;">
        <div class="row-between" style="margin-bottom:6px;">
          <b>{sa_s} – {sb_s}</b>
          <span class="pill" style="color:#fdba74;">{res['trap_tag']}</span>
        </div>
        <div>• <b>Karar:</b> {karar}</div>
        <div>• <b>Gol:</b> {gol_txt} ({adj_a + adj_b:.2f} xG: {sa_s} {adj_a:.2f} – {sb_s} {adj_b:.2f})</div>
        <div>• <b>Skor:</b> {skor}</div>
        <div class="muted" style="margin-top:5px;">{note_st} • {res['trap_reason']} • 7g:{'AÇIK' if cfg['son_7_gun'] else 'KAPALI'} ({sum(1 for p in players if p['kismi'])} kısmi) • Top3: {top3_txt}</div>
      </div>
    </div>
    """


TEMPLATE = """<!doctype html>
<html lang="tr">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>Birleşik Maç Analiz Merkezi (app_4)</title>
  <style>
    * { box-sizing: border-box; }
    body { margin:0; padding:14px; background:#070d19; color:#eef3ff; font-family:system-ui,-apple-system,Arial,sans-serif; }
    .wrap { max-width:860px; margin:0 auto; }
    .panel { background:#0f172a; border:1px solid #233352; border-radius:14px; padding:14px; }
    .grid-form { display:grid; grid-template-columns:repeat(auto-fit,minmax(170px,1fr)); gap:10px; }
    label { display:block; font-size:12px; color:#93a4c3; margin-bottom:4px; }
    input, textarea, select { width:100%; background:#0b1324; color:#f8fafc; border:1px solid #334155; border-radius:8px; padding:8px 10px; font-size:13px; }
    textarea { min-height:76px; resize:vertical; }
    .checks { display:flex; flex-wrap:wrap; gap:14px; margin-top:10px; font-size:13px; }
    .checks label { display:flex; align-items:center; gap:6px; margin:0; color:#e2e8f0; }
    .checks input { width:auto; }
    .btn { margin-top:12px; background:#2563eb; color:#fff; border:0; border-radius:10px; padding:10px 16px; font-weight:700; cursor:pointer; }
    .tabs { display:flex; gap:8px; flex-wrap:wrap; margin-top:14px; }
    .tab-btn { background:#111b2e; color:#cbd5e1; border:1px solid #233352; border-radius:999px; padding:8px 13px; font-size:12.5px; font-weight:700; cursor:pointer; }
    .tab-btn.active { background:#1d4ed8; color:#fff; border-color:#60a5fa; }
    .pane { display:none; margin-top:12px; }
    .pane.active { display:block; }
    .card-box { background:#0b1324; border:1px solid #233352; border-radius:14px; padding:12px; overflow-wrap:anywhere; }
    .sub-box { background:#111b2e; border:1px solid #233352; border-radius:10px; padding:10px; }
    .mini { background:#111b2e; border:1px solid #233352; border-radius:10px; padding:9px; font-size:12.5px; }
    .grid-2 { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px; }
    .grid-3 { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:8px; }
    .row-between { display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap; }
    .pill { background:#1e3a5f; color:#93c5fd; padding:4px 10px; border-radius:999px; font-size:12px; font-weight:700; }
    .badge { padding:5px 11px; border-radius:999px; font-size:12px; font-weight:800; }
    .muted { font-size:12px; color:#93a4c3; line-height:1.5; }
    .err { background:#450a0a; border:1px solid #ef4444; color:#fecaca; padding:10px 12px; border-radius:10px; margin-top:12px; font-size:13px; }
    @media (max-width:600px) { .grid-2, .grid-3 { grid-template-columns:1fr; } }
  </style>
</head>
<body>
  <div class="wrap">
    <form method="post" class="panel">
      <div class="row-between" style="margin-bottom:10px;">
        <strong style="font-size:16px;">Birleşik Maç Analiz Merkezi (v14 + v6 + v8 + v9.4)</strong>
        <span class="pill">app_4.py</span>
      </div>
      <div class="grid-form">
        <div><label>Takım İkilisi</label><input name="takim_ikilisi" value="{{ cfg.takim_ikilisi }}"></div>
        <div><label>Lig Kodu</label><input name="lig_kodu" value="{{ cfg.lig_kodu }}"></div>
        <div><label>Tarih (GG.AA.YYYY)</label><input name="tarih" value="{{ cfg.tarih }}"></div>
        <div><label>API Key</label><input name="api_key" value="{{ cfg.api_key }}"></div>
        <div><label>Hafta</label><input type="number" name="hafta" value="{{ cfg.hafta }}"></div>
        <div><label>Son N Maç</label><input type="number" name="son_n_mac" value="{{ cfg.son_n_mac }}"></div>
        <div><label>Form Ağırlığı</label><input type="number" step="0.1" name="form_agirligi" value="{{ cfg.form_agirligi }}"></div>
        <div><label>Piyasa 1 / X / 2</label>
          <div style="display:flex;gap:4px;">
            <input type="number" step="0.01" name="piyasa_1" value="{{ cfg.piyasa_1 }}">
            <input type="number" step="0.01" name="piyasa_x" value="{{ cfg.piyasa_x }}">
            <input type="number" step="0.01" name="piyasa_2" value="{{ cfg.piyasa_2 }}">
          </div>
        </div>
        <div><label>Tuzak Eşiği</label><input type="number" name="tuzak_esigi" value="{{ cfg.tuzak_esigi }}"></div>
        <div><label>Ayrım Test Çift</label><input type="number" name="ayrim_test_cift" value="{{ cfg.ayrim_test_cift }}"></div>
        <div><label>BT v6 / v8 / v94</label>
          <div style="display:flex;gap:4px;">
            <input type="number" name="backtest_v6" value="{{ cfg.backtest_v6 }}">
            <input type="number" name="backtest_v8" value="{{ cfg.backtest_v8 }}">
            <input type="number" name="backtest_v94" value="{{ cfg.backtest_v94 }}">
          </div>
        </div>
      </div>
      <div style="margin-top:10px;">
        <label>Eksik Notu</label>
        <textarea name="eksik_notu">{{ cfg.eksik_notu }}</textarea>
      </div>
      <div class="checks">
        <label><input type="checkbox" name="kritik_eksik" {% if cfg.kritik_eksik %}checked{% endif %}> Kritik Eksik</label>
        <label><input type="checkbox" name="son_7_gun" {% if cfg.son_7_gun %}checked{% endif %}> Son 7 Gün Kuralı</label>
        <label><input type="checkbox" name="zorla_yenile" {% if cfg.zorla_yenile %}checked{% endif %}> Zorla Yenile</label>
      </div>
      <button class="btn" type="submit">Analizi Çalıştır</button>
    </form>

    {% if error %}<div class="err">{{ error }}</div>{% endif %}

    <div class="tabs">
      <button class="tab-btn active" type="button" onclick="openTab(0,this)">v14 (İY/2Y/KG/MS)</button>
      <button class="tab-btn" type="button" onclick="openTab(1,this)">Radar v6</button>
      <button class="tab-btn" type="button" onclick="openTab(2,this)">Radar v8</button>
      <button class="tab-btn" type="button" onclick="openTab(3,this)">Radar v9.4 (Tuzak X)</button>
    </div>

    {% for html in panes %}
      <div class="pane {% if loop.index0 == 0 %}active{% endif %}" id="pane-{{ loop.index0 }}">{{ html | safe }}</div>
    {% endfor %}
  </div>
  <script>
    function openTab(i, btn) {
      document.querySelectorAll('.pane').forEach((p, idx) => p.classList.toggle('active', idx === i));
      document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
      if (btn) btn.classList.add('active');
    }
  </script>
</body>
</html>
"""


def _cfg_from_request() -> dict:
    src = request.form if request.method == "POST" else request.args
    def f_int(k, d):
        try: return int(src.get(k, d))
        except Exception: return d
    def f_float(k, d):
        try: return float(src.get(k, d))
        except Exception: return d
    return {
        "api_key": (src.get("api_key") or os.environ.get("FD_API_KEY") or DEFAULT_API_KEY).strip(),
        "takim_ikilisi": (src.get("takim_ikilisi") or DEFAULT_PAIR).strip(),
        "lig_kodu": (src.get("lig_kodu") or DEFAULT_LEAGUE).strip(),
        "tarih": (src.get("tarih") or DEFAULT_DATE).strip(),
        "hafta": f_int("hafta", 0),
        "son_n_mac": f_int("son_n_mac", 5),
        "form_agirligi": f_float("form_agirligi", 1.0),
        "piyasa_1": f_float("piyasa_1", 0.0),
        "piyasa_x": f_float("piyasa_x", 0.0),
        "piyasa_2": f_float("piyasa_2", 0.0),
        "kritik_eksik": bool(src.get("kritik_eksik")),
        "eksik_notu": src.get("eksik_notu", DEFAULT_EKSIK),
        "son_7_gun": bool(src.get("son_7_gun", "1" if request.method == "GET" else "")),
        "tuzak_esigi": f_int("tuzak_esigi", 52),
        "ayrim_test_cift": f_int("ayrim_test_cift", 6),
        "backtest_v6": f_int("backtest_v6", 25),
        "backtest_v8": f_int("backtest_v8", 80),
        "backtest_v94": f_int("backtest_v94", 220),
        "zorla_yenile": bool(src.get("zorla_yenile")),
    }


@app.route("/", methods=["GET", "POST"])
def index():
    cfg = _cfg_from_request()
    error = None
    panes = ["", "", "", ""]
    try:
        q_a, q_b = _parse_pair(cfg["takim_ikilisi"])
        cutoff = _parse_date(cfg["tarih"])
        shared_err = None
        try:
            raw_ms, league_code, team_a, team_b, _ = _fetch_shared_league(
                cfg["api_key"], cfg["lig_kodu"], cutoff, q_a, q_b, cfg["zorla_yenile"],
                ["SA", "FL1", "PL", "PD", "BL1", "DED", "PPL", "ELC", "CL"]
            )
            filtered_ms = [m for m in raw_ms if m.match_date <= cutoff]
        except Exception as exc:
            shared_err = str(exc)
            raw_ms, league_code, team_a, team_b, filtered_ms = [], "", q_a, q_b, []

        try:
            panes[0] = _run_v14(cfg, q_a, q_b, cutoff, cfg["zorla_yenile"])
        except Exception as exc:
            panes[0] = f'<div class="err">[v14] Hata: {exc}</div>'

        for idx, (title, fn) in enumerate([
            ("Radar v6", lambda: _run_v6(cfg, raw_ms, filtered_ms, league_code, team_a, team_b, cutoff)),
            ("Radar v8", lambda: _run_v8(cfg, filtered_ms, league_code, team_a, team_b, cutoff)),
            ("Radar v9.4", lambda: _run_v94(cfg, raw_ms, filtered_ms, league_code, team_a, team_b, cutoff)),
        ], start=1):
            if shared_err:
                panes[idx] = f'<div class="err">[{title}] Hata: {shared_err}</div>'
            else:
                try:
                    panes[idx] = fn()
                except Exception as exc:
                    panes[idx] = f'<div class="err">[{title}] Hata: {exc}</div>'
    except Exception as exc:
        error = str(exc)

    return render_template_string(TEMPLATE, cfg=cfg, panes=panes, error=error)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
