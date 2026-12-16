import os
import time
import math
import re
import unicodedata
from datetime import datetime
import requests
from flask import Flask, request, render_template_string

app = Flask(__name__)

API_BASE = "https://api.football-data.org/v4"
API_KEY = os.environ.get("FOOTBALL_DATA_API_KEY", "").strip()

AUTO_LEAGUES = [
    "PL",   # Premier League
    "PD",   # La Liga
    "BL1",  # Bundesliga
    "SA",   # Serie A
    "FL1",  # Ligue 1
    "DED",  # Eredivisie
    "PPL",  # Primeira Liga
    "ELC",  # Championship
    "BSA",  # Brasileirão
    "CL",   # Champions League
]

CACHE_TTL_SECONDS = 300
REQUEST_DELAY_SECONDS = 6.5
_CACHE = {}

HTML_PAGE = """<!DOCTYPE html>
<html lang="tr">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Maç Analiz & Karar Panosu</title>
  <style>
    * { box-sizing: border-box; }
    body {
      margin: 0;
      padding: 16px;
      font-family: Arial, sans-serif;
      background: #0d1321;
      color: #f1f5f9;
    }
    .container {
      max-width: 720px;
      margin: 0 auto;
    }
    .card {
      background: #162033;
      border: 1px solid #263552;
      border-radius: 12px;
      padding: 16px;
      margin-bottom: 16px;
    }
    h1 {
      margin: 0 0 14px 0;
      font-size: 20px;
    }
    h2 {
      margin: 0 0 8px 0;
      font-size: 18px;
    }
    h3 {
      margin: 14px 0 8px 0;
      font-size: 14px;
      color: #93c5fd;
      text-transform: uppercase;
      letter-spacing: 0.4px;
    }
    label {
      display: block;
      font-size: 12px;
      color: #94a3b8;
      margin-bottom: 6px;
      text-transform: uppercase;
    }
    input {
      width: 100%;
      padding: 11px 12px;
      border-radius: 8px;
      border: 1px solid #334155;
      background: #0f172a;
      color: #f8fafc;
      font-size: 15px;
      margin-bottom: 12px;
    }
    .row {
      display: flex;
      gap: 10px;
    }
    .col {
      flex: 1;
    }
    button {
      width: 100%;
      padding: 13px;
      border: none;
      border-radius: 8px;
      background: #16a34a;
      color: #ffffff;
      font-size: 16px;
      font-weight: bold;
      cursor: pointer;
    }
    button:hover {
      background: #15803d;
    }
    .error-box {
      background: #450a0a;
      border: 1px solid #dc2626;
      color: #fecaca;
      padding: 12px 14px;
      border-radius: 10px;
      margin-bottom: 16px;
      font-size: 14px;
      word-break: break-word;
    }
    .meta {
      color: #cbd5e1;
      font-size: 13px;
      margin-bottom: 12px;
    }
    .stat {
      background: #0f172a;
      border-left: 4px solid #3b82f6;
      padding: 12px;
      border-radius: 8px;
      margin-bottom: 10px;
    }
    .stat-title {
      font-size: 11px;
      color: #94a3b8;
      text-transform: uppercase;
    }
    .stat-val {
      font-size: 18px;
      font-weight: bold;
      margin-top: 4px;
    }
    .badge {
      display: inline-block;
      background: #14532d;
      color: #86efac;
      padding: 5px 10px;
      border-radius: 6px;
      font-weight: bold;
      font-size: 13px;
      margin-top: 8px;
    }
    .small {
      font-size: 13px;
      color: #cbd5e1;
      line-height: 1.5;
    }
    table {
      width: 100%;
      border-collapse: collapse;
      margin-top: 6px;
      font-size: 12.5px;
    }
    th, td {
      padding: 8px 6px;
      border-bottom: 1px solid #24334d;
      text-align: left;
      vertical-align: top;
    }
    th {
      color: #94a3b8;
      font-size: 11px;
      text-transform: uppercase;
    }
    .tag-a { color: #60a5fa; font-weight: bold; }
    .tag-b { color: #4ade80; font-weight: bold; }
    .tag-eq { color: #facc15; font-weight: bold; }
    @media (max-width: 520px) {
      .row { flex-direction: column; gap: 0; }
      table { font-size: 11.5px; }
    }
  </style>
</head>
<body>
  <div class="container">
    <div class="card">
      <h1>Maç Analiz & Karar Panosu</h1>
      <form method="POST">
        <label for="takim_ikilisi">TAKIM_IKILISI (/ veya - ile)</label>
        <input id="takim_ikilisi" name="takim_ikilisi" type="text"
               value="{{ takim_ikilisi }}" placeholder="Osasuna - malaga" required />

        <div class="row">
          <div class="col">
            <label for="lig_kodu">LIG_KODU (AUTO veya kod)</label>
            <input id="lig_kodu" name="lig_kodu" type="text"
                   value="{{ lig_kodu }}" placeholder="AUTO" />
          </div>
          <div class="col">
            <label for="tarih">TARIH (GG.AA.YYYY veya YYYY-AA-GG)</label>
            <input id="tarih" name="tarih" type="text"
                   value="{{ tarih }}" placeholder="22.11.2026" />
          </div>
        </div>

        <button type="submit">Analiz Et</button>
      </form>
    </div>

    {% if error %}
      <div class="error-box"><strong>Hata:</strong> {{ error }}</div>
    {% endif %}

    {% if result %}
      <div class="card">
        <h2>
          A: {{ result.home_team }} <span style="color:#94a3b8; font-size:14px;">vs</span> B: {{ result.away_team }}
        </h2>
        <div class="meta">
          Lig: {{ result.league }} | Hafta: {{ result.matchday }} | Tarih: {{ result.date }} | Durum: {{ result.status }}
        </div>

        <div class="stat">
          <div class="stat-title">EV SAHİBİ PUAN (A)</div>
          <div class="stat-val" style="color:#60a5fa;">{{ result.home_score }}</div>
        </div>

        <div class="stat" style="border-left-color:#eab308;">
          <div class="stat-title">BERABERLİK BAZ</div>
          <div class="stat-val">100.0</div>
        </div>

        <div class="stat" style="border-left-color:#22c55e;">
          <div class="stat-title">DEPLASMAN PUAN (B)</div>
          <div class="stat-val" style="color:#4ade80;">{{ result.away_score }}</div>
        </div>

        <div class="stat" style="border-left-color:#a855f7;">
          <div class="stat-title">İY / 2Y TAHMİNİ</div>
          <div class="small"><strong>İlk Yarı:</strong> {{ result.ht_pick }}</div>
          <div class="small"><strong>İkinci Yarı / MS:</strong> {{ result.ft_pick }}</div>
        </div>

        <div class="stat" style="border-left-color:#10b981;">
          <div class="stat-title">MAÇ SONU & KARAR ÖNERİSİ</div>
          <div class="small">{{ result.pick_text }}</div>
          <div class="badge">SİNYAL: {{ result.signal }}</div>
        </div>

        <div class="small" style="margin-top:10px;">
          <strong>Olasılık (Poisson):</strong>
          A ({{ result.home_team }}) %{{ result.p_home }} |
          Beraberlik %{{ result.p_draw }} |
          B ({{ result.away_team }}) %{{ result.p_away }}<br />
          <strong>Beklenen Gol (xG):</strong> {{ result.xg_home }} - {{ result.xg_away }} |
          <strong>KG Var Tahmini:</strong> %{{ result.btts_pct }} |
          <strong>2.5 Üst Tahmini:</strong> %{{ result.over25_pct }}
        </div>

        <h3>M1–M9 Kriter Analizi</h3>
        <table>
          <thead>
            <tr>
              <th>Kod</th>
              <th>Kriter</th>
              <th>A / B Değer</th>
              <th>Üstün</th>
            </tr>
          </thead>
          <tbody>
            {% for row in result.criteria %}
              <tr>
                <td><strong>{{ row.code }}</strong></td>
                <td>{{ row.title }}</td>
                <td>{{ row.detail }}</td>
                <td class="{{ row.css_class }}">{{ row.winner }}</td>
              </tr>
            {% endfor %}
          </tbody>
        </table>
      </div>
    {% endif %}
  </div>
</body>
</html>
"""


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower()
    text = re.sub(r"\b(fc|cf|sc|ac|as|cd|ud|rc|sl|ss|fk|sk|bk|afc|cfc|real|atletico|ca|club)\b", " ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def parse_date_input(raw_date: str) -> str:
    raw = (raw_date or "").strip()
    if not raw:
        return ""
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(raw, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return raw


def split_teams(raw_pair: str):
    parts = re.split(r"\s*(?:/|-|vs\.?)\s*", (raw_pair or "").strip(), maxsplit=1)
    if len(parts) < 2 or not parts[0].strip() or not parts[1].strip():
        raise ValueError("Takım ikilisini 'Takım A - Takım B' veya 'Takım A / Takım B' şeklinde gir.")
    return parts[0].strip(), parts[1].strip()


def team_matches(candidate_name: str, query_name: str) -> bool:
    c_norm = normalize_text(candidate_name)
    q_norm = normalize_text(query_name)
    if not c_norm or not q_norm:
        return False
    if c_norm == q_norm or q_norm in c_norm or c_norm in q_norm:
        return True
    q_tokens = [t for t in q_norm.split() if len(t) >= 3]
    c_tokens = set(c_norm.split())
    return bool(q_tokens) and all(t in c_tokens for t in q_tokens)


def api_get(path: str, params: dict = None):
    if not API_KEY:
        raise RuntimeError("FOOTBALL_DATA_API_KEY tanımlı değil.")

    params = params or {}
    cache_key = (path, tuple(sorted(params.items())))
    now = time.time()

    cached = _CACHE.get(cache_key)
    if cached and (now - cached["ts"]) < CACHE_TTL_SECONDS:
        return cached["data"]

    headers = {"X-Auth-Token": API_KEY}
    url = f"{API_BASE}{path}"

    for attempt in range(2):
        time.sleep(REQUEST_DELAY_SECONDS)
        resp = requests.get(url, headers=headers, params=params, timeout=20)
        if resp.status_code == 429:
            if attempt == 0:
                time.sleep(8)
                continue
            raise RuntimeError(f"API HTTP 429 ({path}): Too Many Requests")
        if resp.status_code >= 400:
            raise RuntimeError(f"API HTTP {resp.status_code} ({path}): {resp.text[:200]}")

        data = resp.json()
        _CACHE[cache_key] = {"ts": time.time(), "data": data}
        return data

    raise RuntimeError(f"API isteği tamamlanamadı ({path})")


def extract_standings_map(standings_data: dict) -> dict:
    stats_by_team = {}
    for block in standings_data.get("standings", []):
        if block.get("type") == "TOTAL":
            for row in block.get("table", []):
                team = row.get("team", {})
                name = team.get("name", "")
                played = max(1, int(row.get("playedGames", 1) or 1))
                won = int(row.get("won", 0) or 0)
                draw = int(row.get("draw", 0) or 0)
                lost = int(row.get("lost", 0) or 0)
                gf = int(row.get("goalsFor", 0) or 0)
                ga = int(row.get("goalsAgainst", 0) or 0)
                gd = int(row.get("goalDifference", gf - ga) or 0)
                pts = int(row.get("points", 0) or 0)
                pos = int(row.get("position", 12) or 12)
                form_raw = (row.get("form") or "").replace(",", "").strip()
                stats_by_team[normalize_text(name)] = {
                    "name": name,
                    "played": played,
                    "won": won,
                    "draw": draw,
                    "lost": lost,
                    "gf": gf,
                    "ga": ga,
                    "gd": gd,
                    "pts": pts,
                    "gf_pg": gf / played,
                    "ga_pg": ga / played,
                    "ppg": pts / played,
                    "pos": pos,
                    "form": form_raw,
                }
    return stats_by_team


def find_team_stats(stats_map: dict, team_name: str) -> dict:
    q_norm = normalize_text(team_name)
    for k, v in stats_map.items():
        if k == q_norm or q_norm in k or k in q_norm:
            return v
    for k, v in stats_map.items():
        if team_matches(v.get("name", ""), team_name):
            return v
    return {
        "name": team_name,
        "played": 1,
        "won": 0,
        "draw": 0,
        "lost": 0,
        "gf": 1,
        "ga": 1,
        "gd": 0,
        "pts": 1,
        "gf_pg": 1.2,
        "ga_pg": 1.2,
        "ppg": 1.2,
        "pos": 12,
        "form": "",
    }


def recent_form_points(team_name: str, form_str: str, matches: list) -> tuple:
    if form_str:
        pts = 0
        seq = list(form_str[-5:])
        for ch in seq:
            if ch == "W":
                pts += 3
            elif ch == "D":
                pts += 1
        return pts, "".join(seq)

    finished = [
        m for m in matches
        if m.get("status") == "FINISHED"
        and (
            team_matches(m.get("homeTeam", {}).get("name", ""), team_name)
            or team_matches(m.get("awayTeam", {}).get("name", ""), team_name)
        )
    ]
    finished.sort(key=lambda x: x.get("utcDate") or "")
    last5 = finished[-5:]
    pts = 0
    seq = []
    for m in last5:
        ft = m.get("score", {}).get("fullTime", {})
        hg = ft.get("home")
        ag = ft.get("away")
        if hg is None or ag is None:
            continue
        is_home = team_matches(m.get("homeTeam", {}).get("name", ""), team_name)
        my_g, opp_g = (hg, ag) if is_home else (ag, hg)
        if my_g > opp_g:
            pts += 3
            seq.append("W")
        elif my_g == opp_g:
            pts += 1
            seq.append("D")
        else:
            pts += 0
            seq.append("L")
    return pts, "".join(seq)


def h2h_summary(home_team: str, away_team: str, matches: list) -> tuple:
    h_pts = 0
    a_pts = 0
    count = 0
    for m in matches:
        if m.get("status") != "FINISHED":
            continue
        h_n = m.get("homeTeam", {}).get("name", "")
        a_n = m.get("awayTeam", {}).get("name", "")
        pair = (team_matches(h_n, home_team) and team_matches(a_n, away_team)) or (
            team_matches(h_n, away_team) and team_matches(a_n, home_team)
        )
        if not pair:
            continue
        ft = m.get("score", {}).get("fullTime", {})
        hg = ft.get("home")
        ag = ft.get("away")
        if hg is None or ag is None:
            continue
        count += 1
        if team_matches(h_n, home_team):
            if hg > ag:
                h_pts += 3
            elif hg == ag:
                h_pts += 1
                a_pts += 1
            else:
                a_pts += 3
        else:
            if ag > hg:
                h_pts += 3
            elif ag == hg:
                h_pts += 1
                a_pts += 1
            else:
                a_pts += 3
    return h_pts, a_pts, count


def poisson_pmf(k: int, lam: float) -> float:
    return (math.exp(-lam) * (lam ** k)) / math.factorial(k)


def decide_winner(val_a: float, val_b: float, name_a: str, name_b: str, tol: float = 0.03):
    diff = val_a - val_b
    if abs(diff) <= tol:
        return "Dengeli", "tag-eq"
    if diff > 0:
        return f"A ({name_a})", "tag-a"
    return f"B ({name_b})", "tag-b"


def analyze_match(match: dict, standings_data: dict, all_matches: list, league_code: str) -> dict:
    home_team = match.get("homeTeam", {}).get("name", "Ev Sahibi")
    away_team = match.get("awayTeam", {}).get("name", "Deplasman")
    matchday = match.get("matchday", "-")
    utc_date = (match.get("utcDate") or "")[:10]
    status = match.get("status", "SCHEDULED")

    stats_map = extract_standings_map(standings_data)
    h = find_team_stats(stats_map, home_team)
    a = find_team_stats(stats_map, away_team)

    h_form_pts, h_form_seq = recent_form_points(home_team, h.get("form", ""), all_matches)
    a_form_pts, a_form_seq = recent_form_points(away_team, a.get("form", ""), all_matches)
    h_h2h_pts, a_h2h_pts, h2h_cnt = h2h_summary(home_team, away_team, all_matches)

    xg_home = max(0.35, min(3.8, round((h["gf_pg"] + a["ga_pg"]) / 2.0 + 0.15, 2)))
    xg_away = max(0.25, min(3.4, round((a["gf_pg"] + h["ga_pg"]) / 2.0 - 0.10, 2)))

    p_home = 0.0
    p_draw = 0.0
    p_away = 0.0
    p_btts = 0.0
    p_over25 = 0.0

    for i in range(7):
        pi = poisson_pmf(i, xg_home)
        for j in range(7):
            pj = poisson_pmf(j, xg_away)
            prob = pi * pj
            if i > j:
                p_home += prob
            elif i == j:
                p_draw += prob
            else:
                p_away += prob
            if i >= 1 and j >= 1:
                p_btts += prob
            if (i + j) >= 3:
                p_over25 += prob

    total_p = max(1e-9, p_home + p_draw + p_away)
    p_home_pct = round((p_home / total_p) * 100, 1)
    p_draw_pct = round((p_draw / total_p) * 100, 1)
    p_away_pct = round((p_away / total_p) * 100, 1)
    btts_pct = round((p_btts / total_p) * 100, 1)
    over25_pct = round((p_over25 / total_p) * 100, 1)

    # M1–M9 Kriterleri
    pos_adv_a = max(0.0, (20 - h["pos"]) / 19.0)
    pos_adv_b = max(0.0, (20 - a["pos"]) / 19.0)

    w_m1, c_m1 = decide_winner(h["ppg"], a["ppg"], home_team, away_team, 0.08)
    w_m2, c_m2 = decide_winner(h["gf_pg"], a["gf_pg"], home_team, away_team, 0.10)
    w_m3, c_m3 = decide_winner(-h["ga_pg"], -a["ga_pg"], home_team, away_team, 0.10)
    w_m4, c_m4 = decide_winner(h_form_pts, a_form_pts, home_team, away_team, 1.0)
    w_m5, c_m5 = decide_winner(h["gd"] / h["played"], a["gd"] / a["played"], home_team, away_team, 0.10)
    w_m6, c_m6 = decide_winner(pos_adv_a, pos_adv_b, home_team, away_team, 0.05)
    w_m7, c_m7 = decide_winner(xg_home, xg_away, home_team, away_team, 0.12)
    w_m8, c_m8 = decide_winner(h_h2h_pts, a_h2h_pts, home_team, away_team, 1.0)
    w_m9, c_m9 = decide_winner(p_home_pct + 4.0, p_away_pct, home_team, away_team, 3.0)

    criteria = [
        {"code": "M1", "title": "Maç Başı Puan (PPG)", "detail": f"{h['ppg']:.2f} / {a['ppg']:.2f}", "winner": w_m1, "css_class": c_m1},
        {"code": "M2", "title": "Atılan Gol Ortalaması", "detail": f"{h['gf_pg']:.2f} / {a['gf_pg']:.2f}", "winner": w_m2, "css_class": c_m2},
        {"code": "M3", "title": "Yenilen Gol Ortalaması", "detail": f"{h['ga_pg']:.2f} / {a['ga_pg']:.2f}", "winner": w_m3, "css_class": c_m3},
        {"code": "M4", "title": "Son 5 Maç Form Puanı", "detail": f"{h_form_pts} ({h_form_seq or '-'}) / {a_form_pts} ({a_form_seq or '-'})", "winner": w_m4, "css_class": c_m4},
        {"code": "M5", "title": "Maç Başı Averaj", "detail": f"{h['gd']/h['played']:+.2f} / {a['gd']/a['played']:+.2f}", "winner": w_m5, "css_class": c_m5},
        {"code": "M6", "title": "Lig Sırası", "detail": f"#{h['pos']} / #{a['pos']}", "winner": w_m6, "css_class": c_m6},
        {"code": "M7", "title": "Beklenen Gol (xG)", "detail": f"{xg_home:.2f} / {xg_away:.2f}", "winner": w_m7, "css_class": c_m7},
        {"code": "M8", "title": "İkili Geçmiş (H2H)", "detail": f"{h_h2h_pts} / {a_h2h_pts} ({h2h_cnt} maç)", "winner": w_m8, "css_class": c_m8},
        {"code": "M9", "title": "Poisson Kazanma Olasılığı", "detail": f"%{p_home_pct} / %{p_away_pct}", "winner": w_m9, "css_class": c_m9},
    ]

    home_score = round(85.0 + (p_home_pct * 0.45) + (h["ppg"] * 6.0) + (h_form_pts * 0.5), 1)
    away_score = round(85.0 + (p_away_pct * 0.45) + (a["ppg"] * 6.0) + (a_form_pts * 0.5), 1)

    if xg_home - xg_away >= 0.35 or p_home_pct >= p_away_pct + 10:
        ht_pick = f"A ({home_team}) Üstün Başlangıç / İY 1X"
    elif xg_away - xg_home >= 0.35 or p_away_pct >= p_home_pct + 10:
        ht_pick = f"B ({away_team}) Üstün Başlangıç / İY X2"
    else:
        ht_pick = "Dengeli İlk Yarı / İY Beraberlik veya KG"

    if p_home_pct >= p_away_pct + 8:
        ft_pick = f"2Y / MS: A ({home_team}) Galibiyete Yakın"
        pick_text = f"MS: A ({home_team}) | xG Üstünlüğü Ev Sahibi"
    elif p_away_pct >= p_home_pct + 8:
        ft_pick = f"2Y / MS: B ({away_team}) Galibiyete Yakın"
        pick_text = f"MS: B ({away_team}) | xG Üstünlüğü Deplasman"
    else:
        ft_pick = "2Y / MS: Dengeli Senaryo (Çifte Şans / KG)"
        pick_text = "Dengeli Maç | Çifte Şans / Karşılıklı Gol Değerlendir"

    diff = abs(p_home_pct - p_away_pct)
    if diff >= 25:
        signal = "GÜÇLÜ"
    elif diff >= 12:
        signal = "ORTA"
    else:
        signal = "DİKKAT"

    return {
        "home_team": home_team,
        "away_team": away_team,
        "league": league_code,
        "matchday": matchday,
        "date": utc_date,
        "status": status,
        "home_score": home_score,
        "away_score": away_score,
        "ht_pick": ht_pick,
        "ft_pick": ft_pick,
        "pick_text": pick_text,
        "signal": signal,
        "p_home": p_home_pct,
        "p_draw": p_draw_pct,
        "p_away": p_away_pct,
        "xg_home": xg_home,
        "xg_away": xg_away,
        "btts_pct": btts_pct,
        "over25_pct": over25_pct,
        "criteria": criteria,
    }


def search_league_for_match(league_code: str, team_a: str, team_b: str, iso_date: str):
    params = {}
    if iso_date:
        params["dateFrom"] = iso_date
        params["dateTo"] = iso_date

    matches_data = api_get(f"/competitions/{league_code}/matches", params=params)
    matches = matches_data.get("matches", [])

    if not matches and iso_date:
        matches_data = api_get(f"/competitions/{league_code}/matches")
        matches = matches_data.get("matches", [])

    for m in matches:
        h_name = m.get("homeTeam", {}).get("name", "")
        a_name = m.get("awayTeam", {}).get("name", "")
        m_date = (m.get("utcDate") or "")[:10]

        pair_ok = (team_matches(h_name, team_a) and team_matches(a_name, team_b)) or (
            team_matches(h_name, team_b) and team_matches(a_name, team_a)
        )
        if not pair_ok:
            continue
        if iso_date and m_date and m_date != iso_date:
            continue

        all_league_matches = api_get(f"/competitions/{league_code}/matches").get("matches", matches)
        standings_data = api_get(f"/competitions/{league_code}/standings")
        return analyze_match(m, standings_data, all_league_matches, league_code)

    return None


@app.route("/", methods=["GET", "POST"])
def index():
    takim_ikilisi = "Osasuna - malaga"
    lig_kodu = "AUTO"
    tarih = ""
    error = None
    result = None

    if request.method == "POST":
        takim_ikilisi = (request.form.get("takim_ikilisi") or "").strip()
        lig_kodu = (request.form.get("lig_kodu") or "AUTO").strip().strip(",").upper() or "AUTO"
        tarih = (request.form.get("tarih") or "").strip()

        try:
            team_a, team_b = split_teams(takim_ikilisi)
            iso_date = parse_date_input(tarih)

            if lig_kodu == "AUTO":
                for code in AUTO_LEAGUES:
                    found = search_league_for_match(code, team_a, team_b, iso_date)
                    if found:
                        result = found
                        break
                if not result:
                    error = "AUTO modunda taranan liglerde eşleşen maç bulunamadı."
            else:
                result = search_league_for_match(lig_kodu, team_a, team_b, iso_date)
                if not result:
                    error = f"{lig_kodu} liginde eşleşen maç bulunamadı."

        except Exception as exc:
            error = f"RuntimeError -> {exc}"

    return render_template_string(
        HTML_PAGE,
        takim_ikilisi=takim_ikilisi,
        lig_kodu=lig_kodu,
        tarih=tarih,
        error=error,
        result=result,
    )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
